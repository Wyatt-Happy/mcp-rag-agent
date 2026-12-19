"""Private current-admin HTTP boundary for explicit file assignments."""
import json
from functools import wraps

from django.contrib.auth import get_user_model
from django.db import DatabaseError, transaction
from django.db.models import F
from django.http import Http404, JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from knowledge_bases.services import Conflict
from .file_assignments import (assign_file, assignment_administrator, assignment_metadata,
                               eligible_assignment_versions, revoke_file_assignment)
from .models import DocumentVersion, FileAssignment, WorkspaceGroup
from .workspace import _audit, share_file
from .workspace_directory import DirectorySessionExpired, _admit, _parameters
from .workspace_views import _payload, _revision


def _management_boundary(view):
    @wraps(view)
    def guarded(request, *args, **kwargs):
        try:
            with transaction.atomic():
                _admit(request.user)
                assignment_administrator(request.user)
                response = view(request, *args, **kwargs)
                _admit(request.user)
                assignment_administrator(request.user)
        except DirectorySessionExpired:
            response = JsonResponse({'detail': 'Authentication required'}, status=401)
        except PermissionError:
            response = JsonResponse({'detail': 'File assignment management is not permitted'}, status=403)
        except (Http404, DocumentVersion.DoesNotExist, FileAssignment.DoesNotExist,
                get_user_model().DoesNotExist):
            response = JsonResponse({'detail': 'File assignment resource unavailable'}, status=404)
        except Conflict:
            response = JsonResponse({'detail': 'File assignment revision changed'}, status=409)
        except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
            response = JsonResponse({'detail': 'Invalid file assignment request'}, status=400)
        except DatabaseError:
            response = JsonResponse({'detail': 'File assignment state unavailable'}, status=503)
        response['Cache-Control'] = 'private, no-store'
        return response
    return guarded


def _unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate file assignment field')
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError('Invalid file assignment number')


def _json_fields(request, required):
    if (request.GET or (request.content_type or '').split(';', 1)[0].lower()
            != 'application/json' or not 1 <= len(request.body) <= 8192):
        raise ValueError('Explicit JSON file assignment required')
    data = json.loads(request.body.decode('utf-8'), object_pairs_hook=_unique_fields,
                      parse_constant=_invalid_constant)
    return _payload(data, required)


def _expiry(value):
    if value is None:
        return None
    if not isinstance(value, str) or not 1 <= len(value) <= 64:
        raise ValueError('Invalid file assignment expiry')
    moment = parse_datetime(value)
    if moment is None or not timezone.is_aware(moment) or moment <= timezone.now():
        raise ValueError('Future aware file assignment expiry required')
    return moment


def _candidate_rows(actor, parameters):
    query = eligible_assignment_versions(actor)
    if parameters['q']:
        query = query.filter(document__name__icontains=parameters['q'])
    offset, limit = parameters['offset'], parameters['limit']
    return list(query.order_by('pk').values('document_id', version_id=F('pk'),
        name=F('document__name'))[offset:offset + limit + 1])


def _page(rows, parameters):
    limit, offset = parameters['limit'], parameters['offset']
    return {'results': rows[:limit], 'limit': limit, 'offset': offset,
            'has_next': len(rows) > limit}


@_management_boundary
@require_GET
def management_file_candidates(request):
    parameters = _parameters(request)
    _audit(request.user, 'manage_assignment_candidates', target_type='originals')
    rows = _candidate_rows(request.user, parameters)
    response = JsonResponse(_page(rows, parameters))
    if _candidate_rows(request.user, parameters) != rows:
        raise PermissionError('File assignment candidates changed during read')
    return response


def _assignment_parameters(request):
    params = request.GET
    if (request.body or set(params) - {'version_id', 'limit', 'offset'}
            or 'version_id' not in params
            or any(len(params.getlist(key)) != 1 for key in params)):
        raise ValueError('Invalid file assignment directory fields')
    values = {}
    for key, default, minimum, maximum in (
            ('version_id', '', 1, 2**63 - 1), ('limit', '30', 1, 100),
            ('offset', '0', 0, 1000000)):
        raw = params.get(key, default)
        if (not raw or len(raw) > 20 or not raw.isascii() or not raw.isdecimal()
                or not minimum <= int(raw) <= maximum):
            raise ValueError('Invalid file assignment pagination or version')
        values[key] = int(raw)
    return values


def _assignment_rows(version_id, *, limit, offset):
    if not DocumentVersion.objects.filter(pk=version_id).exists():
        raise DocumentVersion.DoesNotExist
    return [assignment_metadata(row) for row in FileAssignment.objects.filter(
        version_id=version_id).order_by('pk')[offset:offset + limit + 1]]


@_management_boundary
@csrf_protect
@require_http_methods(['GET', 'POST'])
def management_file_assignments(request):
    if request.method == 'GET':
        parameters = _assignment_parameters(request)
        _audit(request.user, 'manage_file_assignments', target_type='document_version',
               target_id=parameters['version_id'])
        rows = _assignment_rows(**parameters)
        response = JsonResponse(_page(rows, parameters))
        if _assignment_rows(**parameters) != rows:
            raise PermissionError('File assignments changed during read')
        return response
    data = _json_fields(request, {'version_id', 'user_id', 'clearance', 'expires_at',
                                  'expected_revision', 'reason'})
    row, created = assign_file(request.user, data['version_id'], data['user_id'],
        clearance=data['clearance'], expires_at=_expiry(data['expires_at']),
        expected_revision=data['expected_revision'], reason=data['reason'])
    return JsonResponse(assignment_metadata(row), status=201 if created else 200)


@_management_boundary
@csrf_protect
@require_http_methods(['DELETE'])
def management_file_assignment_detail(request, pk):
    data = _json_fields(request, {'expected_revision', 'reason'})
    row = revoke_file_assignment(request.user, pk,
        expected_revision=data['expected_revision'], reason=data['reason'])
    return JsonResponse(assignment_metadata(row))


@_management_boundary
@csrf_protect
@require_POST
def management_group_file_assignment(request, group_id):
    data = _json_fields(request, {'version_id', 'expected_revision', 'reason'})
    group_id = _revision(group_id)
    version_id = _revision(data['version_id'])
    revision = _revision(data['expected_revision'])
    # Preserve the ordinary owner_only=True endpoint. This explicitly named
    # management route alone uses the existing administrator assignment path.
    if (not WorkspaceGroup.objects.filter(pk=group_id, active=True).exists()
            or not eligible_assignment_versions(request.user).filter(pk=version_id).exists()):
        raise Http404
    try:
        row = share_file(request.user, group_id, version_id,
                         expected_revision=revision, reason=data['reason'], owner_only=False)
    except PermissionError:
        _admit(request.user)
        assignment_administrator(request.user)
        raise Http404 from None
    group_revision = WorkspaceGroup.objects.values_list('revision', flat=True).get(pk=group_id)
    return JsonResponse({'group_id': group_id, 'group_revision': group_revision,
        'file': {'id': row.pk, 'document_id': row.version.document_id,
                 'version_id': row.version_id, 'name': row.version.document.name,
                 'revision': row.revision}}, status=201)
