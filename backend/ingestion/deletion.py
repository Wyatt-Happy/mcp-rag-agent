"""Owner cleanup of stored parsing evidence after authorized withdrawal."""
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from documents.models import DocumentVersion
from .models import ContentChunk, MineruJob, ParseArtifact, ParseTask


def external_assets_pending(version_id):
    return MineruJob.objects.filter(task__version_id=version_id).exists()


def parser_still_running(version_id):
    return ParseTask.objects.filter(version_id=version_id, sandbox_status=ParseTask.SandboxStatus.RUNNING).exists()


def cancel_version_work(version_id):
    if not transaction.get_connection().in_atomic_block or not DocumentVersion.objects.filter(
            pk=version_id, status='withdrawn', deletion_request__status='pending').exists():
        raise ValueError('Cancellation requires authorized withdrawn source')
    if (getattr(settings, 'MCP_RAG_DOCUMENT_RLS_ENABLED', False)
            or getattr(settings, 'MCP_RAG_NATIVE_TEXT_EXECUTION_DATABASE_BINDING', None) is not None):
        raise ValueError('Protected parse deletion requires its authenticated lifecycle')
    from .services import _ordinary_parse_lifecycle_retained, _release_parse_quota
    with transaction.atomic():
        for task in (ParseTask.objects.select_for_update().select_related('version')
                     .filter(version_id=version_id, status__in=['queued', 'processing']).order_by('pk')):
            if _ordinary_parse_lifecycle_retained(task):
                continue
            running = task.sandbox_status == ParseTask.SandboxStatus.RUNNING
            quota = None if running else _release_parse_quota(task)
            task.status = ParseTask.Status.CANCELLED
            task.error_code = 'source_deleted'
            task.completed_at = timezone.now()
            if not running:
                task.sandbox_status = ParseTask.SandboxStatus.CANCELLED
                if quota is not None:
                    task.sandbox_record = {**task.sandbox_record, 'quota': quota}
            task.save(update_fields=['status', 'error_code', 'completed_at',
                                     'sandbox_status', 'sandbox_record', 'updated_at'])


def purge_version_evidence(version_id):
    if not transaction.get_connection().in_atomic_block or not DocumentVersion.objects.filter(
            pk=version_id, status='withdrawn', deletion_request__status='pending').exists():
        raise ValueError('Core purge requires authorized withdrawn source')
    if (getattr(settings, 'MCP_RAG_DOCUMENT_RLS_ENABLED', False)
            or getattr(settings, 'MCP_RAG_NATIVE_TEXT_EXECUTION_DATABASE_BINDING', None) is not None):
        raise ValueError('Protected parse deletion requires its authenticated lifecycle')
    from .services import _ordinary_parse_lifecycle_retained, _release_parse_quota
    with transaction.atomic():
        tasks = list(ParseTask.objects.select_for_update().select_related('version')
                     .filter(version_id=version_id).order_by('pk'))
        if any(_ordinary_parse_lifecycle_retained(task)
               or task.sandbox_status == ParseTask.SandboxStatus.RUNNING for task in tasks):
            raise ValueError('Retained parse execution requires its owning deletion lifecycle')
        for task in tasks:
            quota = _release_parse_quota(task)
            task.status = ParseTask.Status.CANCELLED
            task.error_code = 'source_deleted'
            task.completed_at = timezone.now()
            task.sandbox_status = ParseTask.SandboxStatus.CANCELLED
            task.sandbox_record = {'quota': quota} if quota is not None else {}
            task.save(update_fields=['status', 'error_code', 'completed_at',
                                     'sandbox_status', 'sandbox_record', 'updated_at'])
        ParseArtifact.objects.filter(task__version_id=version_id).update(processing_record={}, review_notes='')
        ContentChunk.objects.filter(version_id=version_id).update(
            text='', locator={}, source_spans=[], section_path=[], table_data={}, context_header='', is_current=False)
