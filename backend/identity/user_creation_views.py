from django.http import JsonResponse
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_POST

from documents.workspace_directory import _read_boundary
from knowledge_bases.services import Conflict
from .group_creation_views import group_creation_body
from .user_creation import create_local_user


@_read_boundary
@require_POST
@csrf_protect
@sensitive_post_parameters()
@sensitive_variables()
def user_collection(request):
    payload = group_creation_body(request, {'username', 'display_name', 'initial_password'})
    try:
        result = create_local_user(request.user, **payload)
    except Conflict:
        return JsonResponse({'detail': 'User creation conflicted; refresh the directory'}, status=409)
    return JsonResponse(result, status=201)
