"""Same-origin, CSRF-protected opt-in MFA. Secrets are never accepted in URLs."""
import json

from django.db import DatabaseError
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_GET, require_POST

from .voluntary_mfa import (MFAError, change_mfa, complete_challenge, confirm_mfa,
                           enroll_mfa, mfa_state)


def failure(error):
    messages = {
        'invalid_current_password': 'Current password is incorrect',
        'invalid_factor': 'Second factor was not accepted',
        'factor_rate_limited': 'Too many verification attempts; try again later',
        'candidate_changed': 'Binding expired or changed; read security settings again',
        'identity_changed': 'Identity changed; sign in again',
        'challenge_unavailable': 'Login verification expired or changed; sign in again',
    }
    body = {'code': error.code, 'detail': messages.get(error.code, 'Authentication unavailable')}
    if error.field:
        body['field_errors'] = {error.field: [body['detail']]}
    response = JsonResponse(body, status=error.status)
    if error.status == 429:
        response['Retry-After'] = '300'
    return response


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate field')
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError('Invalid JSON constant')


@sensitive_variables('payload')
def _body(request, required, optional=()):
    if request.content_type != 'application/json' or request.GET or len(request.body) > 16384:
        raise MFAError('invalid_fields')
    try:
        payload = json.loads(request.body, object_pairs_hook=_unique, parse_constant=_invalid_constant)
    except (ValueError, UnicodeDecodeError, RecursionError) as error:
        raise MFAError('invalid_fields') from error
    if (not isinstance(payload, dict) or not set(required) <= set(payload)
            or set(payload) - set(required) - set(optional)):
        raise MFAError('invalid_fields')
    for key, value in payload.items():
        if key == 'revision':
            if type(value) is not int or value < 1 or value > 9007199254740991:
                raise MFAError('invalid_fields')
        elif not isinstance(value, str) or not value or len(value) > (4096 if key == 'current_password' else 128):
            raise MFAError('invalid_fields')
    return payload


@never_cache
@require_GET
def state(request):
    if not request.user.is_authenticated:
        return failure(MFAError('identity_unavailable', 401))
    if request.GET or request.body:
        return failure(MFAError('invalid_fields'))
    try:
        return JsonResponse(mfa_state(request.user))
    except MFAError as error:
        return failure(error)
    except DatabaseError:
        return failure(MFAError('factor_unavailable', 503))


def _authenticated_write(request, action):
    if not request.user.is_authenticated:
        return failure(MFAError('identity_unavailable', 401))
    try:
        if action == 'enroll':
            data = enroll_mfa(request.user, **_body(request, {'current_password'}, {'factor'}))
        elif action == 'confirm':
            data = confirm_mfa(request, **_body(request, {'revision', 'code'}))
        else:
            data = change_mfa(request, **_body(request, {'current_password', 'factor'}),
                              disable=action == 'disable')
        return JsonResponse(data)
    except MFAError as error:
        return failure(error)
    except DatabaseError:
        return failure(MFAError('factor_unavailable', 503))


@never_cache
@require_POST
@csrf_protect
@sensitive_post_parameters()
@sensitive_variables('request')
def enroll(request):
    return _authenticated_write(request, 'enroll')


@never_cache
@require_POST
@csrf_protect
@sensitive_post_parameters()
@sensitive_variables('request')
def confirm(request):
    return _authenticated_write(request, 'confirm')


@never_cache
@require_POST
@csrf_protect
@sensitive_post_parameters()
@sensitive_variables('request')
def disable(request):
    return _authenticated_write(request, 'disable')


@never_cache
@require_POST
@csrf_protect
@sensitive_post_parameters()
@sensitive_variables('request')
def recovery_codes(request):
    return _authenticated_write(request, 'recovery_codes')


@never_cache
@require_POST
@csrf_protect
@sensitive_post_parameters()
@sensitive_variables('request')
def challenge(request):
    try:
        user = complete_challenge(request, **_body(request, {'factor'}))
        from .views import identity_payload
        return JsonResponse(identity_payload(user))
    except MFAError as error:
        return failure(error)
    except DatabaseError:
        return failure(MFAError('factor_unavailable', 503))
