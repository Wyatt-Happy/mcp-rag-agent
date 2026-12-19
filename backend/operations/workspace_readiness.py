"""Read-only setup gaps; configuration evidence never claims a working RAG."""
from urllib.parse import urlsplit

from django.conf import settings
from django.db import DatabaseError
from django.views.decorators.cache import never_cache
from rest_framework.decorators import api_view
from rest_framework.response import Response

from conversation.asset_access import current_session_matches
from identity.administration import current_administrator
from identity.installation import InstallationError
from identity.services import ServiceAccountDenied, authorize_service_account, verify_service_account_audit_chain
from knowledge_bases.installation_scope import installation_workspace
from model_gateway.dependencies import configuration_snapshot, effective_embedding, snapshot_is_current
from operations.authorization_gate import AuthorizationAnchorGateError, anchor_gate_enabled, require_authorization_anchor
from operations.resource_pressure import ResourcePressureError, pressure_enabled, require_resource_capacity


def _admit(actor):
    if not current_session_matches(actor) or current_administrator(actor) is None:
        raise PermissionError('Current administrator required')


def workspace_readiness(actor):
    _admit(actor)
    checks = []

    def add(code, configured, message):
        checks.append({'code': code, 'configured': configured, 'message': message})

    try:
        receipt = installation_workspace()
        add('workspace_scope', True, '默认接收范围已建立。')
    except InstallationError:
        receipt = None
        add('workspace_scope', False, '请部署者对准确空业务实例执行工作区初始化。')
    trust = False
    if receipt is not None and anchor_gate_enabled():
        try:
            require_authorization_anchor('knowledge_base', receipt.knowledge_base_id)
            trust = True
        except AuthorizationAnchorGateError:
            pass
    add('authorization_trust', trust, '授权封存基线及刷新已配置。' if trust
        else '请部署者建立并持续刷新授权封存基线；当前不能确认正式授权门禁就绪。')
    try:
        chat = configuration_snapshot('chat')
        configured = not chat.get('disabled') and snapshot_is_current(chat, 'chat')
    except (ValueError, TypeError, KeyError):
        configured = False
    add('chat_model', configured, '对话绑定已配置，实际效果以文件问答验证为准。' if configured
        else '请在模型配置中验证并启用对话模型。')
    embedding = effective_embedding()
    if embedding['status'] == 'configured':
        message = f"向量模型 {embedding['label']}"
    elif embedding['managed']:
        message = '向量模型校验失败。'
    else:
        message = '请在模型配置中验证并启用向量模型。'
    add('embedding_model', embedding['status'] == 'configured', message)
    for code, id_setting, revision_setting, scope, label in (
            ('classification_machine', 'MCP_RAG_INTAKE_CLASSIFY_SERVICE_ACCOUNT_ID',
             'MCP_RAG_INTAKE_CLASSIFY_SERVICE_CREDENTIAL_REVISION', 'documents.intake_classify', '归属处理'),
            ('parse_machine', 'MCP_RAG_PARSE_SERVICE_ACCOUNT_ID',
             'MCP_RAG_PARSE_SERVICE_CREDENTIAL_REVISION', 'ingestion.parse', '解析')):
        try:
            authorize_service_account(getattr(settings, id_setting),
                credential_revision=getattr(settings, revision_setting), scope=scope)
            configured = True
        except ServiceAccountDenied:
            configured = False
        add(code, configured, f'{label}机器身份已配置；尚需实际任务验证消费。' if configured
            else f'请部署者签发并接入有效的{label}机器身份。')
    broker = urlsplit(settings.CELERY_BROKER_URL)
    from ingestion.tasks import _broker_allowed
    add('private_broker', broker.scheme in {'redis', 'rediss'} and _broker_allowed(),
        '解析服务需要私有 Redis、同版工作进程与单个调度进程；配置不代表已消费任务。')
    collector = False
    try:
        from operations.resource_pressure_sampling import collector_configuration
        definition, _, _, _ = collector_configuration()
        account = authorize_service_account(definition['service_account_id'],
            credential_revision=definition['credential_revision'],
            scope='operations.resource_pressure:' + definition['host_id'])
        collector = verify_service_account_audit_chain(account.pk)
    except (ResourcePressureError, ServiceAccountDenied):
        pass
    add('resource_collector', collector, '容量采集身份与来源已绑定；连续采样及持久目录仍需部署验收。' if collector
        else '请部署者签发容量采集机器身份，并绑定真实主机来源与独占持久目录。')
    capacity = False
    if pressure_enabled():
        try:
            for action in ('upload', 'parse', 'publish', 'generate'):
                require_resource_capacity(action)
            capacity = True
        except ResourcePressureError:
            pass
    add('resource_observations', capacity, '当前资源采样通过原门禁。' if capacity
        else '请部署者配置并持续采集真实容量；缺失或过期时处理会暂停。')
    _admit(actor)
    return {'configuration_complete': all(row['configured'] for row in checks),
        'business_ready': False, 'checks': checks,
        'message': '这里只检查当前配置；真实上传、解析、索引和带出处回答需要独立验收。'}


@never_cache
@api_view(['GET'])
def readiness(request):
    if request.query_params:
        return Response({'detail': 'Invalid readiness request'}, status=400)
    try:
        return Response(workspace_readiness(request.user))
    except PermissionError:
        return Response({'detail': 'Current administrator required'}, status=403)
    except DatabaseError:
        return Response({'detail': 'Deployment readiness unavailable'}, status=503)
