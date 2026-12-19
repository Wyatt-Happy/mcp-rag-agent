"""个人对话项目HTTP边界；所有写入复用当前Session与CSRF。"""
from functools import wraps

from django.db import DatabaseError
from django.http import JsonResponse
from django.http.response import HttpResponseBase
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .models import default_conversation_scope
from .project_workspaces import (ConversationProjectConflict, create_project, delete_project, get_project,
    get_conversation_scope, list_project_conversations, list_projects, move_project_conversation, update_project)
from .views import _authenticated, _json_body


def _boundary(view):
    @wraps(view)
    def guarded(request, *args, **kwargs):
        if not _authenticated(request):
            response = JsonResponse({'detail': 'Authentication required'}, status=401)
        else:
            try:
                result = view(request, *args, **kwargs)
                response = (result if isinstance(result, HttpResponseBase)
                            else JsonResponse(result[0], status=result[1]))
            except PermissionError:
                response = JsonResponse({'detail': 'Conversation project not found'}, status=404)
            except ConversationProjectConflict as error:
                response = JsonResponse({'detail': str(error)}, status=409)
            except (TypeError, ValueError):
                response = JsonResponse({'detail': 'Invalid conversation project request'}, status=400)
            except DatabaseError:
                response = JsonResponse({'detail': 'Conversation project state unavailable'}, status=503)
        response['Cache-Control'] = 'private, no-store'
        return response
    return guarded


def _parameters(request, allowed):
    if set(request.GET) - set(allowed) or any(len(request.GET.getlist(key)) != 1 for key in request.GET):
        raise ValueError('Invalid project parameters')


def _body(request, required, optional=()):
    value = _json_body(request)
    if (request.META.get('QUERY_STRING') or value is None
            or not set(required) <= set(value) or set(value) - set(required) - set(optional)):
        raise ValueError('Invalid project fields')
    return value


def _before(request):
    value = request.GET.get('before')
    if value is None:
        return None
    if not value.isascii() or not value.isdecimal() or len(value) > 19:
        raise ValueError('Invalid project cursor')
    return int(value)


@require_http_methods(['GET', 'POST'])
@csrf_protect
@_boundary
def project_collection(request):
    if request.method == 'GET':
        _parameters(request, {'name', 'before'})
        return list_projects(request.user, name=request.GET.get('name', ''), before=_before(request)), 200
    body = _body(request, {'name'}, {'scope_definition'})
    return create_project(request.user, name=body['name'],
        scope_definition=body.get('scope_definition', default_conversation_scope())), 201


@require_http_methods(['GET', 'PATCH', 'DELETE'])
@csrf_protect
@_boundary
def project_detail(request, pk):
    if request.method == 'GET':
        _parameters(request, set())
        return get_project(request.user, pk), 200
    if request.method == 'PATCH':
        body = _body(request, {'revision'}, {'name', 'scope_definition'})
        return update_project(request.user, pk, revision=body['revision'],
            changes={key: value for key, value in body.items() if key != 'revision'}), 200
    body = _body(request, {'revision'})
    return delete_project(request.user, pk, revision=body['revision']), 200


@require_GET
@_boundary
def project_conversations(request, pk):
    _parameters(request, {'cursor'})
    return list_project_conversations(request.user, pk, cursor=request.GET.get('cursor')), 200


@require_POST
@csrf_protect
@_boundary
def conversation_project(request, pk):
    body = _body(request, {'conversation_revision', 'project_id'},
        {'project_revision', 'source_project_revision'})
    return move_project_conversation(request.user, pk, body), 200


@_boundary
@require_GET
def conversation_scope(request, pk):
    _parameters(request, set())
    if request.body:
        raise ValueError('Scope metadata does not accept a body')
    return get_conversation_scope(request.user, pk), 200
