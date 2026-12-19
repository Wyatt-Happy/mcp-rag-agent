"""Native Session/CSRF endpoints for the group creation qualification."""
import json

from django.http import JsonResponse
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.debug import sensitive_variables

from documents.workspace_directory import _read_boundary
from knowledge_bases.services import Conflict
from .group_creation import group_creation_capability, set_group_creation_capability


@sensitive_variables()
def group_creation_body(request, required, optional=()):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate group creation field')
            result[key] = value
        return result

    def invalid_constant(value):
        raise ValueError('Invalid group creation value')

    if request.GET or request.content_type != 'application/json' or len(request.body) > 16384:
        raise ValueError('Invalid group creation body')
    try:
        value = json.loads(request.body, object_pairs_hook=unique, parse_constant=invalid_constant)
    except (UnicodeDecodeError, RecursionError) as error:
        raise ValueError('Invalid group creation body') from error
    if (not isinstance(value, dict) or not required <= value.keys()
            or value.keys() - required - set(optional)):
        raise ValueError('Invalid group creation fields')
    return value


@_read_boundary
@require_GET
def creation_capability(request):
    if request.GET or request.body:
        raise ValueError('Creation capability accepts no parameters')
    return JsonResponse(group_creation_capability(request.user))


@_read_boundary
@require_POST
@csrf_protect
def change_group_creation_capability(request, pk):
    data = group_creation_body(request, {'can_create_group', 'expected_revision', 'reason'})
    try:
        result = set_group_creation_capability(request.user, pk, **data)
    except Conflict:
        return JsonResponse({'detail': 'Creation qualification changed'}, status=409)
    return JsonResponse(result)
