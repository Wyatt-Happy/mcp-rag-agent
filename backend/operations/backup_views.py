"""Current unique-admin/CSRF HTTP boundary for optional backup controls."""
import json
from functools import wraps

from django.db import DatabaseError
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods, require_POST

from documents.workspace_directory import DirectorySessionExpired
from identity.administration_views import require_workspace_administrator
from knowledge_bases.services import Conflict
from .backups.configuration import configuration_projection, save_configuration
from .backups.probes import run_probe
from .backups.scheduling import set_enabled
from .backups.transport import BackupUnavailable


def _boundary(view):
    @wraps(view)
    def guarded(request, *args, **kwargs):
        try:
            require_workspace_administrator(request.user)
            response = view(request, *args, **kwargs)
            require_workspace_administrator(request.user)
        except DirectorySessionExpired:
            response = JsonResponse({'code': 'authentication_required', 'detail': 'Authentication required'}, status=401)
        except PermissionError:
            response = JsonResponse({'code': 'not_permitted', 'detail': 'Backup management is not permitted'}, status=403)
        except Conflict:
            response = JsonResponse({'code': 'revision_conflict', 'detail': 'Backup configuration changed'}, status=409)
        except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
            response = JsonResponse({'code': 'invalid_request', 'detail': 'Invalid backup request'}, status=400)
        except BackupUnavailable as error:
            response = JsonResponse({'code': error.code, 'detail': 'Backup conditions are not ready'}, status=503)
        except DatabaseError:
            response = JsonResponse({'code': 'state_unavailable', 'detail': 'Backup state unavailable'}, status=503)
        response['Cache-Control'] = 'private, no-store'
        return response
    return guarded


def _unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise ValueError('Duplicate backup field')
        value[key] = item
    return value


def _invalid(value):
    raise ValueError('Invalid backup constant')


def _payload(request, fields):
    if (request.GET or (request.content_type or '').split(';', 1)[0].lower()
            != 'application/json' or not 1 <= len(request.body) <= 8192):
        raise ValueError('Explicit backup JSON required')
    data = json.loads(request.body.decode('utf-8'), object_pairs_hook=_unique, parse_constant=_invalid)
    if type(data) is not dict or set(data) != fields:
        raise ValueError('Invalid backup fields')
    return data


@_boundary
@csrf_protect
@require_http_methods(['GET', 'PUT'])
def backup_configuration(request):
    if request.method == 'GET':
        if request.GET or request.body:
            raise ValueError('Backup read takes no parameters')
        return JsonResponse(configuration_projection())
    data = _payload(request, {'profile_id', 'target_root', 'expected_revision', 'reason'})
    return JsonResponse(save_configuration(request.user, data))


@_boundary
@csrf_protect
@require_POST
def backup_probe(request):
    data = _payload(request, {'expected_revision'})
    return JsonResponse(run_probe(request.user, data['expected_revision']))


@_boundary
@csrf_protect
@require_POST
def backup_enabled(request):
    data = _payload(request, {'enabled', 'expected_revision', 'reason'})
    return JsonResponse(set_enabled(request.user, data))
