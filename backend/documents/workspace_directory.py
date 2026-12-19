"""Bounded read-only QA candidates and ordinary workspace group directory."""
from functools import wraps

from django.db import DatabaseError
from django.db.models import Count, Exists, OuterRef, Q
from django.http import JsonResponse
from django.views.decorators.http import require_GET

from conversation.asset_access import current_session_matches
from conversation.project_workspaces import _group_versions
from identity.administration import current_administrator
from knowledge_bases.authorization_query import _active_expiry
from knowledge_bases.models import KnowledgeBase
from .models import Document, GroupMembership, WorkspaceGroup
from .workspace import _available, _subjects, visible_file_versions


class DirectorySessionExpired(PermissionError):
    """The captured original Session/lifecycle no longer admits this read."""


def _require_session(actor):
    if not getattr(actor, 'is_authenticated', False) or not current_session_matches(actor):
        raise DirectorySessionExpired('Authentication required')


def _admit(actor):
    _require_session(actor)
    if (not _available() or not _subjects(actor).exists()
            or KnowledgeBase.objects.filter(recovery_authorization_pending=True).exists()):
        raise PermissionError('Workspace directory unavailable')


def _parameters(request):
    params = request.GET
    if (request.body or set(params) - {'q', 'limit', 'offset'}
            or any(len(params.getlist(key)) != 1 for key in params)):
        raise ValueError('Invalid directory parameters')
    q = params.get('q', '')
    if len(q) > 200:
        raise ValueError('Invalid directory search')
    numbers = []
    for key, default, minimum, maximum in (('limit', '30', 1, 100), ('offset', '0', 0, 1000000)):
        value = params.get(key, default)
        if not value or not value.isascii() or not value.isdecimal():
            raise ValueError('Invalid directory pagination')
        number = int(value)
        if not minimum <= number <= maximum:
            raise ValueError('Invalid directory pagination')
        numbers.append(number)
    return {'q': q, 'limit': numbers[0], 'offset': numbers[1]}


def _read_boundary(view):
    @wraps(view)
    def guarded(request, *args, **kwargs):
        try:
            _require_session(request.user)
            response = view(request, *args, **kwargs)
        except DirectorySessionExpired:
            response = JsonResponse({'detail': 'Authentication required'}, status=401)
        except PermissionError:
            response = JsonResponse({'detail': 'Workspace directory is not available'}, status=403)
        except (TypeError, ValueError):
            response = JsonResponse({'detail': 'Invalid workspace directory request'}, status=400)
        except DatabaseError:
            response = JsonResponse({'detail': 'Workspace directory state unavailable'}, status=503)
        response['Cache-Control'] = 'private, no-store'
        return response
    return guarded


def qa_file_candidates(actor, *, q, limit, offset):
    _admit(actor)
    versions = visible_file_versions(actor, purpose='qa')
    query = Document.objects.filter(pk__in=versions.order_by().values('document_id'))
    if q:
        query = query.filter(name__icontains=q)
    rows = list(query.order_by('pk').values('pk', 'name')[offset:offset + limit + 1])
    result = {'results': [{'document_id': row['pk'], 'name': row['name']} for row in rows[:limit]],
              'limit': limit, 'offset': offset, 'has_next': len(rows) > limit}
    _admit(actor)
    return result


def group_counts(actor, groups):
    """Member count and the number of files this viewer can open in each group card."""
    browse = visible_file_versions(actor, purpose='browse')
    members = dict(GroupMembership.objects.filter(group_id__in=[group.pk for group in groups],
        active=True).filter(_active_expiry()).values('group_id').annotate(total=Count('user_id', distinct=True))
        .values_list('group_id', 'total'))
    return {group.pk: {'member_count': members.get(group.pk, 0),
                       'file_count': _group_versions(actor, group.pk, browse).values(
                           'version__document_id').distinct().count()} for group in groups}


def ordinary_group_directory(actor, *, q, limit, offset):
    _admit(actor)
    membership = GroupMembership.objects.filter(
        group_id=OuterRef('pk'), user_id=actor.pk, active=True).filter(_active_expiry())
    query = WorkspaceGroup.objects.filter(active=True).annotate(
        directory_member=Exists(membership)).filter(
        Q(creator_id=actor.pk) | Q(directory_member=True)).filter(is_system=False)
    if q:
        query = query.filter(name__icontains=q)
    rows = list(query.order_by('pk')[offset:offset + limit + 1])
    versions = visible_file_versions(actor, purpose='qa')
    administrator = current_administrator(actor) is not None
    counts = group_counts(actor, rows[:limit])
    results = []
    for row in rows[:limit]:
        creator = row.creator_id == actor.pk
        actions = []
        if row.is_system:
            if administrator:
                actions.append('manage_files')
        else:
            if administrator or creator:
                actions.extend(('invite', 'manage_files'))
            if row.directory_member and not creator:
                actions.append('request_leave')
        results.append({'id': row.pk, 'name': row.name, 'revision': row.revision,
            'is_system': row.is_system, 'is_creator': creator, 'allowed_actions': actions,
            'qa_available': _group_versions(actor, row.pk, versions).exists(),
            **counts[row.pk]})
    result = {'results': results, 'limit': limit, 'offset': offset, 'has_next': len(rows) > limit}
    _admit(actor)
    return result


@_read_boundary
@require_GET
def qa_candidate_collection(request):
    return JsonResponse(qa_file_candidates(request.user, **_parameters(request)))


@_read_boundary
@require_GET
def group_directory(request):
    return JsonResponse(ordinary_group_directory(request.user, **_parameters(request)))


def group_directory_get(view):
    """Dispatch only GET, preserving the original POST authentication/CSRF path."""
    @wraps(view)
    def guarded(request, *args, **kwargs):
        if request.method == 'GET':
            return group_directory(request)
        return view(request, *args, **kwargs)
    return guarded
