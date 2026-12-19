"""同源会话与CSRF保护的最小应急控制接口。"""
import json

from django.http import JsonResponse
from django.utils.dateparse import parse_datetime
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_POST

from .break_glass import (approve_break_glass, inspect_break_glass_control,
                         register_break_glass, request_break_glass, review_break_glass)


def _payload(request, fields):
    if not request.user.is_authenticated:
        raise PermissionError('Authentication required')
    if request.content_type != 'application/json':
        raise ValueError('Expected JSON')
    payload = json.loads(request.body)
    if not isinstance(payload, dict) or set(payload) != set(fields):
        raise ValueError('Invalid emergency request')
    return payload


def _respond(request, fields, operation, *, created=False):
    try:
        result = operation(_payload(request, fields))
    except PermissionError:
        return JsonResponse({'detail': 'Emergency action denied'}, status=403)
    except (ValueError, UnicodeError, RecursionError, TypeError):
        return JsonResponse({'detail': 'Invalid emergency request'}, status=400)
    return JsonResponse(result, status=201 if created else 200)


@never_cache
@csrf_protect
@require_POST
def accounts(request):
    def register(payload):
        account = register_break_glass(request.user, **payload)
        return {'id': account.pk, 'subject_id': account.subject_id, 'status': 'frozen'}
    return _respond(request, {'subject_id', 'custodian_ids', 'expected_revision', 'reason'}, register, created=True)


@never_cache
@csrf_protect
@require_POST
def requests(request, pk):
    def create(payload):
        if not isinstance(payload['expires_at'], str):
            raise ValueError('Invalid expiry')
        payload['expires_at'] = parse_datetime(payload['expires_at'])
        item = request_break_glass(request.user, pk, **payload)
        return {'id': item.pk, 'status': item.status, 'expires_at': item.expires_at.isoformat()}
    return _respond(request, {'knowledge_base_id', 'action', 'expires_at', 'reason'}, create, created=True)


@never_cache
@csrf_protect
@require_POST
@sensitive_post_parameters()
@sensitive_variables('payload')
def approve(request, pk):
    def confirm(payload):
        item = approve_break_glass(request.user, pk, **payload)
        return {'id': item.pk, 'status': item.status, 'expires_at': item.expires_at.isoformat()}
    return _respond(request, {'otp'}, confirm)


@never_cache
@csrf_protect
@require_POST
def control(request, pk):
    return _respond(request, set(), lambda payload: inspect_break_glass_control(request.user, pk))


@never_cache
@csrf_protect
@require_POST
def review(request, pk):
    def reviewed(payload):
        account = review_break_glass(request.user, pk, **payload)
        return {'id': account.pk, 'status': 'frozen', 'review_required': account.review_required}
    return _respond(request, {'reason'}, reviewed)
