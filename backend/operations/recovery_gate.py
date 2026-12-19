"""Recovery fences are independent of restored user/library grants."""
from django.conf import settings
from django.db import DatabaseError
from django.http import JsonResponse


def recovery_locked():
    if settings.MCP_RAG_RECOVERY_LOCK:
        return True
    from knowledge_bases.models import KnowledgeBase
    try:
        return KnowledgeBase.objects.filter(recovery_authorization_pending=True).exists()
    except DatabaseError:
        return True


class RecoveryGateMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path_info != '/api/health/' and recovery_locked():
            response = JsonResponse({'code': 'recovery_in_progress',
                'detail': '恢复核验尚未完成，业务访问暂时关闭。'}, status=503)
            response['Cache-Control'] = 'no-store'
            response['Retry-After'] = '60'
            return response
        return self.get_response(request)

    def process_exception(self, request, exception):
        from .disk_space import DiskSpaceError
        if isinstance(exception, DiskSpaceError):
            response = JsonResponse({
                'code': str(exception), 'detail': '写入空间暂不可用，本次未完成，请稍后重试。',
            }, status=503)
            response['Cache-Control'] = 'no-store'
            response['Retry-After'] = '30'
            return response
        from knowledge_bases.provisioning import ScopeProvisionError
        if isinstance(exception, ScopeProvisionError):
            response = JsonResponse({
                'code': 'scope_provisioning_required',
                'detail': '创建范围需要有效候选及独立签名批准；本次未创建，请联系管理员。',
            }, status=409)
            response['Cache-Control'] = 'no-store'
            return response
        from .resource_pressure import ResourcePressureError
        if isinstance(exception, ResourcePressureError):
            response = JsonResponse({
                'code': exception.code,
                'detail': '资源压力限制或容量状态暂不可用；本次新增处理暂停，请稍后重试或联系运维。',
            }, status=429 if exception.code == 'resource_pressure_paused' else 503)
            response['Cache-Control'] = 'no-store'
            response['Retry-After'] = '30'
            return response
        from .authorization_gate import AuthorizationAnchorGateError
        if isinstance(exception, AuthorizationAnchorGateError):
            response = JsonResponse({
                'code': exception.code,
                'detail': '可信授权审计锚点暂不可用，本次操作未提交；这不代表运维隔离已完成。',
                'operation_committed': False,
                'isolation_confirmed': False,
            }, status=503)
            response['Cache-Control'] = 'no-store'
            return response
        from knowledge_bases.audit_chain import AuthorizationAuditIntegrityError
        if not isinstance(exception, AuthorizationAuditIntegrityError):
            return None
        response = JsonResponse({
            'code': 'authorization_audit_integrity_failed',
            'detail': '授权审计完整性异常，本次操作（含撤权）未提交。需要运维执行安全隔离；当前尚未确认隔离完成。',
            'operation_committed': False,
            'isolation_confirmed': False,
        }, status=503)
        response['Cache-Control'] = 'no-store'
        return response
