"""Bounded owner-only projection of the original persisted upload pipeline."""
from contextlib import contextmanager
from hashlib import sha256
from time import monotonic

from django.conf import settings
from django.core.cache import cache, caches
from django.db import DatabaseError, connection, transaction
from django.db.models import Count, Exists, OuterRef, Q, Subquery
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET
from redis.exceptions import RedisError

from ingestion.models import ContentChunk, ParseTask
from ingestion.publication_progress import pending_index_nodes, project_index_nodes
from knowledge_bases.workspace_administration import workspace_workflows_enabled
from knowledge_bases.services import Conflict
from retrieval.embedding_pipeline import EmbeddingPipelineError, checked_vector, validate_generation_configuration
from retrieval.models import IndexedChunk, IndexGeneration
from .model_dependencies import require_upload_models
from .models import DocumentEvent, DocumentVersion, UploadClassification, UploadSession
from .workspace import reuse_qa_query, visible_file_versions
from .workspace_directory import _admit, _read_boundary


_SAFE_ERRORS = {'model_changed', 'quota_unavailable', 'quota_exceeded', 'upload_expired',
    'malware_scanner_unavailable', 'source_fingerprint_mismatch', 'security_not_cleared',
    'source_actor_not_authorized', 'parser_service_not_authorized', 'parse_timeout',
    'embedding_rebuild_required', 'worker_unavailable', 'parser_timeout',
    'pdf_encrypted', 'pdf_invalid', 'pdf_risk_inspection_incomplete', 'pdf_invalid_page_frame',
    'pdf_page_limit', 'pdf_pixel_limit', 'mineru_geometry_unsupported', 'mineru_preflight_failed',
    'mineru_page_coverage_incomplete', 'mineru_part_manifest_invalid', 'mineru_part_submission_unknown',
    'mineru_page_limit', 'mineru_parse_failed', 'mineru_submission_unknown', 'mineru_local_preflight_failed',
    'mineru_local_unavailable', 'mineru_local_auth_failed', 'mineru_local_submit_unknown',
    'mineru_local_task_lost', 'mineru_transport_mismatch', 'mineru_not_configured',
    'mineru_timeout', 'malware_detected', 'publication_timeout', 'publication_not_permitted',
    'publication_source_invalid', 'publication_retry_exhausted'}


def _qa_ready(actor, version, deadline, *, progress=None, allow_scan=True):
    if version.status != 'searchable':
        return False, 'not_authorized_or_published'
    try:
        with _readiness_query_budget(deadline):
            return _check_qa_ready(actor, version, deadline, progress=progress, allow_scan=allow_scan)
    except _ReadinessBudgetSpent:
        return False, 'readiness_deferred'


def _check_qa_ready(actor, version, deadline, *, progress, allow_scan):
    if not visible_file_versions(actor, purpose='qa').filter(pk=version.pk).exists():
        return False, 'not_authorized_or_published'
    chunk_ids = list(ContentChunk.objects.filter(version=version, is_current=True)
                     .order_by('pk').values_list('pk', flat=True))
    if not chunk_ids:
        return False, 'index_pending'
    # A generation may cover only part of the library during a model
    # transition. The unique (generation, chunk) key makes this count exact.
    coverage = (IndexedChunk.objects.filter(generation_id=OuterRef('pk'), chunk__version_id=version.pk,
                                             chunk__is_current=True)
                .values('generation_id').annotate(total=Count('pk')).values('total'))
    generations = (IndexGeneration.objects.filter(
        knowledge_base_id=version.document.knowledge_base_id, status='active',
        build_finished_at__isnull=False, published_at__isnull=False)
        .alias(version_chunk_count=Subquery(coverage))
        .filter(version_chunk_count=len(chunk_ids)).order_by('-generation', '-pk'))
    stale_binding = False
    pending_progress = None
    for generation in generations:
        if not generation.embedding_configuration:
            continue
        try:
            validate_generation_configuration(generation)
        except (EmbeddingPipelineError, ValueError, TypeError):
            stale_binding = True
            continue
        generation_progress = {}
        verified = _index_verified(version, generation, chunk_ids, deadline, owner_id=actor.pk,
                                   progress=generation_progress if progress is not None else None,
                                   allow_scan=allow_scan)
        if verified is True:
            return True, ''
        if verified is None and pending_progress is None:
            pending_progress = generation_progress
    if pending_progress is not None:
        if progress is not None:
            progress.update(pending_progress)
        return False, 'index_verifying'
    return False, 'embedding_rebuild_required' if stale_binding else 'index_pending'


# A verified index for one version/generation/chunk set does not change, so the verdict is
# reused; otherwise the page's shared time budget runs out and a ready file looks "changed".
QA_READY_CACHE_SECONDS = 60
QA_READY_CHECKPOINT_SECONDS = 600
QA_READY_BATCH_SIZE = 64
QA_READY_MAX_ROWS = 2000
QA_READY_SCAN_SLOTS = 4
_redis_retry_after = 0.0


def warm_upload_progress(event_id):
    """Run one bounded uploader verification slice. True asks the queue for another turn."""
    from identity.models import ManagedLocalIdentity

    if type(event_id) is not int or not 0 < event_id < 2**63:
        return False
    deadline = monotonic() + 2
    try:
        with _readiness_query_budget(deadline):
            event = (DocumentEvent.objects.filter(pk=event_id, event_type='automatic_publication',
                     status='completed', completed_at__isnull=False, version__status='searchable',
                     version__source_upload__status='finished', version__source_upload__error_code='')
                .select_related('version__source_upload__user', 'version__document__knowledge_base').first())
            if event is None or not isinstance(event.payload, dict):
                return False
            version = event.version
            session = version.source_upload
            actor = session.user
            if (session.completed_version_id != version.pk or session.sha256 != version.sha256
                    or not workspace_workflows_enabled()):
                return False
            # Match the current task, not just any historical publication of this version.
            task = (ParseTask.objects.filter(version_id=version.pk).order_by('-generation', '-pk')
                .values('pk', 'generation', 'status', 'source_actor_id', 'source_identity_revision',
                        'parseartifact__pk', 'parseartifact__source_sha256').first())
            if (not task or task['status'] not in {'review', 'done'} or task['source_actor_id'] != actor.pk
                    or not task['parseartifact__pk'] or task['parseartifact__source_sha256'] != version.sha256
                    or event.payload.get('source_sha256') != version.sha256
                    or any(type(event.payload.get(key)) is not int or event.payload[key] != task[field]
                           for key, field in (('task_id', 'pk'), ('generation', 'generation'),
                                              ('artifact_id', 'parseartifact__pk')))):
                return False
            current = ContentChunk.objects.filter(version_id=version.pk, is_current=True)
            if (not current[QA_READY_MAX_ROWS:].exists()
                    or current.exclude(parse_artifact_id=task['parseartifact__pk']).exists()):
                return False
            actor._identity_revision = task['source_identity_revision']
            actor._mfa_revision = ManagedLocalIdentity.objects.filter(
                user_id=actor.pk).values_list('revision', flat=True).first()
            _admit(actor)
            require_upload_models(session)
    except _ReadinessBudgetSpent:
        return True
    except (PermissionError, Conflict):
        return False
    # Share only the page's owner/generation/chunk-bound technical proof. Its
    # current permission and model checks still execute even on a cache hit.
    ready, reason = _qa_ready(actor, version, deadline)
    return not ready and reason in {'index_verifying', 'readiness_deferred'}


def _progress_cache_call(method, key, *args):
    global _redis_retry_after
    if _redis_retry_after:
        if monotonic() < _redis_retry_after:
            return getattr(cache, method)(key, *args)
        _redis_retry_after = 0.0
    try:
        return getattr(caches['task_status'], method)(key, *args)
    except (RedisError, OSError):
        # Keep bounded verification moving during Redis outages; never cache access decisions.
        _redis_retry_after = monotonic() + 3
        return getattr(cache, method)(key, *args)


def _readiness_key(version, generation, chunk_ids, owner_id):
    digest = sha256(','.join(map(str, chunk_ids)).encode()).hexdigest()
    return (f'mra:qa-ready:v2:{owner_id}:{version.pk}:{generation.pk}:'
            f'{generation.published_at.isoformat()}:{generation.embedding_version}:'
            f'{generation.embedding_dimension}:{digest}')


def _index_verified(version, generation, chunk_ids, deadline, *, owner_id=0, progress=None, allow_scan=True):
    key = _readiness_key(version, generation, chunk_ids, owner_id)
    if _progress_cache_call('get', key) is True:
        return True
    if not allow_scan:
        return None
    verified = _vectors_valid(version, generation, chunk_ids, deadline,
                              checkpoint_key=key + ':cursor-v2', progress=progress)
    if verified is not True:
        return verified
    _progress_cache_call('set', key, True, QA_READY_CACHE_SECONDS)
    return True


class _ReadinessBudgetSpent(Exception):
    pass


@contextmanager
def _readiness_query_budget(deadline):
    if monotonic() >= deadline:
        raise _ReadinessBudgetSpent
    if connection.vendor != 'postgresql':
        yield
        return

    def bounded_query(execute, sql, params, many, context):
        if sql.startswith(('SAVEPOINT ', 'RELEASE SAVEPOINT ', 'ROLLBACK TO SAVEPOINT ')):
            return execute(sql, params, many, context)
        remaining = int((deadline - monotonic()) * 1000)
        if remaining <= 0:
            raise _ReadinessBudgetSpent
        execute("SELECT set_config('statement_timeout', %s, true)", [str(remaining)], False, context)
        try:
            return execute(sql, params, many, context)
        except DatabaseError as error:
            cause = error.__cause__
            if getattr(cause, 'sqlstate', getattr(cause, 'pgcode', None)) == '57014':
                raise _ReadinessBudgetSpent from error
            raise

    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT current_setting('statement_timeout')")
            previous_timeout = cursor.fetchone()[0]
        with connection.execute_wrapper(bounded_query):
            yield
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('statement_timeout', %s, true)", [previous_timeout])


def _verification_batch(version, generation, chunk_ids, deadline):
    from retrieval.services import _source_parent_rows, source_version_prefetch

    if monotonic() >= deadline:
        raise _ReadinessBudgetSpent
    # Keep a timed-out SELECT local to this batch so earlier verified offsets
    # can still be reused on the next poll.
    with transaction.atomic():
        entries = list(IndexedChunk.objects.filter(
            generation=generation, chunk_id__in=chunk_ids, chunk__version_id=version.pk, chunk__is_current=True)
            .select_related('chunk').defer('search_text', 'context_text', 'context_source_ids', 'metadata')
            .prefetch_related(source_version_prefetch('chunk__version')).order_by('chunk_id')[:len(chunk_ids)])
        return entries, _source_parent_rows([entry.chunk for entry in entries])


def _vectors_valid(version, generation, chunk_ids, deadline, *, checkpoint_key=None, progress=None):
    from retrieval.services import _source_fingerprint

    checkpoint_key = checkpoint_key or _readiness_key(version, generation, chunk_ids, 0) + ':cursor-v2'
    total = len(chunk_ids)
    checkpoint = _progress_cache_call('get', checkpoint_key)
    offset = checkpoint if type(checkpoint) is int and 0 <= checkpoint < total else 0
    if progress is not None:
        progress.update(total=total, verified=offset)
    stop = min(total, offset + QA_READY_MAX_ROWS)
    try:
        while offset < stop:
            batch_ids = chunk_ids[offset:min(stop, offset + QA_READY_BATCH_SIZE)]
            entries, parents = _verification_batch(version, generation, batch_ids, deadline)
            if [entry.chunk_id for entry in entries] != batch_ids:
                raise ValueError('Index coverage changed')
            for entry in entries:
                if monotonic() >= deadline:
                    raise _ReadinessBudgetSpent
                if (not isinstance(entry.context_metadata, dict)
                        or entry.context_metadata.get('source_fingerprint') != _source_fingerprint(
                            entry.chunk, parent_rows=parents)):
                    raise ValueError('Index source changed')
                checked_vector(entry.embedding, generation.embedding_dimension)
                offset += 1
                if progress is not None:
                    progress['verified'] = offset
    except _ReadinessBudgetSpent:
        pass
    except (ValueError, TypeError, KeyError):
        _progress_cache_call('delete', checkpoint_key)
        return False
    if offset < total:
        if offset != checkpoint:
            _progress_cache_call('set', checkpoint_key, offset, QA_READY_CHECKPOINT_SECONDS)
        return None
    _progress_cache_call('delete', checkpoint_key)
    return True


def _with_progress_activity(query):
    latest = ParseTask.objects.filter(version_id=OuterRef('completed_version_id')).order_by('-generation', '-pk')
    publishing = DocumentEvent.objects.filter(version_id=OuterRef('completed_version_id'),
        event_type='automatic_publication').filter(
            Q(status__in=['pending', 'processing']) | Q(status='failed', locked_until__isnull=False))
    return query.alias(progress_task_status=Subquery(latest.values('status')[:1]),
        progress_sandbox_status=Subquery(latest.values('sandbox_status')[:1]),
        progress_publication_active=Exists(publishing))


_ACTIVE_PROGRESS = (Q(status__in=['uploading', 'received'])
    | Q(progress_task_status__in=['queued', 'processing'])
    | Q(progress_sandbox_status='running') | Q(progress_publication_active=True)
    | Q(status='finished', progress_task_status__isnull=True))


@transaction.atomic
def hide_upload_progress(user_id, session_ids):
    """Hide one exact owner's inactive display rows without changing processing/custody."""
    if (type(user_id) is not int or user_id <= 0 or not isinstance(session_ids, (list, tuple))
            or not 1 <= len(session_ids) <= 50 or any(type(pk) is not int or not 0 < pk < 2**63 for pk in session_ids)
            or len(set(session_ids)) != len(session_ids)):
        raise ValueError('Expected one owner and one to fifty distinct upload IDs')
    snapshots = list(UploadSession.objects.filter(pk__in=session_ids).values('pk', 'completed_version_id'))
    version_ids = sorted({row['completed_version_id'] for row in snapshots if row['completed_version_id']})
    # Normal retry/publication locks the version before changing its task state.
    list(DocumentVersion.objects.select_for_update().filter(pk__in=version_ids).order_by('pk'))
    query = UploadSession.objects.filter(pk__in=session_ids)
    rows = list(query.select_for_update().order_by('pk'))
    if len(rows) != len(session_ids) or any(row.user_id != user_id for row in rows):
        raise PermissionError('Upload history unavailable')
    versions_before_lock = {row['pk']: row['completed_version_id'] for row in snapshots}
    if any(row.completed_version_id != versions_before_lock[row.pk] for row in rows):
        raise Conflict('Upload processing changed during history cleanup')
    if (_with_progress_activity(query).filter(_ACTIVE_PROGRESS).exists()
            or any(row.status not in {'finished', 'cancelled', 'rejected'} for row in rows)):
        raise Conflict('Active upload history cannot be hidden')
    count = query.filter(progress_hidden_at__isnull=True).update(progress_hidden_at=timezone.now())
    return {'user_id': user_id, 'session_ids': sorted(session_ids), 'hidden_count': count}


def _parse_progress(session, task):
    """Stage completion, never elapsed-time estimation or provider guesses."""
    job = getattr(task, 'reused_mineru_job', None) or getattr(task, 'mineru_job', None)
    raster = getattr(task, 'parser', '') == 'docx'
    if (job is None or job.source_sha256 != session.completed_version.sha256
            or job.config_digest != task.config_digest or not isinstance(job.parts, list)
            or not 1 <= len(job.parts) <= (20 if raster else 5) or type(job.reserved_pages) is not int
            or not 1 <= job.reserved_pages <= (2000 if raster else 1000)):
        return 30
    page, completed = 1, 0
    for number, part in enumerate(job.parts, 1):
        if (not isinstance(part, dict) or type(part.get('number')) is not int or part['number'] != number
                or type(part.get('page_start')) is not int or part['page_start'] != page
                or type(part.get('page_count')) is not int or not 1 <= part['page_count'] <= 600):
            return 30
        page += part['page_count']
        if part.get('state') == 'done' and part.get('batch_id'):
            completed += part['page_count']
    if page != job.reserved_pages + 1:
        return 30
    # All official parts can be done while local mapping/chunking is still
    # running. The durable complete parse task is the separate 70% boundary.
    return 30 + 35 * completed // job.reserved_pages


def _projection(actor, session, task, chunks, deadline, *, allow_scan=True):
    received = min(session.received_size, session.total_size)
    row = {'id': session.pk, 'upload_id': str(session.upload_id), 'name': session.name,
        'revision': session.routing_revision, 'status': session.status,
        'routing_status': session.routing_status, 'version_id': session.completed_version_id,
        'version_generation': task.generation if task else None,
        'received_bytes': received, 'total_bytes': session.total_size,
        'received_percent': received * 100 // session.total_size if session.total_size else 0,
        'progress_percent': received * 30 // session.total_size if session.total_size else 0,
        'stage': 'received', 'terminal': False, 'qa_ready': False, 'processing_complete': False, 'reason_code': '',
        'retry_action': 'none', 'chunk_count': chunks, 'failed_pages': [],
        'updated_at': session.updated_at.isoformat(), 'index_attempt': None, 'nodes': pending_index_nodes()}
    artifact = getattr(task, 'parseartifact', None) if task else None
    record = artifact.processing_record if artifact and isinstance(artifact.processing_record, dict) else {}
    incomplete = record.get('incomplete_pages', [])
    verification = {}
    publication = None
    page_count = record.get('page_count')
    if (isinstance(incomplete, list) and len(incomplete) <= 1000
            and type(page_count) is int and 0 < page_count <= 1000
            and all(type(page) is int and 0 < page <= page_count for page in incomplete)):
        row['failed_pages'] = sorted(set(incomplete))
    try:
        require_upload_models(session)
    except Conflict:
        row.update(stage='model_changed', terminal=True, reason_code='model_changed', retry_action='reupload')
        return row
    if session.status == 'cancelled':
        row.update(stage='cancelled', terminal=True, retry_action='reupload')
    elif session.status == 'rejected' or session.error_code:
        row.update(stage='failed', terminal=True,
            reason_code=session.error_code if session.error_code in _SAFE_ERRORS else 'upload_failed', retry_action='reupload')
    elif session.status == 'uploading':
        row.update(stage='receiving')
    elif (session.routing_status == 'needs_admin_review' and session.status == 'received'
          and getattr(session, 'assignment_pending', False)):
        row.update(stage='classifying')
    elif session.routing_status in {'needs_admin_review', 'failed'}:
        row.update(stage='awaiting_administrator', terminal=True, retry_action='contact_administrator')
    elif session.completed_version_id is None:
        row.update(stage='classifying' if session.routing_status == 'classifying' else 'received')
    elif task is None and getattr(session, 'delivery_exhausted', False):
        row.update(stage='failed', terminal=True, reason_code='worker_unavailable',
                   retry_action='contact_administrator')
    elif task is None:
        row.update(stage='awaiting_dispatch')
    elif task.status in {'failed', 'cancelled'}:
        row.update(stage='cancelled' if task.status == 'cancelled' else 'failed', terminal=True,
            reason_code=task.error_code if task.error_code in _SAFE_ERRORS else 'processing_failed',
            retry_action='contact_administrator')
    elif task.status in {'queued', 'processing'}:
        row.update(stage='queued' if task.status == 'queued' else 'parsing')
    elif incomplete and task.status in {'review', 'done'}:
        row.update(stage='failed', terminal=True, reason_code='mineru_page_coverage_incomplete',
            retry_action='contact_administrator')
    elif task.status in {'review', 'done'} and workspace_workflows_enabled():
        ready, reason = _qa_ready(actor, session.completed_version, deadline, progress=verification,
                                  allow_scan=allow_scan)
        event = DocumentEvent.objects.filter(event_type='automatic_publication',
            version_id=session.completed_version_id, payload__task_id=task.pk).first()
        payload = getattr(event, 'payload', None)
        if (artifact is not None and isinstance(payload, dict) and event.version_id == session.completed_version_id
                and payload.get('task_id') == task.pk
                and payload.get('artifact_id') == artifact.pk and payload.get('generation') == task.generation
                and payload.get('source_sha256') == artifact.source_sha256 == session.completed_version.sha256):
            publication = event
        if ready:
            row.update(stage='qa_ready', terminal=True, qa_ready=True)
        elif reason == 'readiness_deferred':
            row.update(stage='indexing', reason_code='index_verifying')
        elif reason == 'index_verifying':
            row.update(stage='indexing', reason_code=reason)
            # The publication transaction already finished the upload. A lost
            # disposable vector-check cache must not restart that lifecycle.
            # _qa_ready still checked current ACL, model, active generation and
            # complete chunk coverage; actual failures never take this branch.
            row['processing_complete'] = bool(
                publication is not None and publication.status == 'completed' and publication.completed_at is not None)
        elif event is not None and event.status == 'processing':
            row.update(stage='indexing')
        elif event is not None and (event.status == 'pending'
                or event.status == 'failed' and event.locked_until is not None):
            row.update(stage='index_pending', reason_code='publication_retry_pending'
                if event.status == 'failed' else 'publication_pending')
        else:
            row.update(stage='index_pending', terminal=True, reason_code=(
                event.last_error if event is not None and event.status == 'failed' and event.last_error in _SAFE_ERRORS
                else 'publication_failed' if event is not None and event.status == 'failed' else reason),
                retry_action='contact_administrator')
    elif task.status == 'review':
        row.update(stage='awaiting_review', terminal=True, retry_action='contact_administrator')
    elif task.status == 'done':
        ready, reason = _qa_ready(actor, session.completed_version, deadline, progress=verification,
                                  allow_scan=allow_scan)
        if ready:
            row.update(stage='qa_ready', terminal=True, qa_ready=True)
        else:
            building = IndexGeneration.objects.filter(
                knowledge_base_id=session.completed_version.document.knowledge_base_id, status='building').exists()
            verifying = reason in {'index_verifying', 'readiness_deferred'}
            row.update(stage='indexing' if building or verifying else 'index_pending', terminal=not (building or verifying),
                       reason_code='index_verifying' if verifying else reason,
                       retry_action='contact_administrator' if not (building or verifying) else 'none')
    if (publication is not None and (reason == 'readiness_deferred' or reason == 'not_authorized_or_published'
            and (publication.status == 'completed' or session.completed_version.status == 'searchable'))):
        publication = None
    row['index_attempt'] = publication.attempts if publication is not None else None
    row['nodes'] = project_index_nodes(publication, qa_ready=row['qa_ready'],
        verification=verification if row['reason_code'] == 'index_verifying' else None)
    if row['qa_ready']:
        row['processing_complete'] = True
        row['progress_percent'] = 100
    elif session.status == 'finished' and task is not None:
        row['progress_percent'] = (70 if task.status in {'review', 'done'} and not incomplete
                                   else _parse_progress(session, task))
        total, verified = verification.get('total'), verification.get('verified')
        if (row['stage'] == 'indexing' and type(total) is int and total > 0
                and type(verified) is int and 0 <= verified <= total):
            row['progress_percent'] = 70 + min(29, 29 * verified // total)
    return row


def _scan_order(eligible, owner_id, before):
    if len(eligible) <= QA_READY_SCAN_SLOTS:
        return eligible
    key = f'mra:upload-progress-scan-turn:{owner_id}:{before or "first"}'
    offset = _progress_cache_call('get', key)
    offset = offset % len(eligible) if type(offset) is int else 0
    _progress_cache_call('set', key, (offset + QA_READY_SCAN_SLOTS) % len(eligible),
                         QA_READY_CHECKPOINT_SECONDS)
    return eligible[offset:] + eligible[:offset]


@never_cache
@_read_boundary
@require_GET
def upload_progress(request):
    _admit(request.user)
    if (request.body or set(request.GET) - {'before', 'limit'}
            or any(len(request.GET.getlist(key)) != 1 for key in request.GET)):
        raise ValueError('Invalid upload progress request')
    limit_raw, before_raw = request.GET.get('limit', '50'), request.GET.get('before')
    if (not limit_raw.isascii() or not limit_raw.isdecimal() or not 1 <= int(limit_raw) <= 50
            or before_raw is not None and (not before_raw.isascii() or not before_raw.isdecimal()
                or not 1 <= int(before_raw) < 2**63)):
        raise ValueError('Invalid upload progress pagination')
    limit = int(limit_raw)
    query = _with_progress_activity(UploadSession.objects.filter(user_id=request.user.pk)).filter(
        Q(progress_hidden_at__isnull=True) | _ACTIVE_PROGRESS)
    if before_raw is not None:
        query = query.filter(pk__lt=int(before_raw))
    query = query.annotate(
        assignment_pending=Exists(UploadClassification.objects.filter(
            upload_session_id=OuterRef('pk'), next_attempt_at__isnull=False, last_error='routing_uncalibrated',
            result__outcome='candidate', result__reason_code='single_candidate')),
        delivery_exhausted=Exists(DocumentEvent.objects.filter(
            version_id=OuterRef('completed_version_id'), event_type='document.version.received',
            status='failed', attempts__gte=settings.MCP_RAG_MAX_OUTBOX_ATTEMPTS)))
    sessions = list(query.select_related('completed_version__document__knowledge_base').order_by('-pk')[:limit + 1])
    page = sessions[:limit]
    version_ids = [session.completed_version_id for session in page if session.completed_version_id]
    tasks = {}
    for task in ParseTask.objects.filter(version_id__in=version_ids).select_related(
            'parseartifact', 'mineru_job', 'reused_mineru_job').order_by('version_id', '-generation', '-pk'):
        tasks.setdefault(task.version_id, task)
    counts = dict(ContentChunk.objects.filter(version_id__in=version_ids, is_current=True)
        .values('version_id').annotate(total=Count('pk')).values_list('version_id', 'total'))
    deadline = monotonic() + 2
    scan_deadline = deadline - 0.65
    eligible = [index for index, session in enumerate(page)
        if session.status == 'finished' and session.completed_version_id is not None
        and session.completed_version.status == 'searchable'
        and getattr(tasks.get(session.completed_version_id), 'status', None) in {'done', 'review'}
    ]
    scan_order = _scan_order(eligible, request.user.pk, before_raw)
    scan_rows = set(scan_order[:QA_READY_SCAN_SLOTS])
    order = scan_order + [index for index in range(len(page)) if index not in scan_order]
    remaining = len(scan_rows)
    rows = [None] * len(page)
    with reuse_qa_query(request.user):
        for index in order:
            session = page[index]
            allow_scan = index in scan_rows
            now = monotonic()
            row_deadline = now + (scan_deadline - now) / remaining if allow_scan else scan_deadline
            rows[index] = _projection(request.user, session, tasks.get(session.completed_version_id),
                                      counts.get(session.completed_version_id, 0), row_deadline, allow_scan=allow_scan)
            remaining -= allow_scan

        # Recheck current ACL, model and index binding without restarting any
        # vector scan. Reuse query construction only, not permission results.
        for index in order:
            session, row = page[index], rows[index]
            if row['qa_ready'] or row['processing_complete']:
                if monotonic() < deadline:
                    fresh = UploadSession.objects.select_related('completed_version__document__knowledge_base').filter(
                        pk=session.pk, user_id=request.user.pk).first()
                    same_version = fresh is not None and fresh.completed_version_id == row['version_id']
                    ready, reason = (_qa_ready(request.user, fresh.completed_version, deadline, allow_scan=False)
                                     if same_version else (False, ''))
                else:
                    ready, reason = False, 'readiness_deferred'
                if not ready and (row['qa_ready'] or reason != 'index_verifying'):
                    waiting = reason in {'index_verifying', 'readiness_deferred'}
                    row.update(stage='indexing' if waiting else 'index_pending', qa_ready=False,
                               processing_complete=False, terminal=False, progress_percent=70,
                               reason_code='index_verifying' if waiting else 'readiness_changed',
                               index_attempt=None, nodes=pending_index_nodes())
    _admit(request.user)
    return JsonResponse({'owner_id': request.user.pk, 'results': rows,
        'has_next': len(sessions) > limit, 'next_before': page[-1].pk if len(sessions) > limit else None,
        'index_poll_required': any(row['reason_code'] == 'index_verifying'
            or any(node['status'] == 'running' for node in row['nodes']) for row in rows),
        'poll_required': any(not row['terminal'] and not row['processing_complete'] for row in rows)})
