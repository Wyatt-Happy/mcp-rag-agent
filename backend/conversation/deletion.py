"""按已冻结来源退役回合；无法证明来源的历史副本仍阻断物理删除。"""
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from documents.models import DocumentVersion
from documents.read_binding import bind_document_reads
from documents.rls_context import document_rls_enabled
from knowledge_bases.models import KnowledgeBase

from .models import ConversationExecution, ConversationMessage, ConversationRun, StreamEvent
from .automatic_scope import automatic_scope_available, run_library_ids, run_version_ids


def source_versions(run):
    """None是未知；空列表仅表示新流程明确冻结的无来源运行。"""
    try:
        library_ids = run_library_ids(run, require_selected=True)
        candidate_ids = run_version_ids(run)
    except (ValueError, TypeError, PermissionError):
        return None
    ids = run.source_version_ids
    if ids is None:
        from .models import RunReplay
        from .replay import _digest
        snapshot = RunReplay.objects.filter(run=run).first()
        if (snapshot is None or not isinstance(snapshot.sources, list)
                or snapshot.sha256 != _digest([snapshot.manifest, snapshot.sources, snapshot.limitations])
                or any(not isinstance(source, dict) or type(source.get('version_id')) is not int
                       or source['version_id'] < 1 for source in snapshot.sources)):
            return None
        ids = sorted({source['version_id'] for source in snapshot.sources})
    if (not isinstance(ids, list) or any(type(value) is not int or value < 1 for value in ids)
            or len(set(ids)) != len(ids)):
        return None
    if candidate_ids is not None and not set(ids).issubset(candidate_ids):
        return None
    if DocumentVersion.objects.filter(pk__in=ids,
            document__knowledge_base_id__in=library_ids).count() != len(ids):
        return None
    return ids


def sources_available(run, *, user=None):
    try:
        library_ids = run_library_ids(run)
    except (ValueError, TypeError, PermissionError):
        return False
    if run.content_retired_at is not None:
        return False
    if run.scope_mode == 'auto':
        if user is None or not automatic_scope_available(user, run):
            return False
        if run.scope_snapshot['state'] == 'pending':
            from .asset_access import run_sources_known
            return run_sources_known(run, allow_pending=True)
    if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False):
        from .asset_access import run_sources_known
        if not run_sources_known(run, allow_pending=True):
            return False
    # A relation-loaded owner has no authenticated session revisions. Never
    # manufacture a fresh identity from it to keep an old stream alive.
    if document_rls_enabled() and user is None:
        return False
    if user is not None and user.pk != run.conversation.owner_id:
        return False
    with bind_document_reads(user, 'read'):
        ids = source_versions(run)
        if ids is None:
            if run.source_version_ids is not None or run.status not in {'queued', 'running'}:
                return False
            if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False) and not (
                    run.source_state == 'pending' and not run.answer and run.citations == []
                    and run.standard_source_contexts == {}):
                return False
            ids = []
        elif (run.scope_mode == 'auto' and run.scope_snapshot['state'] == 'selected'
                and run.source_state == 'empty' and ids == run.source_version_ids == []
                and run.citations == [] and run.standard_source_contexts == {}
                and run.applicability_context == {}):
            # This read already checked the live session, policy and exact QA
            # scope. Only an explicitly frozen empty set has no standards to
            # resolve. Unknown, replay-derived or cited sources stay below.
            return True
        versions = DocumentVersion.objects.filter(
            pk__in=ids, status='searchable', deletion_request__isnull=True,
            document__knowledge_base_id__in=library_ids)
        if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False):
            from documents.workspace import visible_file_versions
            from .asset_access import library_read_available
            # The automatic check above already proved the exact current QA
            # library set. Single-library runs still require this separate gate.
            if user is None or run.scope_mode != 'auto' and any(
                    not library_read_available(user, library_id) for library_id in library_ids):
                return False
            if ids:
                versions = versions.filter(pk__in=visible_file_versions(user, purpose='qa').values('pk'))
        if ids and versions.count() != len(ids):
            return False
        from .standard_context import standard_sources_current
        return standard_sources_current(user or run.conversation.owner, run, ids)


def _unresolved_scope_assets():
    from .asset_access import run_sources_known
    for run in ConversationRun.objects.select_related('conversation').filter(content_retired_at__isnull=True):
        try:
            run_library_ids(run)
        except (ValueError, TypeError, PermissionError):
            return True
        if run.scope_mode == 'auto' and (not run_sources_known(run, allow_pending=True)
                or run.source_version_ids is not None and source_versions(run) is None):
            return True
    return ConversationMessage.objects.filter(
        conversation__knowledge_base__isnull=True, run__isnull=True).exists()


def retire_version_memory(version_id):
    """调用者持有库锁和撤下版本；未知在途运行取消，未知历史不冒充已清理。"""
    if not transaction.get_connection().in_atomic_block:
        raise ValueError('Memory retirement requires a transaction')
    version = DocumentVersion.objects.select_related('document').get(pk=version_id)
    if version.status != 'withdrawn' or not hasattr(version, 'deletion_request'):
        raise ValueError('Source has not been withdrawn for deletion')
    if _unresolved_scope_assets():
        raise ValueError('Conversation scope is unresolved')
    KnowledgeBase.objects.select_for_update().get(pk=version.document.knowledge_base_id)
    # bounded data is unproven; add a run/source association index
    # only when actual volume warrants it. Unknown scope blocks cleanup above.
    runs = ConversationRun.objects.select_for_update(of=('self',)).select_related('conversation').filter(
        content_retired_at__isnull=True).order_by('pk')
    for run in runs:
        if version.document.knowledge_base_id not in run_library_ids(run):
            continue
        ids = source_versions(run)
        active_unknown = ids is None and run.status in {'queued', 'running'}
        if not active_unknown and (ids is None or version_id not in ids):
            continue
        if run.status == 'awaiting_input':
            from .services import _cancel_locked_run
            _cancel_locked_run(run, reason='access_revoked', defer_quota=True)
        from .clarification import retire_clarification
        retire_clarification(run)
        run.question = ''
        run.answer = ''
        run.citations = []
        run.content_retired_at = run.content_retired_at or timezone.now()
        run.error_code = 'source_deleted'
        if run.status in {'queued', 'running'}:
            run.status = 'cancelled'
            run.completed_at = timezone.now()
        run.save(update_fields=['question', 'answer', 'citations', 'content_retired_at',
                                'error_code', 'status', 'completed_at'])
        ConversationExecution.objects.filter(run=run).update(checkpoint={})
        run.messages.update(content='', citations=[])
        # Control receipts contain no generated body and remain the durable
        # accounting retry truth. Retention cleanup must preserve them.
        StreamEvent.objects.filter(run=run).exclude(event_type='control_receipt').update(payload={})


def library_assets_pending(library_id):
    if _unresolved_scope_assets():
        return True
    if ConversationMessage.objects.filter(
            conversation__knowledge_base_id=library_id, run__isnull=True).exists():
        return True
    for run in ConversationRun.objects.select_related('conversation').filter(
            content_retired_at__isnull=True):
        if library_id not in run_library_ids(run):
            continue
        if source_versions(run) is None and run.status not in {'queued', 'running'}:
            return True
    return False
