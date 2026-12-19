"""MinerU egress policy and page reservations; never stores credentials or URLs.

The trusted caller still checks source identity, scan clearance, task cancellation
and generation before every I/O operation. A saved batch may only be polled on
retry: it is not permission to request another upload URL or resend the PDF.
"""
from __future__ import annotations

import re
import uuid
from datetime import timezone as datetime_timezone

from django.conf import settings
from django.db import DatabaseError, transaction
from django.db.models import Q, Sum
from django.utils import timezone

from knowledge_bases.models import KnowledgeBase
from knowledge_bases.services import visible_to
from reviews.models import EgressPolicy
from operations.models import QuotaBucket, QuotaReservation
from operations.quota import (
    QuotaError, QuotaExceeded, _find_buckets, release_quota, reserve_quota, settle_quota,
)

from .mineru_client import MINERU_CLIENT_ERROR_CODES
from .mineru_result import DOCX_MAX_OCR_PAGES, DOCX_MAX_OCR_PARTS
from .models import MineruJob, ParseTask


MINERU_JOB_ERROR_CODES = frozenset({
    'mineru_policy_denied', 'mineru_scope_denied', 'mineru_job_invalid',
    'mineru_job_stale', 'mineru_file_page_limit', 'mineru_daily_page_limit',
    'mineru_page_budget_invalid', 'mineru_reservation_expired',
    'mineru_submission_unknown', 'mineru_batch_conflict', 'mineru_batch_invalid',
    'mineru_batch_required', 'mineru_failed', 'mineru_timeout', 'mineru_cancelled',
    'mineru_api_error', 'mineru_auth_failed', 'mineru_rate_limited',
    'mineru_download_failed', 'mineru_result_invalid', 'mineru_remote_failed',
    'mineru_network_error',
    'mineru_quota_unavailable', 'mineru_quota_exceeded',
    'mineru_part_manifest_invalid', 'mineru_part_submission_unknown', 'mineru_local_preflight_failed',
}) | MINERU_CLIENT_ERROR_CODES

# These codes prove local failure before any SDK parse() call. Network/provider
# failures remain ambiguous even when no batch ID was persisted.
MINERU_UNSUBMITTED_CONFIG_ERRORS = frozenset({'mineru_not_configured', 'mineru_configuration_invalid',
    'mineru_local_preflight_failed', 'mineru_local_unavailable', 'mineru_local_auth_failed'})


def _unsubmitted_config_failure(job):
    return (not job.batch_id and job.status == MineruJob.Status.FAILED
            and job.error_code in MINERU_UNSUBMITTED_CONFIG_ERRORS)


class MineruJobError(ValueError):
    def __init__(self, code):
        self.code = code if isinstance(code, str) and code in MINERU_JOB_ERROR_CODES else 'mineru_failed'
        super().__init__(self.code)


def _utc_day():
    return timezone.now().astimezone(datetime_timezone.utc).date()


def _positive(value):
    return type(value) is int and value > 0


def _require_policy(policy, library):
    allowed_ids = getattr(settings, 'MCP_RAG_MINERU_ALLOWED_KB_IDS', ())
    if (not isinstance(allowed_ids, tuple) or not allowed_ids
            or any(not _positive(value) for value in allowed_ids)
            or library.pk not in allowed_ids):
        raise MineruJobError('mineru_scope_denied')
    if settings.MCP_RAG_DEPLOYMENT_STATE_FILE:
        credential = ('MCP_RAG_MINERU_LOCAL_API_KEY_FILE' if settings.MCP_RAG_MINERU_LOCAL_API_URL
                      else 'MCP_RAG_MINERU_API_KEY_FILE')
        if policy is None or policy.credential_ref != credential:
            raise MineruJobError('mineru_policy_denied')
    if (policy is None or policy.provider != 'mineru' or not policy.enabled
            or policy.approved_by_id is None or policy.approved_at is None
            or not policy.approved_by.is_active or policy.approved_at > timezone.now()
            or not visible_to(policy.approved_by, 'manage_acl').filter(pk=library.pk).exists()
            or not isinstance(policy.allowed_purposes, list)
            or 'pdf_parse' not in policy.allowed_purposes
            or not isinstance(policy.allowed_fields, list)
            or 'pdf_binary' not in policy.allowed_fields
            or policy.max_security_level < library.security_level
            or policy.requires_redaction is not False
            or not policy.retention_policy.strip() or not policy.credential_ref.strip()):
        raise MineruJobError('mineru_policy_denied')


def _require_task(task, attempt):
    config = task.config_snapshot if isinstance(task.config_snapshot, dict) else {}
    pdf_task = (task.parser == 'pdf' and config.get('parser_engine') == 'mineru'
                and config.get('actual_parser') == 'mineru')
    name = task.version.document.name.lower()
    docx_images = (task.parser == 'docx' and config.get('actual_parser') == 'docx'
                   and config.get('parser_engine') in {'routing', 'builtin', 'docx'})
    legacy_doc_images = docx_images and name.endswith('.doc')
    if (not _positive(attempt) or task.attempt != attempt
            or task.status != ParseTask.Status.PROCESSING
            or not (pdf_task or docx_images and name.endswith(('.docx', '.doc')))
            or not isinstance(task.config_digest, str)
            or not isinstance(task.version.sha256, str)
            or not re.fullmatch('[0-9a-f]{64}', task.config_digest)
            or not re.fullmatch('[0-9a-f]{64}', task.version.sha256)):
        raise MineruJobError('mineru_job_stale')
    if legacy_doc_images and not getattr(settings, 'MCP_RAG_MINERU_LOCAL_API_URL', ''):
        raise MineruJobError('mineru_not_configured')
    return legacy_doc_images


def _require_legacy_doc_conversion(task, receipt):
    from .doc_conversion import MAX_DERIVATIVE_BYTES, conversion_configured

    if (not conversion_configured() or not isinstance(receipt, dict)
            or receipt.get('original_format') != 'word97-doc'
            or receipt.get('source_sha256') != task.version.sha256
            or type(receipt.get('source_size')) is not int or receipt['source_size'] != task.version.size
            or receipt.get('derived_format') != 'docx'
            or not isinstance(receipt.get('derived_sha256'), str)
            or not re.fullmatch('[0-9a-f]{64}', receipt['derived_sha256'])
            or type(receipt.get('derived_size')) is not int
            or not 0 < receipt['derived_size'] <= MAX_DERIVATIVE_BYTES
            or receipt.get('converter_image') != settings.MCP_RAG_DOC_CONVERTER_IMAGE
            or receipt.get('network_boundary') != 'container_network_none'
            or receipt.get('locator_basis') != 'converted_docx_structure'):
        raise MineruJobError('mineru_job_stale')


def _require_binding(job, task, policy, library):
    if (job.source_sha256 != task.version.sha256 or job.config_digest != task.config_digest
            or job.policy_id != policy.pk or job.policy_version != policy.policy_version
            or job.knowledge_base_id != library.pk
            or job.knowledge_base_policy_version != library.policy_version
            or job.source_actor_id != (task.source_actor_id or task.version.document.created_by_id)
            or job.source_identity_revision != task.source_identity_revision):
        raise MineruJobError('mineru_job_stale')
    if not job.batch_id:
        if job.reserved_on != _utc_day():
            raise MineruJobError('mineru_reservation_expired')
        if job.status == MineruJob.Status.FAILED and not _unsubmitted_config_failure(job):
            raise MineruJobError('mineru_submission_unknown')


def _ocr_quota_prefix(task):
    """Stable reservation namespace for one parse generation."""
    return f'mineru:task:{task.pk}:generation:{task.generation}'


def _ocr_quota_is_configured():
    """Whether the unified OCR-page ledger is enabled in this database."""
    return QuotaBucket.objects.filter(metric=QuotaBucket.Metric.OCR_PAGES).exists()


def _ocr_quota_keys(library, *, day=None):
    """Resolve the KB page bucket, accepting the project's two scope spellings.

    Date windows are preferred when operators provision them; lifetime remains
    the compatibility/default form used by the other T18 integrations.
    """
    short_key = f'kb:{library.pk}'
    long_key = f'knowledge_base:{library.pk}'
    day = (day or _utc_day()).isoformat()
    rows = QuotaBucket.objects.filter(
        metric=QuotaBucket.Metric.OCR_PAGES,
        enabled=True,
        scope_key__in=(short_key, long_key),
    )
    configured = {(row.scope_key, row.window_key) for row in rows}
    for scope in (short_key, long_key):
        if (scope, day) in configured:
            return [f'{scope}@{day}']
    if (short_key, 'lifetime') in configured:
        return [f'{short_key}@lifetime']
    if (long_key, 'lifetime') in configured:
        return [f'{long_key}@lifetime']
    # Preserve a stable missing-scope key so reserve_quota fails closed.
    return [f'{short_key}@lifetime']


def _ocr_reservation(job, *, lock=False):
    """Select one outstanding reservation without guessing from newest PK."""
    prefix = _ocr_quota_prefix(job.task)
    rows = QuotaReservation.objects.filter(
        Q(idempotency_key=prefix) | Q(idempotency_key__startswith=f'{prefix}:retry:'))
    if lock:
        rows = rows.select_for_update()
    outstanding = list(rows.exclude(state=QuotaReservation.State.RELEASED).order_by('pk')[:2])
    if len(outstanding) > 1:
        raise MineruJobError('mineru_quota_unavailable')
    if outstanding:
        reservation = outstanding[0]
    else:
        key = prefix if job.attempt == job.initial_attempt else f'{prefix}:retry:{job.attempt}'
        reservation = rows.filter(idempotency_key=key).first()
    if reservation is not None:
        _bound_ocr_quota(job, reservation, lock=lock)
    return reservation


def _bound_ocr_quota(job, reservation, *, lock=False, attempt=None):
    """Require saved job ownership and the exact original accounting window."""
    task = job.task
    current_attempt = job.attempt if attempt is None else attempt
    metadata = reservation.metadata
    owner = {
        'task_id': task.pk, 'version_id': task.version_id, 'generation': task.generation,
        'job_data_id': str(job.data_id), 'initial_attempt': job.initial_attempt,
        'reserved_on': job.reserved_on.isoformat(),
    }
    if (not isinstance(metadata, dict)
            or any(type(metadata.get(name)) is not type(value) or metadata.get(name) != value
                   for name, value in owner.items())
            or not all(_positive(value) for value in (
                task.pk, task.version_id, task.generation, job.initial_attempt,
                current_attempt, job.reserved_pages))
            or job.task_id != task.pk
            or job.knowledge_base_id != task.version.document.knowledge_base_id
            or reservation.metric != QuotaBucket.Metric.OCR_PAGES
            or type(reservation.amount) is not int or reservation.amount != job.reserved_pages):
        raise MineruJobError('mineru_quota_unavailable')
    reserved_attempt = metadata.get('attempt')
    prefix = _ocr_quota_prefix(task)
    key = reservation.idempotency_key
    if (not _positive(reserved_attempt)
            or not job.initial_attempt <= reserved_attempt <= current_attempt
            or current_attempt > task.attempt
            or not job.batch_id and reserved_attempt != current_attempt
            or not isinstance(key, str) or len(key) > 200
            or key != (prefix if reserved_attempt == job.initial_attempt
                       else f'{prefix}:retry:{reserved_attempt}')
            or reservation.state not in QuotaReservation.State.values
            or type(reservation.actual_amount) is not int
            or reservation.actual_amount != (
                job.reserved_pages if reservation.state == QuotaReservation.State.SETTLED else 0)):
        raise MineruJobError('mineru_quota_unavailable')
    bucket_ids = reservation.bucket_ids
    scope_keys = metadata.get('scope_keys')
    if (not isinstance(bucket_ids, list) or len(bucket_ids) != 1
            or not _positive(bucket_ids[0])
            or not isinstance(scope_keys, list) or len(scope_keys) != 1
            or not isinstance(scope_keys[0], str) or not 1 <= len(scope_keys[0]) <= 128):
        raise MineruJobError('mineru_quota_unavailable')
    buckets = QuotaBucket.objects
    if lock:
        buckets = buckets.select_for_update()
    bucket = buckets.filter(pk=bucket_ids[0]).first()
    if (bucket is None or not bucket.enabled
            or bucket.scope_kind != QuotaBucket.Scope.KNOWLEDGE_BASE
            or bucket.metric != QuotaBucket.Metric.OCR_PAGES
            or bucket.scope_key not in {
                f'kb:{job.knowledge_base_id}', f'knowledge_base:{job.knowledge_base_id}'}
            or bucket.window_key not in {'lifetime', job.reserved_on.isoformat()}
            or scope_keys[0] != f'{bucket.scope_key}@{bucket.window_key}'):
        raise MineruJobError('mineru_quota_unavailable')
    return reservation


def _ocr_quota_error(error):
    return ('mineru_quota_exceeded'
            if str(error) == 'quota_exceeded' else 'mineru_quota_unavailable')


@transaction.atomic
def _reserve_ocr_quota(job, library, page_count, *, attempt, retry=False):
    """Reserve OCR pages through T18, or explicitly mark local legacy bypass."""
    if not _ocr_quota_is_configured() and settings.LOCAL_MODE:
        return None
    task = job.task
    key = _ocr_quota_prefix(task)
    if retry:
        key = f'{key}:retry:{attempt}'
    elif QuotaReservation.objects.filter(
            Q(idempotency_key=key) | Q(idempotency_key__startswith=f'{key}:retry:')).exists():
        raise QuotaExceeded('quota_unavailable')
    buckets = _find_buckets(
        QuotaBucket.Metric.OCR_PAGES, _ocr_quota_keys(library, day=job.reserved_on))
    if len(buckets) != 1 or buckets[0].scope_kind != QuotaBucket.Scope.KNOWLEDGE_BASE:
        raise QuotaExceeded('quota_unavailable')
    keys = [f'{bucket.scope_key}@{bucket.window_key}' for bucket in buckets]
    reservation = reserve_quota(
        metric=QuotaBucket.Metric.OCR_PAGES,
        amount=page_count,
        bucket_keys=keys,
        idempotency_key=key,
        metadata={
            'scope_keys': keys,
            'task_id': task.pk,
            'version_id': task.version_id,
            'generation': task.generation,
            'attempt': attempt,
            'job_data_id': str(job.data_id),
            'initial_attempt': job.initial_attempt,
            'reserved_on': job.reserved_on.isoformat(),
        },
    )
    if reservation.state != QuotaReservation.State.RESERVED:
        raise QuotaExceeded('quota_unavailable')
    return _bound_ocr_quota(job, reservation, lock=True, attempt=attempt)


def _ensure_ocr_quota(job, task, library, page_count, *, attempt):
    """Bind one page reservation to a job, preserving accepted retries."""
    if not _ocr_quota_is_configured() and settings.LOCAL_MODE:
        return None
    reservation = _ocr_reservation(job, lock=True)
    if reservation is None:
        # Existing jobs may already have reached the provider. Missing history
        # cannot authorize a fresh resource allocation or reconstruct the old reservation.
        raise MineruJobError('mineru_quota_unavailable')
    if job.task_id != task.pk or reservation.amount != page_count:
        raise MineruJobError('mineru_job_stale')
    if reservation.state == QuotaReservation.State.RESERVED:
        if not job.batch_id and attempt != job.attempt:
            raise MineruJobError('mineru_job_stale')
        return reservation
    if reservation.state == QuotaReservation.State.SETTLED:
        if job.status == MineruJob.Status.SUCCEEDED:
            return reservation
        raise MineruJobError('mineru_job_stale')
    # Only an explicit local configuration failure can replace released capacity.
    # Accepted/unknown submissions retain the original allocation on polling retry.
    if not _unsubmitted_config_failure(job):
        raise MineruJobError('mineru_submission_unknown')
    if attempt <= job.attempt:
        raise MineruJobError('mineru_job_stale')
    try:
        return _reserve_ocr_quota(job, library, page_count,
                                  attempt=attempt, retry=True)
    except QuotaError as error:
        raise MineruJobError(_ocr_quota_error(error)) from error


def _require_ocr_quota(job, *, lock=False):
    """Recheck that a live cloud job still owns its page reservation."""
    if not _ocr_quota_is_configured() and settings.LOCAL_MODE:
        return None
    reservation = _ocr_reservation(job, lock=lock)
    expected_state = (QuotaReservation.State.SETTLED
                      if job.status == MineruJob.Status.SUCCEEDED
                      else QuotaReservation.State.RESERVED)
    if (reservation is None or reservation.amount != job.reserved_pages
            or reservation.state != expected_state):
        raise MineruJobError('mineru_quota_unavailable')
    return reservation


def _release_ocr_quota(job):
    if not _ocr_quota_is_configured() and settings.LOCAL_MODE:
        return None
    reservation = _ocr_reservation(job, lock=True)
    if reservation is None or reservation.state == QuotaReservation.State.SETTLED:
        raise MineruJobError('mineru_quota_unavailable')
    if reservation.state == QuotaReservation.State.RELEASED:
        return reservation
    try:
        return release_quota(reservation.idempotency_key)
    except QuotaError as error:
        raise MineruJobError(_ocr_quota_error(error)) from error


def _settle_ocr_quota(job):
    if not _ocr_quota_is_configured() and settings.LOCAL_MODE:
        return None
    reservation = _require_ocr_quota(job, lock=True)
    if reservation.state != QuotaReservation.State.RESERVED:
        return reservation
    try:
        return settle_quota(reservation.idempotency_key,
                            actual_amount=job.reserved_pages)
    except QuotaError as error:
        raise MineruJobError(_ocr_quota_error(error)) from error


def _local_docx_source(task, source_sha256):
    """Called after _require_task and, on resumed jobs, _require_binding."""
    return (bool(getattr(settings, 'MCP_RAG_MINERU_LOCAL_API_URL', ''))
            and task.parser == 'docx' and task.version.document.name.lower().endswith('.docx')
            and source_sha256 == task.version.sha256)


@transaction.atomic
def reserve_job(task_id, attempt, page_count, *, legacy_doc_conversion=None, docx_source_sha256=None):
    """Reserve once under the provider lock; failed/unknown pages stay allocated."""
    maximum = getattr(settings, 'MCP_RAG_MINERU_MAX_FILE_PAGES', 200)
    daily = getattr(settings, 'MCP_RAG_MINERU_DAILY_PAGE_LIMIT', 200)
    if not all(_positive(value) for value in (task_id, attempt, page_count)):
        raise MineruJobError('mineru_job_invalid')
    if not all(_positive(value) for value in (maximum, daily)):
        raise MineruJobError('mineru_page_budget_invalid')
    if page_count > (DOCX_MAX_OCR_PAGES if docx_source_sha256 is not None else maximum):
        raise MineruJobError('mineru_file_page_limit')
    # Match the final artifact transaction's KB -> task -> policy -> job order.
    # The provider lock still covers the global daily aggregate and insertion.
    library_id = ParseTask.objects.filter(pk=task_id).values_list(
        'version__document__knowledge_base_id', flat=True).first()
    library = KnowledgeBase.objects.select_for_update().filter(pk=library_id).first()
    if library is None:
        raise MineruJobError('mineru_job_invalid')
    task = ParseTask.objects.select_for_update(of=('self',)).select_related('version__document').get(pk=task_id)
    if _require_task(task, attempt):
        _require_legacy_doc_conversion(task, legacy_doc_conversion)
    if docx_source_sha256 is not None and not _local_docx_source(task, docx_source_sha256):
        raise MineruJobError('mineru_job_stale')
    # one provider row serializes reservations; split only if measured
    # admission contention warrants a provider/day counter with the same bound.
    policy = EgressPolicy.objects.select_for_update(of=('self',)).select_related('approved_by').filter(
        provider='mineru').first()
    if policy is None:
        raise MineruJobError('mineru_policy_denied')
    _require_policy(policy, library)
    job = MineruJob.objects.select_for_update().filter(task=task).first()
    if job is not None:
        _require_binding(job, task, policy, library)
        if job.reserved_pages != page_count or attempt < job.attempt:
            raise MineruJobError('mineru_job_stale')
        # A new worker cannot safely resubmit when the previous one died before
        # persisting an upstream batch ID. Keep the page reservation for audit.
        if not job.batch_id and attempt != job.attempt and not _unsubmitted_config_failure(job):
            raise MineruJobError('mineru_submission_unknown')
        if _unsubmitted_config_failure(job):
            # Reuse the same data ID. A released unified reservation is
            # replaced with a new attempt key; the historical local ledger
            # retains its allocated page count for compatibility.
            _ensure_ocr_quota(job, task, library, page_count, attempt=attempt)
            job.status = MineruJob.Status.RESERVED
            job.error_code = ''
            job.completed_at = None
            job.attempt = attempt
            job.save(update_fields=['status', 'error_code', 'completed_at', 'attempt', 'updated_at'])
            return job
        _ensure_ocr_quota(job, task, library, page_count, attempt=attempt)
        if attempt != job.attempt:
            job.attempt = attempt
            job.save(update_fields=['attempt', 'updated_at'])
        return job
    reservation_day = _utc_day()
    job = MineruJob(
        task=task, data_id=uuid.uuid4(), policy=policy, policy_version=policy.policy_version,
        knowledge_base=library, knowledge_base_policy_version=library.policy_version,
        source_actor_id=task.source_actor_id or task.version.document.created_by_id,
        source_identity_revision=task.source_identity_revision,
        source_sha256=task.version.sha256, config_digest=task.config_digest,
        initial_attempt=attempt, attempt=attempt, reserved_pages=page_count,
        reserved_on=reservation_day)
    if _ocr_quota_is_configured() or not settings.LOCAL_MODE:
        try:
            _reserve_ocr_quota(job, library, page_count, attempt=attempt)
        except QuotaError as error:
            raise MineruJobError(_ocr_quota_error(error)) from error
    else:
        spent = MineruJob.objects.filter(reserved_on=reservation_day).aggregate(
            total=Sum('reserved_pages'))['total'] or 0
        if spent + page_count > daily:
            raise MineruJobError('mineru_daily_page_limit')
    job.save(force_insert=True)
    return job


def _require_job(job, *, lock=False):
    task = job.task
    library = task.version.document.knowledge_base
    _require_task(task, job.attempt)
    _require_policy(job.policy, library)
    _require_binding(job, task, job.policy, library)
    _require_ocr_quota(job, lock=lock)
    if not job.batch_id and job.status == MineruJob.Status.FAILED:
        # A recoverable local failure still needs an explicit reservation
        # transition before it can authorize any network work.
        raise MineruJobError('mineru_submission_unknown')


def _require_expected_attempt(job, expected_attempt):
    if expected_attempt is not None and (
            not _positive(expected_attempt) or job.attempt != expected_attempt
            or not ParseTask.objects.filter(pk=job.task_id, attempt=expected_attempt).exists()):
        raise MineruJobError('mineru_job_stale')


def job_allowed(job_id):
    """Recheck live egress scope; the caller also checks the source/worker gate."""
    if not _positive(job_id):
        return False
    try:
        job = MineruJob.objects.select_related(
            'task__version__document__knowledge_base', 'policy__approved_by').filter(pk=job_id).first()
        if job is None:
            return False
        _require_job(job)
        return True
    except (MineruJobError, DatabaseError, TypeError, ValueError):
        return False


def result_replay_job(task_id, attempt, page_count, *, legacy_doc_conversion=None):
    """Authorize read-only polling of an earlier completed, source-bound job."""
    task = ParseTask.objects.select_related('version__document__knowledge_base').get(pk=task_id)
    if task.reused_mineru_job_id is None:
        return None
    if _require_task(task, attempt):
        _require_legacy_doc_conversion(task, legacy_doc_conversion)
    job = MineruJob.objects.select_related('task__version__document__knowledge_base',
                                         'policy__approved_by').get(pk=task.reused_mineru_job_id)
    library = task.version.document.knowledge_base
    _require_policy(job.policy, library)
    if (job.status != MineruJob.Status.SUCCEEDED or not job.batch_id
            or job.task.version_id != task.version_id or job.task.generation >= task.generation
            or job.reserved_pages != page_count or job.source_sha256 != task.version.sha256
            or job.config_digest != task.config_digest
            or job.source_actor_id != task.source_actor_id
            or job.source_identity_revision != task.source_identity_revision
            or job.policy_version != job.policy.policy_version
            or job.knowledge_base_id != library.pk
            or job.knowledge_base_policy_version != library.policy_version
            or job.parts and any(part.get('state') != 'done' or not part.get('batch_id') for part in job.parts)):
        raise MineruJobError('mineru_job_stale')
    _require_ocr_quota(job)
    return job


@transaction.atomic
def configure_parts(job_id, parts, *, expected_attempt):
    """Freeze derived input identities before any part can be submitted."""
    job = MineruJob.objects.select_for_update(of=('self',)).select_related(
        'task__version__document__knowledge_base', 'policy__approved_by').get(pk=job_id)
    _require_expected_attempt(job, expected_attempt)
    _require_job(job, lock=True)
    maximum_parts = DOCX_MAX_OCR_PARTS if _local_docx_source(job.task, job.source_sha256) else 5
    if not isinstance(parts, list) or not 1 <= len(parts) <= maximum_parts:
        raise MineruJobError('mineru_part_manifest_invalid')
    page = 1
    for number, part in enumerate(parts, 1):
        if (not isinstance(part, dict) or set(part) != {'number', 'page_start', 'page_count', 'sha256', 'size'}
                or type(part['number']) is not int or part['number'] != number
                or type(part['page_start']) is not int or part['page_start'] != page
                or type(part['page_count']) is not int or not 1 <= part['page_count'] <= 600
                or not isinstance(part['sha256'], str) or not re.fullmatch('[0-9a-f]{64}', part['sha256'])
                or type(part['size']) is not int or not 0 < part['size'] <= 200_000_000):
            raise MineruJobError('mineru_part_manifest_invalid')
        page += part['page_count']
    if page != job.reserved_pages + 1:
        raise MineruJobError('mineru_part_manifest_invalid')
    if job.parts:
        saved = [{key: row.get(key) for key in part} for row, part in zip(job.parts, parts)]
        if len(job.parts) != len(parts) or saved != parts:
            raise MineruJobError('mineru_part_manifest_invalid')
    else:
        if any(part['page_count'] > 200 for part in parts):
            raise MineruJobError('mineru_part_manifest_invalid')
        if job.batch_id:
            raise MineruJobError('mineru_part_manifest_invalid')
        job.parts = [{**part, 'state': 'ready', 'batch_id': '', 'attempt': expected_attempt}
                     for part in parts]
        job.save(update_fields=['parts', 'updated_at'])
    return job


@transaction.atomic
def claim_part(job_id, number, *, expected_attempt):
    """An unknown submit is never retried; known batches can always be polled."""
    job = MineruJob.objects.select_for_update(of=('self',)).select_related(
        'task__version__document__knowledge_base', 'policy__approved_by').get(pk=job_id)
    _require_expected_attempt(job, expected_attempt)
    _require_job(job, lock=True)
    if type(number) is not int or not 1 <= number <= len(job.parts):
        raise MineruJobError('mineru_part_manifest_invalid')
    part = dict(job.parts[number - 1])
    if part.get('batch_id'):
        return part
    if type(part.get('page_count')) is not int or not 1 <= part['page_count'] <= 200:
        raise MineruJobError('mineru_file_page_limit')
    if part.get('state') != 'ready':
        raise MineruJobError('mineru_part_submission_unknown')
    part.update(state='submitting', attempt=expected_attempt)
    job.parts[number - 1] = part
    job.save(update_fields=['parts', 'updated_at'])
    return part


@transaction.atomic
def record_part_batch(job_id, number, batch_id, *, expected_attempt):
    if not isinstance(batch_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,200}', batch_id):
        raise MineruJobError('mineru_batch_invalid')
    job = MineruJob.objects.select_for_update(of=('self',)).select_related(
        'task__version__document__knowledge_base', 'policy__approved_by').get(pk=job_id)
    _require_expected_attempt(job, expected_attempt)
    _require_job(job, lock=True)
    if type(number) is not int or not 1 <= number <= len(job.parts):
        raise MineruJobError('mineru_part_manifest_invalid')
    part = dict(job.parts[number - 1])
    if part.get('batch_id') and part['batch_id'] != batch_id:
        raise MineruJobError('mineru_batch_conflict')
    if not part.get('batch_id') and part.get('state') != 'submitting':
        raise MineruJobError('mineru_part_submission_unknown')
    part.update(batch_id=batch_id, state='submitted')
    job.parts[number - 1] = part
    # Part two may be accepted before part one by the local service.
    if number == 1 or not job.batch_id:
        job.batch_id = batch_id
    job.status = MineruJob.Status.SUBMITTED
    job.error_code = ''
    job.save(update_fields=['parts', 'batch_id', 'status', 'error_code', 'updated_at'])
    return job


@transaction.atomic
def reclaim_missing_local_part(job_id, number, receipt, *, expected_attempt):
    """Fence one replacement of an explicitly lost, in-flight loopback job."""
    from .mineru_local_client import LOCAL_RECEIPT
    job = MineruJob.objects.select_for_update(of=('self',)).select_related(
        'task__version__document__knowledge_base', 'policy__approved_by').get(pk=job_id)
    _require_expected_attempt(job, expected_attempt)
    _require_job(job, lock=True)
    if (not settings.MCP_RAG_MINERU_LOCAL_API_URL or not isinstance(receipt, str)
            or LOCAL_RECEIPT.fullmatch(receipt) is None or job.status != MineruJob.Status.SUBMITTED
            or type(number) is not int or not 1 <= number <= len(job.parts)):
        raise MineruJobError('mineru_job_stale')
    part = job.parts[number - 1]
    if (part.get('number') != number or part.get('state') != 'submitted'
            or part.get('batch_id') != receipt or part.get('attempt') != expected_attempt
            or not 1 <= part['page_count'] <= 200):
        raise MineruJobError('mineru_job_stale')
    if 'lost_batch_id' in part:
        raise MineruJobError('mineru_local_task_lost')
    # A crash during replacement leaves the same unknown-submission fence
    # as the first POST. Keep the original receipt for audit.
    part.update(lost_batch_id=receipt, batch_id='', state='submitting')
    job.save(update_fields=['parts', 'updated_at'])


@transaction.atomic
def release_unsubmitted_part(job_id, number, *, expected_attempt):
    """Return a part to ready only after a definitive pre-admission failure."""
    job = MineruJob.objects.select_for_update().get(pk=job_id)
    _require_expected_attempt(job, expected_attempt)
    if not 1 <= number <= len(job.parts):
        raise MineruJobError('mineru_part_manifest_invalid')
    part = dict(job.parts[number - 1])
    if (part.get('state') != 'submitting' or part.get('batch_id')
            or part.get('attempt') != expected_attempt):
        raise MineruJobError('mineru_job_stale')
    part['state'] = 'ready'
    job.parts[number - 1] = part
    job.save(update_fields=['parts', 'updated_at'])


@transaction.atomic
def complete_part(job_id, number, *, expected_attempt):
    job = MineruJob.objects.select_for_update(of=('self',)).select_related(
        'task__version__document__knowledge_base', 'policy__approved_by').get(pk=job_id)
    _require_expected_attempt(job, expected_attempt)
    _require_job(job, lock=True)
    if type(number) is not int or not 1 <= number <= len(job.parts):
        raise MineruJobError('mineru_part_manifest_invalid')
    part = dict(job.parts[number - 1])
    if not part.get('batch_id'):
        raise MineruJobError('mineru_batch_required')
    part['state'] = 'done'
    job.parts[number - 1] = part
    job.save(update_fields=['parts', 'updated_at'])
    return job


@transaction.atomic
def record_batch(job_id, batch_id, *, expected_attempt=None):
    """Bind the provider's opaque batch ID before upload; never save signed URLs."""
    if (not _positive(job_id) or not isinstance(batch_id, str)
            or not re.fullmatch(r'[A-Za-z0-9_-]{1,200}', batch_id)):
        raise MineruJobError('mineru_batch_invalid')
    job = MineruJob.objects.select_for_update(of=('self',)).select_related(
        'task__version__document__knowledge_base', 'policy__approved_by').filter(pk=job_id).first()
    if job is None:
        raise MineruJobError('mineru_job_invalid')
    _require_expected_attempt(job, expected_attempt)
    _require_job(job, lock=True)
    if job.batch_id:
        if job.batch_id != batch_id:
            raise MineruJobError('mineru_batch_conflict')
        return job
    job.batch_id = batch_id
    job.status = MineruJob.Status.SUBMITTED
    job.error_code = ''
    job.save(update_fields=['batch_id', 'status', 'error_code', 'updated_at'])
    return job


@transaction.atomic
def complete_job(job_id, *, expected_attempt=None):
    if not _positive(job_id):
        raise MineruJobError('mineru_job_invalid')
    job = MineruJob.objects.select_for_update(of=('self',)).select_related(
        'task__version__document__knowledge_base', 'policy__approved_by').filter(pk=job_id).first()
    if job is None:
        raise MineruJobError('mineru_job_invalid')
    _require_expected_attempt(job, expected_attempt)
    _require_job(job, lock=True)
    if not job.batch_id:
        raise MineruJobError('mineru_batch_required')
    if job.parts and any(part.get('state') != 'done' or not part.get('batch_id') for part in job.parts):
        raise MineruJobError('mineru_part_manifest_invalid')
    _settle_ocr_quota(job)
    if job.status != MineruJob.Status.SUCCEEDED:
        job.status = MineruJob.Status.SUCCEEDED
        job.error_code = ''
        job.completed_at = timezone.now()
        job.save(update_fields=['status', 'error_code', 'completed_at', 'updated_at'])
    return job


@transaction.atomic
def fail_job(job_id, error_code, *, expected_attempt=None):
    if not _positive(job_id):
        raise MineruJobError('mineru_job_invalid')
    job = MineruJob.objects.select_for_update().filter(pk=job_id).first()
    if job is None:
        raise MineruJobError('mineru_job_invalid')
    _require_expected_attempt(job, expected_attempt)
    if job.status == MineruJob.Status.SUCCEEDED:
        return job
    # A submission that never reached the provider is safe to release. Once a
    # batch was issued, retain the reservation for conservative retry/polling;
    # the provider may already have consumed the pages even when the response
    # was lost. The historical local ledger keeps its prior behavior.
    normalized_error = (error_code if isinstance(error_code, str)
                        and error_code in MINERU_JOB_ERROR_CODES else 'mineru_failed')
    if (not job.batch_id and normalized_error in MINERU_UNSUBMITTED_CONFIG_ERRORS):
        _release_ocr_quota(job)
    job.status = MineruJob.Status.FAILED
    job.error_code = normalized_error
    job.completed_at = timezone.now()
    job.save(update_fields=['status', 'error_code', 'completed_at', 'updated_at'])
    return job
