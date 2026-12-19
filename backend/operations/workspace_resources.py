"""Finite native-workspace budgets on the existing capacity ledger."""
from django.conf import settings
from django.db import transaction

from identity.administration import current_administrator
from .models import QuotaBucket


def workspace_capacity_configuration():
    values = {
        'system_original_bytes': getattr(settings, 'MCP_RAG_WORKSPACE_SYSTEM_UPLOAD_BYTES', settings.MCP_RAG_KB_UPLOAD_QUOTA_BYTES),
        'user_original_bytes': getattr(settings, 'MCP_RAG_WORKSPACE_USER_UPLOAD_BYTES', settings.MCP_RAG_MAX_UPLOAD_BYTES),
        'knowledge_base_original_bytes': settings.MCP_RAG_KB_UPLOAD_QUOTA_BYTES,
        'model_tokens': settings.MCP_RAG_KB_MODEL_TOKEN_BUDGET,
        'qa_concurrency': getattr(settings, 'MCP_RAG_WORKSPACE_QA_CONCURRENCY', 5),
    }
    if (any(type(value) is not int or not 1 <= value < 2**63 for value in values.values())
            or values['user_original_bytes'] > min(values['system_original_bytes'], values['knowledge_base_original_bytes'])
            or values['user_original_bytes'] < settings.MCP_RAG_MAX_UPLOAD_BYTES
            or values['model_tokens'] < 640 or values['qa_concurrency'] > 5):
        raise ValueError('workspace_capacity_configuration_invalid')
    return values


def workspace_resource_plan(user_id, knowledge_base_id):
    config = workspace_capacity_configuration()
    rows = [
        ('system', 'system', 'original_bytes', config['system_original_bytes']),
        ('user', f'user:{user_id}', 'original_bytes', config['user_original_bytes']),
        ('knowledge_base', f'kb:{knowledge_base_id}', 'original_bytes', config['knowledge_base_original_bytes']),
    ]
    # Both existing auto and single-library endpoints are open in this image.
    for kind, key in (('system', 'system:workspace_qa'), ('knowledge_base', f'kb:{knowledge_base_id}')):
        rows.extend((kind, key, metric, config[metric]) for metric in ('model_tokens', 'qa_concurrency'))
    # Reserve a local accounting bucket on fresh Compose installs. It grants
    # no access. The operator can opt in later using the actual library ID.
    if settings.MCP_RAG_DEPLOYMENT_STATE_FILE or knowledge_base_id in settings.MCP_RAG_MINERU_ALLOWED_KB_IDS:
        rows.append(('knowledge_base', f'kb:{knowledge_base_id}', 'ocr_pages', settings.MCP_RAG_MINERU_DAILY_PAGE_LIMIT))
    return [dict(scope_kind=kind, scope_key=key, metric=metric, window_key='lifetime', limit=limit)
            for kind, key, metric, limit in rows]


def prepare_workspace_resources(actor, knowledge_base):
    from knowledge_bases.models import InstallationWorkspace
    if (not transaction.get_connection().in_atomic_block or current_administrator(actor) is None
            or not InstallationWorkspace.objects.filter(pk=1, created_by=actor, knowledge_base=knowledge_base).exists()
            or QuotaBucket.objects.exists()):
        raise ValueError('workspace_resources_require_empty_installation')
    rows = workspace_resource_plan(actor.pk, knowledge_base.pk)
    # Unique ledger constraints are the concurrency arbiter; no UPDATE/reset.
    for row in rows:
        QuotaBucket.objects.create(**row)
    return rows


def prepare_user_upload_resources(actor, subject, knowledge_base):
    if not transaction.get_connection().in_atomic_block or current_administrator(actor) is None:
        raise PermissionError('Current administrator transaction required')
    config = workspace_capacity_configuration()
    system = QuotaBucket.objects.select_for_update().filter(
        scope_kind='system', scope_key='system', metric='original_bytes', window_key='lifetime').first()
    library = QuotaBucket.objects.select_for_update().filter(
        scope_kind='knowledge_base', scope_key=f'kb:{knowledge_base.pk}', metric='original_bytes', window_key='lifetime').first()
    if (system is None or library is None or not system.enabled or not library.enabled
            or config['user_original_bytes'] > min(system.limit, library.limit)):
        raise ValueError('workspace_upload_capacity_unavailable')
    existing = list(QuotaBucket.objects.select_for_update().filter(
        scope_key=f'user:{subject.pk}', metric='original_bytes').order_by('pk'))
    if existing:
        if (len(existing) != 1 or existing[0].scope_kind != 'user' or existing[0].window_key != 'lifetime'
                or not existing[0].enabled or existing[0].limit > min(system.limit, library.limit)):
            raise ValueError('workspace_user_capacity_inconsistent')
        return existing[0]
    return QuotaBucket.objects.create(scope_kind='user', scope_key=f'user:{subject.pk}',
        metric='original_bytes', window_key='lifetime', limit=config['user_original_bytes'])
