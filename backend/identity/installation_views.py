"""Same-origin initial setup; all responses deliberately exclude deployment secrets."""
from django.db import DatabaseError
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_GET, require_POST

from .group_creation_views import group_creation_body
from .installation import InstallationError
from .web_installation import initialize_web_installation, installation_status


@never_cache
@require_GET
def status(request):
    if request.GET or request.body:
        return JsonResponse({'detail': 'invalid_installation_request'}, status=400)
    try:
        return JsonResponse({'status': installation_status()})
    except DatabaseError:
        return JsonResponse({'detail': 'installation_unavailable'}, status=503)


@never_cache
@require_POST
@csrf_protect
@sensitive_post_parameters()
@sensitive_variables()
def initialize(request):
    try:
        payload = group_creation_body(request, {'username', 'password', 'confirm_password'})
        initialize_web_installation(**payload)
    except InstallationError as error:
        code = str(error)
        response_status = 400 if code in {'invalid_initial_credentials', 'initial_credentials_rejected'} else 409
        return JsonResponse({'detail': code}, status=response_status)
    except (TypeError, ValueError):
        return JsonResponse({'detail': 'invalid_installation_request'}, status=400)
    except (DatabaseError, PermissionError):
        return JsonResponse({'detail': 'installation_unavailable'}, status=503)
    return JsonResponse({'status': 'initialized'}, status=201)
