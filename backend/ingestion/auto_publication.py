"""Durable, bounded publication of ordinary workspace uploads.

The database event is the intent; Celery messages are disposable notifications.
The current administrator and immutable source are checked on every attempt.
"""
import errno
import logging
import time
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import DatabaseError, transaction
from django.db.models import CharField, Exists, OuterRef, Q
from django.db.models.fields.json import KeyTextTransform
from django.db.models.functions import Cast
from django.utils import timezone

from agent_runtime.diagnostics import Fault, report_failure
from documents.models import DocumentEvent, DocumentVersion
from knowledge_bases.workspace_administration import workflow_administrator, workspace_workflows_enabled
from model_gateway.dependencies import ModelConfigurationChanged, embedding_write_snapshot, snapshot_is_current
from operations.resource_pressure import ResourcePressureError, require_resource_capacity
from retrieval.embedding_cache import warm_chunks

from .models import ContentChunk, ParseArtifact, ParseTask
from .services import (publish_parsed_version, review_parse_artifact, _ordinary_parse_lifecycle_retained,
                       _require_latest_task, _require_source_admission, _source_actor_allowed)

AUTO_NOTES = '自动发布：用户上传默认无需审核'
PUBLICATION_EVENT = 'automatic_publication'
PUBLICATION_RETRY_DELAYS = (30, 120, 600)
PUBLICATION_MAX_ATTEMPTS = 1 + len(PUBLICATION_RETRY_DELAYS)
PUBLICATION_TIME_LIMIT = 2 * 3600
# Longer than the hard Celery limit: only reclaim after its termination allowance.
PUBLICATION_LEASE_SECONDS = PUBLICATION_TIME_LIMIT + 60
PUBLICATION_TRANSIENT_CODES = frozenset({'embedding_upstream_unavailable', 'embedding_deadline',
                                        'disk_space_busy', 'disk_space_exhausted',
                                        'milvus_transport_unavailable', 'milvus_request_timeout'})
logger = logging.getLogger(__name__)


class PublicationBlocked(ValueError):
    """A fixed safe code, not exception text from a provider or source file."""


def administrator_actor():
    from identity.models import AdministratorBinding, IdentityState, ManagedLocalIdentity
    binding = AdministratorBinding.objects.select_related('user').filter(pk=1).first()
    if binding is None:
        return None
    user = binding.user
    user._identity_revision = IdentityState.objects.filter(user=user).values_list('revision', flat=True).first()
    user._mfa_revision = ManagedLocalIdentity.objects.filter(user=user).values_list('revision', flat=True).first()
    return user


def _ordinary_completed(task):
    return (workspace_workflows_enabled()
        and task.status in {ParseTask.Status.DONE, ParseTask.Status.REVIEW}
        and task.sandbox_status == ParseTask.SandboxStatus.COMPLETED
        and task.completed_at is not None and not _ordinary_parse_lifecycle_retained(task)
        and (task.parser in {'text', 'docx', 'xlsx', 'xls'}
             or task.parser == 'pdf' and isinstance(task.config_snapshot, dict)
             and task.config_snapshot.get('actual_parser') == 'mineru'))


def record_publication(artifact, task):
    """Called inside parse completion; also repairs a lost historical notification."""
    if not _ordinary_completed(task) or artifact.task_id != task.pk:
        return None
    event, _ = DocumentEvent.objects.get_or_create(
        event_key=f'auto-publish:{task.pk}:{artifact.pk}',
        defaults={'event_type': PUBLICATION_EVENT, 'version_id': task.version_id,
            'payload': {'task_id': task.pk, 'artifact_id': artifact.pk,
                        'generation': task.generation, 'source_sha256': artifact.source_sha256}})
    return event


def _events():
    return DocumentEvent.objects.filter(event_type=PUBLICATION_EVENT)


def _due(now):
    return (Q(status='pending')
        | Q(status='failed', locked_until__lte=now, attempts__lt=PUBLICATION_MAX_ATTEMPTS)
        | Q(status='processing', locked_until__lte=now))


def notify_publication(task_id):
    from .tasks import _broker_allowed, auto_publish as task
    if not _broker_allowed():
        return False
    try:
        task.apply_async(args=(task_id,), retry=False)
        return True
    except Exception as error:
        # Never put provider/broker exception bodies (potential credentials) in logs.
        report_failure(Fault.QUEUE, error, batch=task_id, logger=logger)
        return False


def deliver_publications(*, limit=100):
    if type(limit) is not int or not 0 < limit <= 1000:
        raise ValueError('Invalid publication delivery bounds')
    from operations.recovery_gate import recovery_locked
    result = {'delivered': 0, 'delivery_failed': 0}
    if not workspace_workflows_enabled() or recovery_locked():
        return result
    # Repair only ordinary current completed parses, never retained/native evidence.
    # PostgreSQL cannot compare a JSON scalar directly with a bigint column.
    registered = _events().alias(
        _task_id_text=Cast(KeyTextTransform('task_id', 'payload'), CharField()),
    ).filter(_task_id_text=Cast(OuterRef('pk'), CharField()))
    tasks = (ParseTask.objects.filter(~Exists(registered), status__in=['done', 'review'],
        sandbox_status='completed', completed_at__isnull=False,
        parseartifact__isnull=False, version__deletion_request__isnull=True)
        .filter(Q(parser__in=['text', 'docx', 'xlsx', 'xls']) | Q(parser='pdf', config_snapshot__actual_parser='mineru'))
        .exclude(version__status='withdrawn')
        .exclude(sandbox_record__has_any_keys=('native_execution', 'native_product', 'native_cleanup', 'supervision'))
        .select_related('parseartifact').order_by('pk')[:limit])
    for task in tasks:
        artifact = getattr(task, 'parseartifact', None)
        if artifact is not None:
            record_publication(artifact, task)
    for event in _events().filter(_due(timezone.now())).order_by('pk')[:limit]:
        key = 'delivered' if notify_publication(event.payload.get('task_id')) else 'delivery_failed'
        result[key] += 1
    return result


def _fail_locked(event, code, *, retryable, index_nodes=None):
    event.status = DocumentEvent.Status.FAILED
    event.last_error = code
    event.claim_token = ''
    event.worker_id = ''
    event.locked_until = (timezone.now() + timedelta(seconds=PUBLICATION_RETRY_DELAYS[event.attempts - 1])
        if retryable and 0 < event.attempts < PUBLICATION_MAX_ATTEMPTS else None)
    fields = ['status', 'attempts', 'last_error', 'claim_token', 'worker_id', 'locked_until']
    if index_nodes is not None:
        event.payload = {**event.payload, 'index_nodes': index_nodes}
        fields.append('payload')
    event.save(update_fields=fields)


@transaction.atomic
def claim_publication(task_id):
    from operations.recovery_gate import recovery_locked
    if (not workspace_workflows_enabled() or recovery_locked()
            or type(task_id) is not int or task_id < 1):
        return None
    event = _events().select_for_update().filter(payload__task_id=task_id).first()
    now = timezone.now()
    if event is None or event.status == DocumentEvent.Status.COMPLETED:
        return None
    if event.status == DocumentEvent.Status.PROCESSING:
        if event.locked_until is not None and event.locked_until <= now:
            _fail_locked(event, 'publication_worker_lost', retryable=True)
        return None
    if event.attempts >= PUBLICATION_MAX_ATTEMPTS or (event.status == DocumentEvent.Status.FAILED
            and (event.locked_until is None or event.locked_until > now)):
        return None
    try:
        require_resource_capacity('publish')
    except ResourcePressureError:
        return None  # Pause does not consume an execution attempt.
    event.status = DocumentEvent.Status.PROCESSING
    event.attempts += 1
    event.claim_token = uuid.uuid4().hex
    event.worker_id = 'automatic-publication'
    event.locked_until = now + timedelta(seconds=PUBLICATION_LEASE_SECONDS)
    event.last_error = ''
    event.payload.pop('index_nodes', None)
    if 'embedding' not in event.payload:
        try:
            event.payload['embedding'] = embedding_write_snapshot()
        except ModelConfigurationChanged:
            # Persist a terminal first attempt. An empty snapshot cannot pass admission.
            event.payload['embedding'] = {}
            event.save(update_fields=['payload'])
            _fail_locked(event, 'model_changed', retryable=False)
            return None
    event.save(update_fields=['status', 'attempts', 'claim_token', 'worker_id', 'locked_until', 'last_error', 'payload'])
    return event


def _owned(event_id, token, *, lock=False):
    query = _events().select_for_update() if lock else _events()
    return query.filter(pk=event_id, status='processing', claim_token=token,
                        locked_until__gt=timezone.now()).first() if token else None


@transaction.atomic
def finish_publication(event_id, token, *, code='', retryable=False, index_nodes=None):
    event = _owned(event_id, token, lock=True)
    if event is None:
        return False
    if code:
        _fail_locked(event, code, retryable=retryable, index_nodes=index_nodes)
    else:
        event.status = DocumentEvent.Status.COMPLETED
        event.completed_at = timezone.now()
        event.claim_token, event.worker_id, event.locked_until, event.last_error = '', '', None, ''
        fields = ['status', 'completed_at', 'claim_token', 'worker_id', 'locked_until', 'last_error']
        if index_nodes is not None:
            event.payload = {**event.payload, 'index_nodes': index_nodes}
            fields.append('payload')
        event.save(update_fields=fields)
    return True


def _admit(event, actor, *, verify_bytes=True):
    from operations.recovery_gate import recovery_locked
    from documents.model_dependencies import require_upload_models
    from documents.verification import verify_private_object, ObjectVerificationError
    from knowledge_bases.services import Conflict
    if recovery_locked():
        raise PublicationBlocked('recovery_in_progress')
    if actor is None or workflow_administrator(actor) is None:
        raise PublicationBlocked('administrator_unavailable')
    if _owned(event.pk, event.claim_token) is None:
        raise PublicationBlocked('publication_claim_changed')
    task = ParseTask.objects.select_related('version__document__knowledge_base', 'parseartifact').get(
        pk=event.payload['task_id'])
    artifact = task.parseartifact
    if not _ordinary_completed(task):
        raise PublicationBlocked('parse_not_publishable')
    if (task.generation != event.payload['generation'] or artifact.pk != event.payload['artifact_id']
            or task.version_id != event.version_id
            or task.version.sha256 != event.payload['source_sha256']
            or artifact.source_sha256 != task.version.sha256):
        raise PublicationBlocked('source_changed')
    _require_latest_task(task)
    version = task.version
    if (version.status not in {'review', 'searchable'} or hasattr(version, 'deletion_request')
            or version.document.globally_blocked or version.document.workspace_deleted_at is not None):
        raise PublicationBlocked('source_unavailable')
    if (artifact.quality_status not in {'ready', 'review', 'approved'}
            or not isinstance(artifact.processing_record, dict)
            or artifact.processing_record.get('incomplete_pages')
            or not ContentChunk.objects.filter(parse_artifact=artifact, version=version).exists()):
        raise PublicationBlocked('parse_not_publishable')
    _require_source_admission(version)
    upload = version.completed_uploads.order_by('pk').first()
    if upload is not None:
        try:
            require_upload_models(upload, allow_published=False)
        except Conflict:
            raise PublicationBlocked('model_changed') from None
    if not snapshot_is_current(event.payload['embedding'], 'embedding'):
        raise PublicationBlocked('model_changed')
    if event.payload['embedding'] != embedding_write_snapshot():
        raise PublicationBlocked('model_changed')
    if not _source_actor_allowed(version, task):
        raise PublicationBlocked('source_actor_not_authorized')
    require_resource_capacity('publish')
    if verify_bytes:
        try:
            verify_private_object(version.object_key, version.sha256,
                                  expected_size=version.size, max_bytes=settings.MCP_RAG_MAX_UPLOAD_BYTES)
        except ObjectVerificationError:
            raise PublicationBlocked('source_changed') from None
    return task, artifact


def _published(task, artifact):
    from retrieval.models import IndexGeneration
    return task.version.status == 'searchable' and IndexGeneration.objects.filter(
        knowledge_base_id=task.version.document.knowledge_base_id, status='active',
        entries__chunk__parse_artifact=artifact).exists()


def _publication_failure(error):
    """Return a safe reason and retry decision together, before discarding the exception."""
    from billiard.exceptions import SoftTimeLimitExceeded

    if isinstance(error, PermissionError):
        return 'publication_not_permitted', False
    if isinstance(error, (FileNotFoundError, NotADirectoryError, IsADirectoryError)):
        return 'publication_source_invalid', False
    if isinstance(error, PublicationBlocked):
        return str(error), False
    if isinstance(error, ModelConfigurationChanged) or str(error) == 'model_changed':
        return 'model_changed', False
    if isinstance(error, DatabaseError):
        cause = error.__cause__
        state = getattr(cause, 'sqlstate', getattr(cause, 'pgcode', None))
        # Serialization failure, deadlock or lock unavailable. Never infer retry from SQL text.
        if state in {'40001', '40P01', '55P03'}:
            return 'publication_database_busy', True
        return 'publication_failed', False
    if str(error) in PUBLICATION_TRANSIENT_CODES:
        return str(error), True
    if isinstance(error, (TimeoutError, SoftTimeLimitExceeded)):
        return 'publication_timeout', True
    if isinstance(error, ResourcePressureError):
        return 'resource_pressure_unavailable', True
    if isinstance(error, OSError) and error.errno == errno.ENOSPC:
        return 'disk_space_exhausted', True
    if isinstance(error, (ConnectionError, InterruptedError, BlockingIOError)) or (
            isinstance(error, OSError) and error.errno in {errno.ENETDOWN, errno.ENETUNREACH, errno.EHOSTUNREACH}):
        return 'publication_transport_unavailable', True
    return 'publication_failed', False


def _index_budget_seconds(chunk_count):
    """Budget for projection, Milvus writes and strong reads in batches of 100."""
    batches = (chunk_count + 99) // 100
    return min(900, max(120, 2 * batches))


def auto_publish(task_id):
    from .publication_progress import PublicationProgress

    # The worker's soft limit is 60s before the hard limit. Leave another
    # minute for the SQL membership switch or a durable failure receipt.
    started = time.monotonic()
    cutoff = started + PUBLICATION_TIME_LIMIT - 120
    artifact = ParseArtifact.objects.select_related('task').filter(task_id=task_id).first()
    if artifact is None:
        return None
    record_publication(artifact, artifact.task)
    event = claim_publication(task_id)
    if event is None:
        return None
    progress = PublicationProgress(event)
    try:
        actor = administrator_actor()
        task, artifact = _admit(event, actor)
        index_seconds = _index_budget_seconds(0)
        chunk_ids = ()
        if not _published(task, artifact):
            progress.update('embedding', 'running')
            chunk_ids = list(ContentChunk.objects.filter(parse_artifact=artifact).values_list('pk', flat=True))
            index_seconds = _index_budget_seconds(len(chunk_ids))
            warm_chunks(chunk_ids, deadline=cutoff - index_seconds,
                        window_committed=lambda completed, total: progress.update(
                            'embedding', 'running', completed_units=completed, total_units=total))
        # Event lock plus final publication guard fence stale workers at the commit boundary.
        with transaction.atomic():
            if _owned(event.pk, event.claim_token, lock=True) is None:
                raise PublicationBlocked('publication_claim_changed')
            task, artifact = _admit(event, actor)
            if _published(task, artifact):
                version = task.version
            else:
                if artifact.quality_status == ParseArtifact.QualityStatus.REVIEW:
                    review_parse_artifact(actor, task_id, approved=True, notes=AUTO_NOTES)
                now = time.monotonic()
                if now >= cutoff:
                    raise TimeoutError('publication_timeout')
                version = publish_parsed_version(actor, task_id,
                    index_deadline=min(cutoff, now + index_seconds),
                    publication_guard=lambda: _admit(event, actor, verify_bytes=False),
                    index_progress=progress.update)
            if not finish_publication(event.pk, event.claim_token, index_nodes=progress.finish()):
                raise PublicationBlocked('publication_claim_changed')
            from documents.upload_progress import QA_READY_MAX_ROWS
            if len(chunk_ids) > QA_READY_MAX_ROWS:
                from .tasks import schedule_progress_check
                transaction.on_commit(lambda: schedule_progress_check(event.pk), robust=True)
        return version
    except Exception as error:
        code, retryable = _publication_failure(error)
        finish_publication(event.pk, event.claim_token, code=code, retryable=retryable,
                           index_nodes=progress.finish(code))
        fault = (Fault.DATABASE if isinstance(error, DatabaseError) else
                 Fault.INDEX if code.startswith(('milvus_', 'embedding_')) else Fault.PUBLISH)
        report_failure(fault, error, batch=task_id, elapsed=time.monotonic() - started, logger=logger)
        return None


def after_parse(artifact_id, task_id):
    if workspace_workflows_enabled():
        artifact = ParseArtifact.objects.select_related('task').filter(pk=artifact_id, task_id=task_id).first()
        if artifact is not None and record_publication(artifact, artifact.task) is not None:
            notify_publication(task_id)
    else:
        from retrieval.tasks import warm_embeddings
        warm_embeddings.delay(artifact_id)
