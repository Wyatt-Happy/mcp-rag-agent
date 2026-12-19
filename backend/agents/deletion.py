"""退役有来源的工具结果和整个关联检查点；未知终态内容仍阻断清理。"""
from django.db import transaction
from django.utils import timezone

from documents.models import DocumentVersion
from knowledge_bases.models import KnowledgeBase

from .models import AgentRun
from .services import _release_agent_quota


def _sources(run):
    ids = set()
    known = run.checkpoint_sources_known
    for call in run.tool_calls.all():
        values = call.source_version_ids
        if (not isinstance(values, list) or any(type(value) is not int or value < 1 for value in values)
                or len(set(values)) != len(values)):
            if call.status == 'completed' or call.result or call.status == 'authorized':
                known = False
            continue
        ids.update(values)
    if DocumentVersion.objects.filter(pk__in=ids, document__knowledge_base_id=run.knowledge_base_id).count() != len(ids):
        return None
    return sorted(ids) if known else None


def retire_version_results(version_id):
    if not transaction.get_connection().in_atomic_block:
        raise ValueError('Tool retirement requires a transaction')
    version = DocumentVersion.objects.select_related('document').get(pk=version_id)
    if version.status != 'withdrawn' or not hasattr(version, 'deletion_request'):
        raise ValueError('Source has not been withdrawn for deletion')
    KnowledgeBase.objects.select_for_update().get(pk=version.document.knowledge_base_id)
    # 按库扫描工具来源；运行量增长后增加版本-运行关联索引。
    for run in AgentRun.objects.select_for_update().filter(
            knowledge_base_id=version.document.knowledge_base_id).order_by('pk'):
        ids = _sources(run)
        # Even an unknown checkpoint may depend on a known tool result.
        targeted = any(isinstance(call.source_version_ids, list) and version_id in call.source_version_ids
                       for call in run.tool_calls.all())
        active_unknown = ids is None and run.status in {'pending', 'running', 'paused'}
        if not targeted and not active_unknown:
            continue
        # Retirement and budget reconciliation share the caller's transaction.
        # Preserve already booked tokens, release only unused capacity, and do
        # not commit a cancellation when budget reconciliation fails.
        _release_agent_quota(run)
        run.content_retired_at = run.content_retired_at or timezone.now()
        run.checkpoint = {}
        run.workflow_input = {}
        run.workflow_result = {}
        run.checkpoint_sources_known = True
        if run.status in {'pending', 'running', 'paused'}:
            run.status = 'cancelled'
            run.cancelled_at = timezone.now()
        run.save(update_fields=['content_retired_at', 'checkpoint', 'checkpoint_sources_known',
                                'status', 'cancelled_at', 'updated_at', 'workflow_input', 'workflow_result'])
        run.tool_calls.update(result={}, status='failed', error_code='source_deleted',
                              completed_at=timezone.now())


def library_assets_pending(library_id):
    for run in AgentRun.objects.filter(knowledge_base_id=library_id, content_retired_at__isnull=True):
        if _sources(run) is None and (run.checkpoint or run.workflow_input or run.workflow_result
                                     or run.tool_calls.filter(status='completed').exists()):
            return True
    return False
