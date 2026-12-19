"""Administrator switch for web search; audited, revision-checked."""
import json

from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from documents.models import WorkspaceEvent
from documents.workspace_directory import _read_boundary
from identity.administration_views import require_workspace_administrator

from .models import WebSearchPolicy
from .web_search import web_search_configured


def _state(policy):
    return {'enabled': policy.enabled, 'revision': policy.revision, 'configured': web_search_configured(),
            'updated_at': policy.updated_at.isoformat() if policy.updated_at else None}


@_read_boundary
@require_http_methods(['GET', 'PUT'])
def web_search_policy(request):
    administrator = require_workspace_administrator(request.user)
    if request.method == 'GET':
        return JsonResponse(_state(WebSearchPolicy.objects.filter(pk=1).first() or WebSearchPolicy(pk=1)))
    try:
        body = json.loads(request.body or b'{}')
    except ValueError:
        return JsonResponse({'detail': 'Invalid request'}, status=400)
    if (not isinstance(body, dict) or type(body.get('enabled')) is not bool
            or type(body.get('expected_revision')) is not int
            or not isinstance(body.get('reason'), str) or not body['reason'].strip()):
        return JsonResponse({'detail': '请填写原因'}, status=400)
    if body['enabled'] and not web_search_configured():
        return JsonResponse({'detail': '请先配置自己的搜索服务地址'}, status=400)
    with transaction.atomic():
        policy = WebSearchPolicy.objects.select_for_update().get_or_create(pk=1)[0]
        if policy.revision != body['expected_revision']:
            return JsonResponse({'detail': 'web_search_policy_changed'}, status=409)
        policy.enabled = body['enabled']
        policy.revision += 1
        policy.reason = body['reason'].strip()[:500]
        policy.updated_by = administrator
        policy.updated_at = timezone.now()
        policy.save()
        WorkspaceEvent.objects.create(actor=administrator, action='web_search_policy', target_type='web_search',
                                      target_id=1, revision=policy.revision, result='allowed',
                                      details={'reason': policy.reason, 'enabled': policy.enabled})
    return JsonResponse(_state(policy))
