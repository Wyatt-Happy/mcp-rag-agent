"""Session and CSRF HTTP boundary for controlled text-only templates."""
from functools import wraps

from django.db import DatabaseError
from django.http import JsonResponse
from django.http.response import HttpResponseBase
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_http_methods, require_POST

from conversation.project_views import _body
from documents.workspace_directory import DirectorySessionExpired, _admit, _require_session
from identity.administration_views import require_workspace_administrator

from .business_skills import (BusinessSkillConflict, BusinessSkillNotFound, create_business_skill,
    get_business_skill, list_business_skills, publish_business_skill, set_business_skill_availability,
    update_business_skill)


def _boundary(view):
    @wraps(view)
    def guarded(request, *args, **kwargs):
        try:
            _require_session(request.user)
            result = view(request, *args, **kwargs)
            response = result if isinstance(result, HttpResponseBase) else JsonResponse(result[0], status=result[1])
        except DirectorySessionExpired:
            response = JsonResponse({'detail': 'Authentication required'}, status=401)
        except PermissionError:
            response = JsonResponse({'detail': 'Business template access denied'}, status=403)
        except BusinessSkillNotFound:
            response = JsonResponse({'detail': 'Business template not found'}, status=404)
        except BusinessSkillConflict:
            response = JsonResponse({'detail': 'Business template changed or unavailable; refresh before retrying'}, status=409)
        except (ValueError, TypeError):
            response = JsonResponse({'detail': 'Invalid business template request'}, status=400)
        except DatabaseError:
            response = JsonResponse({'detail': 'Business template state unavailable'}, status=503)
        response['Cache-Control'] = 'private, no-store'
        return response
    return guarded


def _parameters(request):
    params = request.GET
    management = 'view' in params
    if management:
        require_workspace_administrator(request.user)
    else:
        _admit(request.user)
    if (request.body or set(params) - {'q', 'limit', 'offset', 'view'}
            or any(len(params.getlist(key)) != 1 for key in params)
            or management and params['view'] != 'management'):
        raise ValueError('Invalid business template parameters')
    q = params.get('q', '')
    if len(q) > 200 or '\x00' in q:
        raise ValueError('Invalid business template search')
    numbers = []
    for key, default, minimum, maximum in (('limit', '30', 1, 100), ('offset', '0', 0, 1000000)):
        value = params.get(key, default)
        if not value or not value.isascii() or not value.isdecimal():
            raise ValueError('Invalid business template page')
        number = int(value)
        if not minimum <= number <= maximum:
            raise ValueError('Invalid business template page')
        numbers.append(number)
    return {'q': q, 'limit': numbers[0], 'offset': numbers[1], 'management': management}


def _read_detail(request):
    require_workspace_administrator(request.user)
    if request.GET or request.body:
        raise ValueError('Business template detail does not accept parameters or body')


@_boundary
@csrf_protect
@require_http_methods(['GET', 'POST'])
def business_skill_collection(request):
    if request.method == 'GET':
        return list_business_skills(request.user, **_parameters(request)), 200
    require_workspace_administrator(request.user)
    return create_business_skill(request.user, **_body(request, {'name', 'task_kind', 'text'})), 201


@_boundary
@csrf_protect
@require_http_methods(['GET', 'PATCH'])
def business_skill_detail(request, pk):
    if request.method == 'GET':
        _read_detail(request)
        return get_business_skill(request.user, pk), 200
    require_workspace_administrator(request.user)
    body = _body(request, {'name', 'task_kind', 'text', 'expected_revision'})
    return update_business_skill(request.user, pk, **body), 200


@_boundary
@csrf_protect
@require_POST
def business_skill_publish(request, pk):
    require_workspace_administrator(request.user)
    return publish_business_skill(request.user, pk, **_body(request, {'expected_revision'})), 200


@_boundary
@csrf_protect
@require_POST
def business_skill_availability(request, pk):
    require_workspace_administrator(request.user)
    return set_business_skill_availability(request.user, pk,
        **_body(request, {'enabled', 'expected_revision'})), 200
