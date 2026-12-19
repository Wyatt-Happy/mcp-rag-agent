"""使用Django会话与CSRF的同源身份接口。"""
import json

from django.conf import settings
from django.contrib.auth import authenticate, logout
from django.db import DatabaseError
from django.http import HttpResponse, JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect, ensure_csrf_cookie
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_GET, require_POST

from .administration import current_administrator
from .models import IdentityState


def identity_payload(user):
    return {'id': user.pk, 'username': user.get_username(),
            'role': 'admin' if current_administrator(user) else 'user', 'capabilities': [],
            'conversation_mode': 'auto' if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False) is True else 'single',
            'must_change_password': IdentityState.objects.filter(user=user, must_change_password=True).exists()}


@never_cache
@ensure_csrf_cookie
@require_GET
def csrf(request):
    return JsonResponse({'detail': 'CSRF cookie set'})


@never_cache
@csrf_protect
@require_POST
@sensitive_post_parameters()
@sensitive_variables('payload', 'user')
def sign_in(request):
    if request.content_type != 'application/json':
        return JsonResponse({'detail': 'Expected JSON object'}, status=400)
    try:
        payload = json.loads(request.body)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return JsonResponse({'detail': 'Expected JSON object'}, status=400)
    if (not isinstance(payload, dict)
            or set(payload) not in ({'username', 'password'}, {'username', 'password', 'otp'})
            or any(not isinstance(payload[key], str) or not payload[key]
                   for key in ('username', 'password'))
            or len(payload['username']) > 150 or len(payload['password']) > 4096):
        return JsonResponse({'detail': 'Invalid credentials format'}, status=400)
    user = authenticate(request, username=payload['username'], password=payload['password'])
    if user is None:
        return JsonResponse({'detail': 'Invalid credentials'}, status=401)
    from .voluntary_mfa import MFAError, password_login
    from .voluntary_mfa_views import failure
    try:
        expires_at = password_login(request, user, payload['password'])
    except MFAError as error:
        if error.status == 401:
            return JsonResponse({'detail': 'Invalid credentials'}, status=401)
        return failure(error)
    except DatabaseError:
        return failure(MFAError('authentication_unavailable', 503))
    if expires_at is not None:
        return JsonResponse({'mfa_required': True, 'expires_at': expires_at}, status=202)
    return JsonResponse(identity_payload(request.user))


@never_cache
@require_GET
def me(request):
    if not request.user.is_authenticated:
        return JsonResponse({'detail': 'Authentication required'}, status=401)
    return JsonResponse(identity_payload(request.user))


@never_cache
@csrf_protect
@require_POST
def sign_out(request):
    if request.user.is_authenticated:
        from .break_glass import freeze_break_glass
        freeze_break_glass(request.user.pk, reason='session_signed_out')
    logout(request)
    return HttpResponse(status=204)


@never_cache
@require_POST
@csrf_protect
def change_state(request, pk):
    if not request.user.is_authenticated:
        return JsonResponse({'detail': 'Authentication required'}, status=401)
    if request.content_type != 'application/json':
        return JsonResponse({'detail': 'Expected JSON object'}, status=400)
    try:
        payload = json.loads(request.body)
        if not isinstance(payload, dict) or set(payload) != {'active', 'expected_revision', 'reason'}:
            raise ValueError
    except (ValueError, UnicodeDecodeError, RecursionError):
        return JsonResponse({'detail': 'Invalid identity change'}, status=400)
    from .services import change_identity
    try:
        state = change_identity(request.user, pk, **payload)
    except PermissionError:
        return JsonResponse({'detail': 'Identity change is not permitted'}, status=403)
    except ValueError:
        return JsonResponse({'detail': 'Invalid or stale identity change'}, status=409)
    return JsonResponse({'id': pk, 'revision': state.revision, 'active': state.user.is_active})
