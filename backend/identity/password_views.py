"""同源本人密码变更HTTP入口。"""

import json

from django.contrib.auth import logout
from django.db import DatabaseError
from django.http import HttpResponse, JsonResponse
from django.utils.cache import add_never_cache_headers
from django.views.csrf import csrf_failure as default_csrf_failure
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_POST

from .passwords import (
    PasswordChangeInvalid,
    PasswordIdentityConflict,
    PasswordIdentityUnavailable,
    change_own_password,
)
from .voluntary_mfa import MFAError


_FIELDS = {'current_password', 'new_password', 'confirm_password'}


def _error(status, field=None, messages=None):
    body = {'detail': 'Invalid password change' if status == 400 else 'Password change unavailable'}
    if field is not None:
        body['field_errors'] = {field: messages or ['Invalid value']}
    return JsonResponse(body, status=status)


@never_cache
@require_POST
@csrf_protect
@sensitive_post_parameters()
@sensitive_variables('payload')
def change_password(request):
    if not request.user.is_authenticated:
        return _error(401)
    if request.content_type != 'application/json':
        return _error(400, 'current_password', ['Expected a JSON object'])
    try:
        payload = json.loads(request.body)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return _error(400, 'current_password', ['Expected a JSON object'])
    if (not isinstance(payload, dict) or set(payload) not in (_FIELDS, _FIELDS | {'factor'})
            or any(not isinstance(payload[key], str) or not payload[key]
                   or len(payload[key]) > (128 if key == 'factor' else 4096) for key in payload)):
        return _error(400, 'current_password', ['Invalid password change fields'])

    try:
        change_own_password(request.user, **payload)
    except PasswordChangeInvalid as error:
        return _error(400, error.field, error.messages)
    except PasswordIdentityConflict:
        return JsonResponse({'detail': 'Identity changed; sign in again'}, status=409)
    except PasswordIdentityUnavailable:
        return _error(401)
    except MFAError as error:
        if error.status == 400:
            return _error(400, 'factor', ['Second factor was not accepted'])
        from .voluntary_mfa_views import failure
        return failure(error)
    except DatabaseError:
        return _error(500)

    logout(request)
    return HttpResponse(status=204)


def csrf_failure(request, reason=''):
    response = default_csrf_failure(request, reason=reason)
    match = request.resolver_match
    from . import voluntary_mfa_views
    from .views import sign_in
    from .installation_views import initialize
    from .user_creation_views import user_collection
    if match is not None and match.func in {
            change_password, sign_in, initialize, user_collection, voluntary_mfa_views.enroll, voluntary_mfa_views.confirm,
            voluntary_mfa_views.disable, voluntary_mfa_views.recovery_codes, voluntary_mfa_views.challenge}:
        add_never_cache_headers(response)
    return response
