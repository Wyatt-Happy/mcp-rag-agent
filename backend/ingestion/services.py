"""解析路由、质量门禁和可重放的文档事件投递。"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import sys
import tempfile
import time
import zipfile
from contextlib import nullcontext
from datetime import timedelta
from pathlib import Path, PurePosixPath

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from documents.models import DocumentEvent, DocumentVersion, UploadSession
from documents.services import claim_events, complete_event, fail_event
from documents.storage import object_path, object_root
from documents.verification import ObjectVerificationError, verify_private_object
from knowledge_bases.services import visible_to
from knowledge_bases.workspace_administration import (workflow_administrator,
    workflow_libraries, workspace_original_source_allowed, workspace_workflows_enabled)

from .chunks import EvidenceChunk, make_chunks
from .models import ContentChunk, ParseArtifact, ParseSecurityCheck, ParseTask
from .persistence import persist_chunks
from .publication import artifact_execution_accepted, task_completion_immutable
from .parsers import _parse_docx, _parse_text, _parse_xlsx
from .sandbox import run_bounded_command
from .tokenization import PinnedTokenizer, copy_tokenizer, freeze_tokenizer, token_chunking_record
from .process_config import (
    PROCESS_CONFIG_SCHEMA_VERSION,
    ProcessConfigError,
    parser_for_config,
    process_config_digest,
    resolve_process_config,
)
from .safety import (
    enforce_archive_budget,
    office_risk_flags,
    parser_resource_limits,
    reject_unsafe_xml,
    sandbox_record,
    text_risk_flags,
    unicode_record,
)
from operations.models import QuotaBucket, QuotaReservation
from operations.quota import (
    QuotaError, QuotaExceeded, _find_buckets, reserve_quota, release_quota, settle_quota,
)
from operations.disk_space import VolumeWriteBudget, BudgetedWriter, DiskSpaceError


logger = logging.getLogger('ingestion.parse')

_PARSERS = {
    '.txt': 'text', '.md': 'text', '.docx': 'docx', '.doc': 'legacy-doc',
    '.xlsx': 'xlsx', '.xls': 'xls', '.pdf': 'pdf',
}

_RETAINED_PARSE_KEYS = ('native_execution', 'native_product', 'native_cleanup', 'supervision')


class ParseClaimRejected(ValueError):
    """A selected notification no longer has an ordinary queued claim."""


def _ordinary_parse_lifecycle_retained(task):
    # Retained execution evidence, even malformed, cannot enter ordinary mutation.
    return isinstance(task.sandbox_record, dict) and any(
        name in task.sandbox_record for name in _RETAINED_PARSE_KEYS)


def _ordinary_parse_candidates():
    newer = ParseTask.objects.filter(
        version_id=OuterRef('version_id'), parser=OuterRef('parser'),
        generation__gt=OuterRef('generation'))
    return (ParseTask.objects.filter(~Exists(newer), version__deletion_request__isnull=True)
            .exclude(version__status=DocumentVersion.Status.WITHDRAWN)
            .exclude(sandbox_status=ParseTask.SandboxStatus.RUNNING)
            .exclude(sandbox_record__has_any_keys=_RETAINED_PARSE_KEYS))


def _ordinary_parse_queue():
    return _ordinary_parse_candidates().filter(status=ParseTask.Status.QUEUED)


def _parse_quota_keys(version):
    """Return the configured original-byte bucket for a knowledge base.

    ``kb:<id>`` is the historical local naming used by the quota tests.  The
    longer spelling is accepted for operators who prefer the model name.  A
    missing bucket is deliberately returned as the short key so
    ``reserve_quota`` fails closed with ``quota_unavailable``.
    """
    knowledge_base_id = version.document.knowledge_base_id
    short_key = f'kb:{knowledge_base_id}'
    long_key = f'knowledge_base:{knowledge_base_id}'
    configured = set(QuotaBucket.objects.filter(
        metric=QuotaBucket.Metric.ORIGINAL_BYTES,
        enabled=True,
        scope_key__in=(short_key, long_key),
    ).values_list('scope_key', flat=True))
    if short_key in configured:
        return [short_key]
    if long_key in configured:
        return [long_key]
    return [short_key]


def _parse_quota_is_configured():
    """Whether the unified original-byte ledger is enabled in this database."""
    return QuotaBucket.objects.filter(
        metric=QuotaBucket.Metric.ORIGINAL_BYTES).exists()


def _quota_key(task):
    return f'parse:{task.pk}:generation:{task.generation}'


def _quota_record(task):
    record = task.sandbox_record if isinstance(task.sandbox_record, dict) else {}
    value = record.get('quota')
    return value if isinstance(value, dict) else None


def _quota_metadata(task, reservation, *, state=None):
    return {
        'idempotency_key': reservation.idempotency_key,
        'metric': reservation.metric,
        'amount': reservation.amount,
        'actual_amount': reservation.actual_amount,
        'state': state or reservation.state,
        'bucket_ids': list(reservation.bucket_ids or []),
        'scope_keys': list(reservation.metadata.get('scope_keys', []))
            if isinstance(reservation.metadata, dict) else [],
        'source_version_id': task.version_id,
        'generation': task.generation,
    }


@transaction.atomic
def _reserve_parse_quota(task, version, *, idempotency_key=None):
    """Reserve original bytes once for this task generation.

    Local fixtures predating T18 have no original-byte bucket at all.  They
    retain a plainly marked compatibility record; once any original-byte
    bucket is configured, a missing KB bucket is fail-closed.
    """
    if not _parse_quota_is_configured() and settings.LOCAL_MODE:
        return None
    amount = int(version.size)
    if amount <= 0:
        raise QuotaExceeded('quota_unavailable')
    key = idempotency_key or _quota_key(task)
    buckets = _find_buckets(QuotaBucket.Metric.ORIGINAL_BYTES, _parse_quota_keys(version))
    if len(buckets) != 1 or buckets[0].scope_kind != QuotaBucket.Scope.KNOWLEDGE_BASE:
        raise QuotaExceeded('quota_unavailable')
    keys = [f'{bucket.scope_key}@{bucket.window_key}' for bucket in buckets]
    reservation = reserve_quota(
        metric=QuotaBucket.Metric.ORIGINAL_BYTES,
        amount=amount,
        bucket_keys=keys,
        idempotency_key=key,
        metadata={
            'scope_keys': keys,
            'task_id': task.pk,
            'version_id': version.pk,
            'generation': task.generation,
        },
    )
    record = _quota_metadata(task, reservation)
    try:
        _bound_parse_quota(task, record=record)
    except ValueError as error:
        raise QuotaExceeded('quota_unavailable') from error
    return record


def _bound_parse_quota(task, *, record=None):
    if record is None:
        record = _quota_record(task)
    key = record.get('idempotency_key') if record is not None else None
    if (not isinstance(key, str) or len(key) > 200
            or re.fullmatch(re.escape(_quota_key(task)) + r'(?::retry:[1-9][0-9]*)?', key) is None):
        raise ValueError('quota_unavailable')
    if ':retry:' in key and int(key.rsplit(':', 1)[1]) > task.attempt + 1:
        raise ValueError('quota_unavailable')
    reservation = QuotaReservation.objects.select_for_update().filter(idempotency_key=key).first()
    metadata = reservation.metadata if reservation is not None else None
    owner = {'task_id': task.pk, 'version_id': task.version_id, 'generation': task.generation}
    if (reservation is None or not isinstance(metadata, dict)
            or reservation.metric != QuotaBucket.Metric.ORIGINAL_BYTES
            or reservation.amount != int(task.version.size)
            or json.dumps({name: metadata.get(name) for name in owner}, sort_keys=True) != json.dumps(owner, sort_keys=True)
            or json.dumps(record, sort_keys=True) != json.dumps(_quota_metadata(task, reservation), sort_keys=True)):
        raise ValueError('quota_unavailable')
    bucket_ids = reservation.bucket_ids
    scope_keys = metadata.get('scope_keys')
    if (not isinstance(bucket_ids, list) or len(bucket_ids) != 1
            or type(bucket_ids[0]) is not int or bucket_ids[0] < 1
            or not isinstance(scope_keys, list) or len(scope_keys) != 1
            or not isinstance(scope_keys[0], str) or not 1 <= len(scope_keys[0]) <= 128):
        raise ValueError('quota_unavailable')
    bucket = QuotaBucket.objects.select_for_update().filter(pk=bucket_ids[0]).first()
    if (bucket is None or not bucket.enabled
            or bucket.scope_kind != QuotaBucket.Scope.KNOWLEDGE_BASE
            or bucket.metric != QuotaBucket.Metric.ORIGINAL_BYTES
            or bucket.scope_key not in {f'kb:{task.version.document.knowledge_base_id}',
                                       f'knowledge_base:{task.version.document.knowledge_base_id}'}
            or not isinstance(bucket.window_key, str) or not 1 <= len(bucket.window_key) <= 32
            or '@' in bucket.window_key
            or scope_keys[0] != f'{bucket.scope_key}@{bucket.window_key}'):
        raise ValueError('quota_unavailable')
    return reservation


def _require_parse_quota(task, version):
    """Check the reservation before a parser process is started."""
    record = _quota_record(task)
    if record is None or record.get('state') == 'legacy_local_bypass':
        if not _parse_quota_is_configured() and settings.LOCAL_MODE:
            return None
        raise ValueError('quota_unavailable')
    reservation = _bound_parse_quota(task)
    if (task.version_id != version.pk or reservation.amount != int(version.size)
            or reservation.state != QuotaReservation.State.RESERVED):
        raise ValueError('quota_unavailable')
    return reservation


def _settle_parse_quota(task, version):
    record = _quota_record(task)
    reservation = _require_parse_quota(task, version)
    if reservation is None:
        return record
    reservation = settle_quota(reservation.idempotency_key, actual_amount=int(version.size))
    return _quota_metadata(task, reservation)


def _release_parse_quota(task):
    record = _quota_record(task)
    if record is None or record.get('state') in {
            'legacy_local_bypass', 'unavailable', 'released'}:
        return record
    reservation = _bound_parse_quota(task)
    reservation = release_quota(reservation.idempotency_key)
    return _quota_metadata(task, reservation)


def _parser_for_name(name):
    suffix = PurePosixPath(name).suffix.lower()
    if suffix == '.doc':
        from .doc_conversion import conversion_configured
        if conversion_configured():
            return 'docx'
    return _PARSERS.get(suffix)


@transaction.atomic
def _freeze_process_config(version, parser, overrides=None):
    """Resolve and redact the parse configuration before task creation."""
    knowledge_base = version.document.knowledge_base
    effective = resolve_process_config(
        getattr(knowledge_base, 'processing_config', {}), overrides)
    actual_parser = parser
    requires_conversion = parser is not None and parser.startswith('legacy-')
    if parser is not None and not requires_conversion:
        actual_parser = parser_for_config(effective, parser)
        if actual_parser == 'mineru':
            effective['parser_engine'] = 'mineru'
    effective.pop('tokenizer_snapshot', None)
    # Legacy tasks only record conversion review; validate and freeze their
    # config/assets without claiming that a chunking parser has executed.
    if (not requires_conversion and effective.get('parent_chunk_size') is not None
            and actual_parser not in {'text', 'docx', 'xlsx', 'xls', 'pdf', 'mineru'}):
        raise ProcessConfigError('Parent chunking is unavailable for this parser',
                                 code='parent_chunking_unsupported', field='parser_engine')
    tokenizer_snapshot = freeze_tokenizer()
    if tokenizer_snapshot is not None:
        if not requires_conversion and actual_parser not in {'text', 'docx', 'xlsx', 'xls', 'pdf', 'mineru'}:
            raise ProcessConfigError('Token chunking is unavailable for this parser',
                                     code='tokenizer_parser_unsupported', field='parser_engine')
        effective['tokenizer_snapshot'] = tokenizer_snapshot
    snapshot = dict(effective)
    snapshot.update({
        'config_revision': getattr(knowledge_base, 'processing_config_version', 1),
        'actual_parser': actual_parser or '',
    })
    # Overrides are validated before this function returns.  Persisting the
    # caller's values is useful for audit, but never persist rejected secret
    # fields or a mutable model object.
    requested = dict(overrides or {}) if isinstance(overrides, dict) else {}
    return snapshot, process_config_digest(snapshot), requested, actual_parser


def _source_identity_snapshot(version):
    from identity.models import IdentityState
    upload = version.completed_uploads.order_by('pk').first()
    actor_id = upload.user_id if upload else version.document.created_by_id
    state, _created = IdentityState.objects.get_or_create(user_id=actor_id)
    return {'source_actor_id': actor_id, 'source_identity_revision': state.revision}


def _lock_version_source_scope(version_id, additional_actor_id=None, *, additional_actor_ids=()):
    from knowledge_bases.models import KnowledgeBase
    version = DocumentVersion.objects.select_related('document').get(pk=version_id)
    upload = version.completed_uploads.order_by('pk').first()
    actor_id = upload.user_id if upload else version.document.created_by_id
    # Serialize account changes while letting unrelated workspace events refer
    # to this actor via PostgreSQL's foreign-key KEY SHARE lock.
    list(get_user_model().objects.select_for_update(no_key=True).filter(
        pk__in=({actor_id, additional_actor_id} | set(additional_actor_ids)) - {None}).order_by('pk'))
    KnowledgeBase.objects.select_for_update().get(pk=version.document.knowledge_base_id)


@transaction.atomic
def route_parse(version_id, overrides=None, *, process_overrides=None, event_replay=False):
    """为版本创建唯一解析任务；事件重放只返回原任务。"""
    from operations.resource_pressure import require_resource_capacity, ResourcePressureError
    if overrides is not None and process_overrides is not None:
        raise ProcessConfigError('Provide only one process override mapping')
    if process_overrides is not None:
        overrides = process_overrides
    _lock_version_source_scope(version_id)
    version = (DocumentVersion.objects.select_for_update()
               .select_related('document', 'document__knowledge_base').get(pk=version_id))
    if version.status == DocumentVersion.Status.WITHDRAWN or hasattr(version, 'deletion_request'):
        raise ValueError('Withdrawn versions cannot be parsed')
    parser = _parser_for_name(version.document.name)
    if parser == 'xls' and version.size < 512:  # Too short for an OLE compound header.
        parser = 'legacy-xls'
    parser_key = parser or 'routing'
    # Preserve a historical scan result if this version has not routed yet.
    # Current uploads carry their own finished source receipt.
    security = ParseSecurityCheck.objects.filter(version=version).first()
    upload = _source_upload(version)
    if security is None:
        historical = {
            UploadSession.SecurityStatus.PASSED: ParseSecurityCheck.Status.PASSED,
            UploadSession.SecurityStatus.REJECTED: ParseSecurityCheck.Status.REJECTED,
            UploadSession.SecurityStatus.UNAVAILABLE: ParseSecurityCheck.Status.UNAVAILABLE,
        }
        if upload is not None and upload.security_status in historical:
            status = historical[upload.security_status]
            if (status == ParseSecurityCheck.Status.PASSED and not settings.LOCAL_MODE
                    and upload.security_checked_at is None):
                status = ParseSecurityCheck.Status.UNAVAILABLE
            security = ParseSecurityCheck.objects.create(
                version=version, source_sha256=upload.sha256, status=status,
                scanner=upload.security_scanner,
                signature_version=upload.security_signature,
                findings=upload.security_findings or {},
                checked_at=upload.security_checked_at or timezone.now(),
            )
    existing = (ParseTask.objects.select_for_update()
                .filter(version=version, parser=parser_key)
                .order_by('-generation').first())
    if existing and (event_replay or _ordinary_parse_lifecycle_retained(existing)
            or existing.sandbox_status == ParseTask.SandboxStatus.RUNNING
            or existing.status in {
            ParseTask.Status.QUEUED, ParseTask.Status.PROCESSING,
            ParseTask.Status.REVIEW, ParseTask.Status.DONE}):
        return existing
    generation = (existing.generation + 1) if existing else 1
    identity_snapshot = _source_identity_snapshot(version)
    # Freeze the effective config while the version row is locked.  A bad
    # override raises before a task exists; a queued duplicate keeps its old
    # snapshot through the early return above.
    snapshot, digest, requested, actual_parser = _freeze_process_config(
        version, parser, overrides)
    config_revision = snapshot['config_revision']
    if parser is None:
        task = ParseTask.objects.create(
            **identity_snapshot,
            version=version, parser=parser_key, generation=generation,
            status=ParseTask.Status.REVIEW, error_code='unsupported_format',
            config_snapshot=snapshot,
            config_version=PROCESS_CONFIG_SCHEMA_VERSION,
            config_revision=config_revision,
            config_digest=digest,
            requested_overrides=requested,
            sandbox_status=ParseTask.SandboxStatus.FAILED,
            resource_limits=parser_resource_limits(parser_key),
            sandbox_record=sandbox_record(parser_key, status='rejected',
                                          error_code='unsupported_format'))
        version.status = DocumentVersion.Status.REVIEW
        version.save(update_fields=['status'])
        return task
    if parser.startswith('legacy-'):
        task = ParseTask.objects.create(
            **identity_snapshot,
            version=version, parser=parser, generation=generation,
            status=ParseTask.Status.REVIEW, error_code='conversion_required',
            config_snapshot=snapshot,
            config_version=PROCESS_CONFIG_SCHEMA_VERSION,
            config_revision=config_revision,
            config_digest=digest,
            requested_overrides=requested,
            sandbox_status=ParseTask.SandboxStatus.FAILED,
            resource_limits=parser_resource_limits(parser),
            sandbox_record=sandbox_record(parser, status='rejected',
                                          error_code='conversion_required'))
        version.status = DocumentVersion.Status.REVIEW
        version.save(update_fields=['status'])
        return task
    if not _source_admitted(version, upload, security):
        task = ParseTask.objects.create(
            **identity_snapshot,
            version=version, parser=parser, generation=generation,
            status=ParseTask.Status.REVIEW, error_code='security_not_cleared',
            config_snapshot=snapshot,
            config_version=PROCESS_CONFIG_SCHEMA_VERSION,
            config_revision=config_revision,
            config_digest=digest,
            requested_overrides=requested,
            sandbox_status=ParseTask.SandboxStatus.FAILED,
            resource_limits=parser_resource_limits(parser),
            sandbox_record=sandbox_record(parser, status='rejected',
                                          error_code='security_not_cleared'))
        version.status = DocumentVersion.Status.REVIEW
        version.save(update_fields=['status'])
        return task
    task = ParseTask.objects.create(
        **identity_snapshot,
        version=version, parser=parser, generation=generation,
        status=ParseTask.Status.QUEUED,
        config_snapshot=snapshot,
        config_version=PROCESS_CONFIG_SCHEMA_VERSION,
        config_revision=config_revision,
        config_digest=digest,
        requested_overrides=requested,
        resource_limits=parser_resource_limits(parser),
        sandbox_record=sandbox_record(parser))
    try:
        quota = _reserve_parse_quota(task, version)
    except QuotaError as error:
        # Keep a durable, visible failure so the outbox can be retried after
        # an operator configures the bucket; no parser worker may claim it.
        task.status = ParseTask.Status.FAILED
        task.error_code = ('quota_unavailable'
                           if str(error) == 'quota_unavailable'
                           else 'quota_exceeded')
        task.sandbox_status = ParseTask.SandboxStatus.FAILED
        task.sandbox_record = {
            **sandbox_record(parser, status='failed', error_code=task.error_code),
            'quota': {
                'state': 'unavailable',
                'metric': QuotaBucket.Metric.ORIGINAL_BYTES,
                'amount': int(version.size),
                'scope_keys': _parse_quota_keys(version),
                'source_version_id': version.pk,
                'generation': task.generation,
            },
        }
        task.completed_at = timezone.now()
        task.save(update_fields=['status', 'error_code', 'sandbox_status',
                                 'sandbox_record', 'completed_at', 'updated_at'])
        version.status = DocumentVersion.Status.FAILED
        version.save(update_fields=['status'])
        return task
    if quota is None:
        quota = {
            'state': 'legacy_local_bypass',
            'metric': QuotaBucket.Metric.ORIGINAL_BYTES,
            'amount': int(version.size),
            'scope_keys': _parse_quota_keys(version),
            'source_version_id': version.pk,
            'generation': task.generation,
        }
    task.sandbox_record = {**task.sandbox_record, 'quota': quota}
    try:
        require_resource_capacity('parse')
    except ResourcePressureError as error:
        # Accepted files remain queued with their original reservation. No
        # process is claimed and pressure waiting consumes no parse attempt.
        task.sandbox_record['resource_pause'] = error.code
    task.save(update_fields=['sandbox_record', 'updated_at'])
    return task


@transaction.atomic
def queue_feedback_reparse(user, source_task_id):
    """Stage a new generation; the caller binds its accepted feedback atomically."""
    source = ParseTask.objects.select_related('version__document').get(pk=source_task_id)
    _lock_version_source_scope(source.version_id, additional_actor_id=user.pk)
    version = DocumentVersion.objects.select_for_update().select_related(
        'document__knowledge_base').get(pk=source.version_id)
    if (not visible_to(user, 'review').filter(pk=version.document.knowledge_base_id).exists()
            or not visible_to(user, 'read').filter(pk=version.document.knowledge_base_id).exists()
            or version.status != DocumentVersion.Status.SEARCHABLE
            or not _source_actor_allowed(version, source)):
        raise ValueError('Reprocessing source is unavailable')
    if (source.status != ParseTask.Status.DONE
            or ParseTask.objects.filter(version=version, pk__gt=source.pk).exists()
            or not ContentChunk.objects.filter(parse_artifact__task=source, is_current=True).exists()):
        raise ValueError('Reprocessing source is superseded')
    _require_source_admission(version)
    parser = _parser_for_name(version.document.name)
    if parser is None or parser.startswith('legacy-') or parser != source.parser:
        raise ValueError('Reprocessing parser is unavailable')
    snapshot, digest, requested, actual_parser = _freeze_process_config(version, parser, source.requested_overrides)
    identity_snapshot = _source_identity_snapshot(version)
    task = ParseTask.objects.create(
        **identity_snapshot, version=version, parser=parser,
        generation=source.generation + 1, status=ParseTask.Status.QUEUED,
        config_snapshot=snapshot, config_version=PROCESS_CONFIG_SCHEMA_VERSION,
        config_revision=snapshot['config_revision'], config_digest=digest,
        requested_overrides=requested, resource_limits=parser_resource_limits(parser),
        sandbox_record=sandbox_record(parser))
    try:
        quota = _reserve_parse_quota(task, version)
    except QuotaError as error:
        task.status = ParseTask.Status.FAILED
        task.error_code = ('quota_unavailable'
                           if str(error) == 'quota_unavailable'
                           else 'quota_exceeded')
        task.sandbox_status = ParseTask.SandboxStatus.FAILED
        task.sandbox_record = {
            **sandbox_record(parser, status='failed', error_code=task.error_code),
            'quota': {
                'state': 'unavailable',
                'metric': QuotaBucket.Metric.ORIGINAL_BYTES,
                'amount': int(version.size),
                'scope_keys': _parse_quota_keys(version),
                'source_version_id': version.pk,
                'generation': task.generation,
            },
        }
        task.completed_at = timezone.now()
        task.save(update_fields=['status', 'error_code', 'sandbox_status',
                                 'sandbox_record', 'completed_at', 'updated_at'])
        raise ValueError(task.error_code) from error
    if quota is None:
        quota = {
            'state': 'legacy_local_bypass',
            'metric': QuotaBucket.Metric.ORIGINAL_BYTES,
            'amount': int(version.size),
            'scope_keys': _parse_quota_keys(version),
            'source_version_id': version.pk,
            'generation': task.generation,
        }
    task.sandbox_record = {**task.sandbox_record, 'quota': quota}
    task.save(update_fields=['sandbox_record', 'updated_at'])
    return task


def _no_duplicate_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('parser_product_invalid')
        result[key] = value
    return result


def _validate_product_tree(value, *, depth=0):
    if depth > 32:
        raise ValueError('parser_product_invalid')
    if isinstance(value, dict):
        for key, item in value.items():
            if key in {'path', 'file_path', 'url', 'object_key'}:
                raise ValueError('parser_product_invalid')
            if key == 'bbox' and (not isinstance(item, list) or len(item) != 4
                    or any(type(coordinate) not in (int, float)
                           or not math.isfinite(coordinate) or not 0 <= coordinate <= 1
                           for coordinate in item)
                    or item[0] >= item[2] or item[1] >= item[3]):
                raise ValueError('parser_product_invalid')
            _validate_product_tree(item, depth=depth + 1)
    elif isinstance(value, list):
        for item in value:
            _validate_product_tree(item, depth=depth + 1)
    elif type(value) is float and not math.isfinite(value):
        raise ValueError('parser_product_invalid')


def _decode_parser_product(value, request):
    try:
        product = json.loads(value, object_pairs_hook=_no_duplicate_fields)
        fields = {'schema_version', 'version_id', 'source_sha256', 'parser',
                  'task_id', 'attempt', 'config_digest', 'chunks', 'flags', 'processing_record'}
        if (not isinstance(product, dict) or set(product) != fields
                or product['schema_version'] != 'parser_result/v1'
                or any(type(product[key]) is not int or product[key] != request[key]
                       for key in ('version_id', 'task_id', 'attempt'))
                or any(product[key] != request[key]
                       for key in ('source_sha256', 'parser', 'config_digest'))
                or not isinstance(product['chunks'], list)
                or not isinstance(product['flags'], list)
                or any(not isinstance(flag, str) or not flag or len(flag) > 128
                       for flag in product['flags'])
                or not isinstance(product['processing_record'], dict)
                or 'execution_boundary' in product['processing_record']):
            raise ValueError
        _validate_product_tree(product)
        chunk_fields = set(EvidenceChunk.__dataclass_fields__)
        chunks = []
        ids = set()
        for row in product['chunks']:
            if (not isinstance(row, dict) or set(row) != chunk_fields
                    or type(row['version_id']) is not int or row['version_id'] != request['version_id']
                    or not isinstance(row['chunk_id'], str) or len(row['chunk_id']) > 160
                    or not row['chunk_id'].startswith(f"{request['version_id']}:")
                    or row['chunk_id'] in ids
                    or row['parent_id'] is not None and (
                        not isinstance(row['parent_id'], str) or len(row['parent_id']) > 160)
                    or len(row['content_kind']) > 32
                    or row['table_id'] is not None and len(row['table_id']) > 160):
                raise ValueError
            chunk = EvidenceChunk(**row)
            ids.add(chunk.chunk_id)
            chunks.append(chunk)
        if any(chunk.parent_id and chunk.parent_id not in ids for chunk in chunks):
            raise ValueError
        chunk_map = {chunk.chunk_id: chunk for chunk in chunks}
        if any(chunk.parent_id and (chunk_map[chunk.parent_id].content_kind != 'parent'
                                   or chunk.text not in chunk_map[chunk.parent_id].text) for chunk in chunks):
            raise ValueError
        parents = {chunk.chunk_id: chunk.parent_id for chunk in chunks}
        for chunk in chunks:
            seen = set()
            parent = chunk.parent_id
            while parent:
                if parent in seen or len(seen) >= 32:
                    raise ValueError
                seen.add(parent)
                parent = parents[parent]
        record = product['processing_record']
        config = request.get('process_config', {})
        if config.get('parent_chunk_size') is not None:
            parent_record = {'unit': 'token' if config.get('tokenizer_snapshot') is not None else 'character',
                'parent_size': config['parent_chunk_size'], 'child_size': config['chunk_size'],
                'child_overlap': config['chunk_overlap'],
                'parent_count': sum(chunk.content_kind == 'parent' for chunk in chunks),
                'linked_children': sum(chunk.parent_id is not None for chunk in chunks)}
            if record.get('parent_chunking') != parent_record:
                raise ValueError
            record['parent_chunking'] = parent_record
        for key in ('parser_version', 'render_version'):
            if key in record and (not isinstance(record[key], str) or len(record[key]) > 100):
                raise ValueError
        if request['parser'] in {'pdf', 'pdfplumber', 'mineru', 'pdf_metadata'}:
            pages = record.get('pages')
            count = record.get('page_count')
            if (type(count) is not int or not 0 < count <= request['settings']['MCP_RAG_MAX_PDF_PAGES']
                    or not isinstance(pages, list) or len(pages) != count
                    or any(not isinstance(page, dict) or type(page.get('page')) is not int
                           for page in pages)
                    or {page['page'] for page in pages} != set(range(1, count + 1))):
                raise ValueError
            incomplete = []
            for page in pages:
                if (any(type(page.get(key)) not in (int, float)
                        or not math.isfinite(page[key]) or page[key] <= 0
                        for key in ('width', 'height'))
                        or page['width'] * page['height'] > request['settings']['MCP_RAG_MAX_PDF_PIXELS']
                        or type(page.get('rotation')) is not int
                        or page['rotation'] not in {0, 90, 180, 270}
                        or not isinstance(page.get('routes'), list) or not page['routes']
                        or any(route not in {'native_text', 'table', 'visual_review',
                                             'ocr', 'ocr_pending', 'failed', 'blank'}
                               for route in page['routes'])
                        or not isinstance(page.get('quality_flags'), list)
                        or any(not isinstance(flag, str) or not flag or len(flag) > 128
                               for flag in page['quality_flags'])):
                    raise ValueError
                reading_order = page.get('reading_order')
                if reading_order is not None and request['parser'] in {'pdf', 'pdfplumber'}:
                    if (not isinstance(reading_order, dict)
                            or reading_order.get('status') not in {'verified_single_column', 'verified_two_columns', 'unverified'}
                            or reading_order.get('method') not in {'native_geometry/v1', 'native_geometry/v2'}
                            or reading_order['status'] == 'verified_two_columns'
                                and reading_order['method'] != 'native_geometry/v2'
                            or not isinstance(reading_order.get('reasons'), list)
                            or any(reason not in {'unsupported_text_direction', 'multiple_text_columns',
                                'overlapping_text_and_table', 'overlapping_tables', 'cropped_structure'}
                                for reason in reading_order['reasons'])
                            or bool(reading_order['reasons']) != (reading_order['status'] == 'unverified')
                            or not isinstance(reading_order.get('blocks'), list)):
                        raise ValueError
                    if reading_order['status'] == 'unverified':
                        page['quality_flags'].append('reading_order_unverified')
                    block_chunks = []
                    for ordinal, block in enumerate(reading_order['blocks'], 1):
                        if (not isinstance(block, dict) or block.get('ordinal') != ordinal
                                or block.get('block_id') != f"{request['version_id']}:pdf:p{page['page']}:block:{ordinal}"
                                or block.get('content_kind') not in {'paragraph', 'table'}
                                or 'writing_direction' in block
                                    and block['writing_direction'] not in {'btt', 'ttb'}
                                or not isinstance(block.get('bbox'), list) or len(block['bbox']) != 4
                                or any(type(value) not in (int, float) or not math.isfinite(value)
                                    or not 0 <= value <= 1 for value in block['bbox'])
                                or block['bbox'][0] > block['bbox'][2] or block['bbox'][1] > block['bbox'][3]
                                or not isinstance(block.get('chunk_ids'), list) or not block['chunk_ids']):
                            raise ValueError
                        for chunk_id in block['chunk_ids']:
                            chunk = chunk_map.get(chunk_id)
                            if (chunk is None or chunk.locator.get('page') != page['page']
                                    or chunk.locator.get('reading_order_block') != block['block_id']
                                    or chunk.locator.get('reading_order_ordinal') != ordinal
                                    or chunk.locator.get('writing_direction') != block.get('writing_direction')):
                                raise ValueError
                        block_chunks.extend(block['chunk_ids'])
                    if (len(block_chunks) != len(set(block_chunks))
                            or set(block_chunks) != {chunk.chunk_id for chunk in chunks
                                if chunk.locator.get('page') == page['page']}):
                        raise ValueError
                if (set(page['routes']) & {'ocr_pending', 'failed'}
                        or request['parser'] in {'pdf', 'pdfplumber'}
                        and 'reading_order_unverified' in page['quality_flags']):
                    incomplete.append(page['page'])
                product['flags'].extend(page['quality_flags'])
                if 'ocr_pending' in page['routes']:
                    product['flags'].append('ocr_required')
                if 'failed' in page['routes']:
                    product['flags'].append('page_parse_failed')
            if request['parser'] in {'pdf', 'pdfplumber'}:
                from .pdf_backend import PDF_IMAGE_REGIONS_VERSION, validate_pdf_image_regions
                # A current child cannot self-declare an old parser version
                # to bypass the schema; legacy persisted artifacts stay readable.
                if record.get('image_regions_version') != PDF_IMAGE_REGIONS_VERSION:
                    raise ValueError('parser_product_invalid')
                validate_pdf_image_regions(record, request['version_id'],
                                           request['settings']['MCP_RAG_MAX_PDF_PIXELS'])
            elif request['parser'] in {'mineru', 'pdf_metadata'}:
                from .pdf_backend import validate_pdf_image_regions
                validate_pdf_image_regions(record, request['version_id'],
                                           request['settings']['MCP_RAG_MAX_PDF_PIXELS'])
            if record.get('incomplete_pages') != incomplete:
                raise ValueError
            for chunk in chunks:
                spans = chunk.source_spans
                if (type(chunk.locator.get('page')) is not int
                        or not 1 <= chunk.locator['page'] <= count
                        or not spans or any(not isinstance(span, dict)
                            or type(span.get('page')) is not int or not 1 <= span['page'] <= count
                            or 'bbox' not in span for span in spans)):
                    raise ValueError
                if request['parser'] == 'mineru':
                    locator = chunk.locator
                    block_id = locator.get('source_block_id')
                    if (not isinstance(block_id, str) or not re.fullmatch(
                            rf"{request['version_id']}:mineru:p{locator['page']}:b[1-9][0-9]*", block_id)
                            or not (chunk.chunk_id == block_id or chunk.chunk_id.startswith(block_id + ':'))
                            or locator.get('extraction') not in {
                                'mineru_legacy_content_list', 'mineru_docvortex_middle_v2'}
                            or locator.get('text_offset_basis') != 'mineru_adapted_block'
                            or locator.get('bbox_precision') != 'provider_block'
                            or locator.get('source_content_kind') not in {'paragraph', 'heading', 'formula',
                                'footnote', 'header', 'footer', 'page_number', 'aside_text', 'list', 'code',
                                'table', 'figure_caption'}
                            or any(type(locator.get(key)) is not int for key in (
                                'text_start', 'text_end', 'source_block_text_length'))
                            or not 0 <= locator['text_start'] < locator['text_end'] <= locator['source_block_text_length']
                            or locator['text_end'] - locator['text_start'] != len(chunk.text)
                            or len(spans) != 1 or spans[0]['page'] != locator['page']
                            or locator.get('source_spans') != list(spans)):
                        raise ValueError
                    if chunk.parent_id:
                        parent = chunk_map[chunk.parent_id]
                        parent_locator = parent.locator
                        start = locator['text_start'] - parent_locator.get('text_start', -1)
                        if (any(locator.get(key) != parent_locator.get(key) for key in (
                                'source_block_id', 'source_block_text_length', 'source_content_kind', 'page',
                                'page_label', 'text_level', 'representation'))
                                or chunk.section_path != parent.section_path or chunk.source_spans != parent.source_spans
                                or not 0 <= start < start + len(chunk.text) <= len(parent.text)
                                or parent.text[start:start + len(chunk.text)] != chunk.text):
                            raise ValueError
        # Recompute the source-text safety projection in the trusted parent so
        # a child cannot suppress a control-character finding in its envelope.
        record.update(unicode_record(chunks))
        flags = sorted(set(product['flags']) | set(text_risk_flags(chunks)))
        if not chunks and not flags:
            flags = ['empty_content']
        return chunks, flags, record
    except (ValueError, TypeError, KeyError, RecursionError, OverflowError) as error:
        raise ValueError('parser_product_invalid') from error


def _parse_file(version, parser, *, task_id=0, attempt=0, limits=None, config=None,
                service_account_id=None, service_credential_revision=None, docx_warm=None):
    if (parser in {'pdf', 'pdfplumber'}
            or _parser_for_name(version.document.name) == 'pdf' and parser != 'mineru'):
        raise ValueError('unsupported_parser')
    path = object_path(version.object_key)
    if not path.is_file():
        raise ValueError('source_unavailable')
    limits = limits or parser_resource_limits(parser)
    deadline = time.monotonic() + limits['wall_seconds']
    if path.stat().st_size > limits['input_bytes']:
        raise ValueError('parse_input_limit')
    safe_settings = {key: getattr(settings, key) for key in (
        'MCP_RAG_MAX_ARCHIVE_ENTRIES', 'MCP_RAG_MAX_ARCHIVE_EXPANDED_BYTES',
        'MCP_RAG_MAX_ARCHIVE_RATIO', 'MCP_RAG_MAX_PDF_PAGES', 'MCP_RAG_MAX_PDF_PIXELS',
        'MCP_RAG_PARSE_INPUT_BYTES', 'MCP_RAG_PARSE_OUTPUT_BYTES', 'MCP_RAG_DISK_FREE_FLOOR_BYTES')}
    request = {'version_id': version.pk, 'source_sha256': version.sha256,
               'parser': parser, 'task_id': task_id, 'attempt': attempt,
               'process_config': config or {},
               'config_digest': process_config_digest(config or {}), 'settings': safe_settings}
    # Bound the trusted parent's JSON decoder as well as the parser output.
    # This transport limit is separate from the per-task temporary-byte budget.
    child_limits = {**limits, 'output_bytes': min(limits['output_bytes'], 64 * 1024 * 1024)}
    allowed = (lambda: _parse_execution_allowed(
        task_id, attempt, service_account_id=service_account_id,
        service_credential_revision=service_credential_revision)) if task_id else None
    maximum = version.size + limits['output_bytes']
    convert_legacy_doc = parser == 'docx' and PurePosixPath(version.document.name).suffix.lower() == '.doc'
    if convert_legacy_doc:
        from .doc_conversion import MAX_DERIVATIVE_BYTES, convert_doc_snapshot
        maximum += version.size + 2 * MAX_DERIVATIVE_BYTES
    if config and config.get('tokenizer_snapshot') is not None:
        maximum += 32 * 1024 * 1024
    if parser == 'mineru':
        maximum += version.size + 65 * 1024 * 1024
    if (parser == 'docx' and not convert_legacy_doc and task_id
            and getattr(settings, 'MCP_RAG_MINERU_LOCAL_API_URL', '')):
        # The same derived pages exist in the image PDF, provider parts and
        # result bundle. Charge each write against the volume lease up front.
        raster_budget = min(limits['output_bytes'], settings.MCP_RAG_PARSE_OUTPUT_BYTES, 2 * 1024**3)
        request['local_raster'] = True
        request['raster_budget'] = raster_budget
        request['raster_workers'] = limits.get('raster_workers', 0)
        maximum += 3 * raster_budget
    with VolumeWriteBudget(object_root(), maximum) as budget, \
            tempfile.TemporaryDirectory(prefix='parser-', dir=object_root()) as directory:
        root = Path(directory)
        snapshot = root / ('source.pdf' if parser == 'mineru' else 'source')
        digest = hashlib.sha256()
        copied = 0
        with path.open('rb') as source, snapshot.open('xb') as target:
            # Permission is still checked before each write and before launch.
            read_size = 1024 * 1024 if request.get('local_raster') else 64 * 1024
            while data := source.read(read_size):
                _remaining_parse_seconds(deadline)
                if allowed is not None and not allowed():
                    raise ValueError('source_actor_not_authorized')
                copied += len(data)
                if copied > limits['input_bytes'] or copied > version.size:
                    raise ValueError('parse_input_limit')
                budget.write(target, data)
                digest.update(data)
        if copied != version.size or digest.hexdigest() != version.sha256:
            raise ValueError('source_hash_mismatch')
        snapshot.chmod(0o400)
        conversion = None
        if convert_legacy_doc:
            converted = root / 'converted.docx'
            conversion = convert_doc_snapshot(snapshot, converted, version.sha256,
                deadline=deadline, allowed=allowed, budget=budget)
            snapshot = converted
            request['input_sha256'] = conversion['derived_sha256']
            child_limits['input_bytes'] = max(child_limits['input_bytes'], conversion['derived_size'])
        if config and config.get('tokenizer_snapshot') is not None:
            _remaining_parse_seconds(deadline)
            copy_tokenizer(config['tokenizer_snapshot'], root, budget=budget)
            _remaining_parse_seconds(deadline)
        mineru_job = None
        if parser == 'mineru':
            snapshot, mineru_job, cloud_allowed = _prepare_mineru_input(
                snapshot, root, request, child_limits, allowed, task_id, attempt, deadline, budget)
            allowed = cloud_allowed
            digest = hashlib.sha256()
            with snapshot.open('rb') as source:
                while data := source.read(64 * 1024):
                    _remaining_parse_seconds(deadline)
                    if not allowed():
                        raise ValueError('mineru_egress_denied')
                    digest.update(data)
            request['input_sha256'] = digest.hexdigest()
            child_limits['input_bytes'] = max(child_limits['input_bytes'], snapshot.stat().st_size)
        if parser == 'text' and PurePosixPath(version.document.name).suffix.lower() == '.txt':
            from .txt_batch import allow_batch
            if allow_batch(config, version.size):
                request['txt_batch'] = True
        child_limits['wall_seconds'] = _remaining_parse_seconds(deadline)
        result = run_bounded_command(
            [sys.executable, '-I', str(Path(__file__).with_name('child.py')),
             json.dumps(request, ensure_ascii=True, separators=(',', ':'))],
            input_path=snapshot, output_dir=root / 'output', limits=child_limits,
            allowed=allowed, space_budget=budget)
        if result.cancelled:
            raise ValueError('parser_cancelled')
        if result.timed_out:
            raise ValueError('parser_timeout')
        if result.output_limited:
            raise ValueError('parse_output_limit')
        if result.returncode != 0:
            try:
                error = json.loads(result.stdout)
            except (ValueError, TypeError):
                error = {}
            raw = error.get('error_code') if isinstance(error, dict) else None
            if _failure_code(ValueError(raw)) == 'parse_failed':
                logger.warning('parse task %s: parser child exited %s with %r',
                               task_id, result.returncode, str(raw)[:200])
            raise ValueError(_failure_code(ValueError(error.get('error_code', 'parse_failed')))
                             if isinstance(error, dict) else 'parse_failed')
        chunks, flags, record = _decode_parser_product(result.stdout, request)
        if config and config.get('tokenizer_snapshot') is not None:
            tokenizer = PinnedTokenizer(root / 'tokenizer.json', config['tokenizer_snapshot'])
            expected_record = token_chunking_record(chunks, config, tokenizer)
            if record.get('token_chunking') != expected_record:
                raise ValueError('parser_product_invalid')
            record['token_chunking'] = expected_record
            if any(entry['tokens'] > entry['budget'] for entry in expected_record['counts']):
                flags = sorted(set(flags) | {'chunk_exceeds_token_budget'})
            _remaining_parse_seconds(deadline)
        if parser == 'docx':
            image_request = ({**request, 'source_sha256': conversion['derived_sha256']}
                         if conversion else request)
            chunks, flags, record = _docx_image_evidence(
                chunks, flags, record, snapshot, root, image_request, child_limits, allowed,
                task_id, attempt, deadline, budget, legacy_doc_conversion=conversion,
                docx_warm=docx_warm)
            if config and config.get('tokenizer_snapshot') is not None:
                record['token_chunking'] = token_chunking_record(chunks, config, tokenizer)
                if any(entry['tokens'] > entry['budget'] for entry in record['token_chunking']['counts']):
                    flags = sorted(set(flags) | {'chunk_exceeds_token_budget'})
            if config and config.get('parent_chunk_size') is not None:
                record['parent_chunking'].update({
                    'parent_count': sum(chunk.content_kind == 'parent' for chunk in chunks),
                    'linked_children': sum(chunk.parent_id is not None for chunk in chunks)})
        if mineru_job is not None:
            if allowed is None or not allowed():
                raise ValueError('mineru_egress_denied')
            record['cloud_processing'] = _mineru_processing_record(mineru_job)
        if conversion is not None:
            record['doc_conversion'] = conversion
        record['execution_boundary'] = {
            'child_process': True, 'duration_seconds': result.duration_seconds,
            'attempt': attempt, 'task_id': task_id,
            'total_duration_seconds': limits['wall_seconds'] - _remaining_parse_seconds(deadline),
        }
        return chunks, flags, record


def _auxiliary_parser_product(request, snapshot, output, limits, allowed, deadline, budget):
    result = run_bounded_command(
        [sys.executable, '-I', str(Path(__file__).with_name('child.py')),
         json.dumps(request, ensure_ascii=True, separators=(',', ':'))],
        input_path=snapshot, output_dir=output,
        limits={**limits, 'wall_seconds': _remaining_parse_seconds(deadline)},
        allowed=allowed, space_budget=budget)
    if result.cancelled:
        raise ValueError('parser_cancelled')
    if result.timed_out:
        raise ValueError('parser_timeout')
    if result.output_limited:
        raise ValueError('parse_output_limit')
    if result.returncode:
        try:
            code = json.loads(result.stdout).get('error_code', 'parse_failed')
        except (ValueError, AttributeError):
            code = 'parse_failed'
        raise ValueError(_failure_code(ValueError(code)))
    chunks, flags, record = _decode_parser_product(result.stdout, request)
    config = request.get('process_config', {})
    if config.get('tokenizer_snapshot') is not None:
        tokenizer = PinnedTokenizer(snapshot.parent / 'tokenizer.json', config['tokenizer_snapshot'])
        if record.get('token_chunking') != token_chunking_record(chunks, config, tokenizer):
            raise ValueError('parser_product_invalid')
    return chunks, flags, record


def _docx_image_evidence(chunks, flags, record, source, root, request, limits, allowed,
                         task_id, attempt, deadline, budget, *, legacy_doc_conversion=None,
                         docx_warm=None):
    """Formal tasks alone may OCR raster images; private intake stays offline."""
    from .docx_images import remap_image_chunks, merge_image_chunks
    prepare_request = {**request, 'docx_operation': 'prepare_images',
        'process_config': {}, 'config_digest': process_config_digest({})}
    from .pipeline_pressure import interactive_busy
    if prepare_request.get('raster_workers') and interactive_busy():
        prepare_request['raster_workers'] = min(4, prepare_request['raster_workers'])
    prepared = root / 'docx-images'
    image_limits = limits
    if request.get('local_raster'):
        image_limits = {**limits, 'output_bytes': request['raster_budget'],
                        'capture_bytes': min(limits['output_bytes'], request['raster_budget'])}
    _, image_flags, manifest = _auxiliary_parser_product(
        prepare_request, source, prepared, image_limits, allowed, deadline, budget)
    # Preparation intentionally emits a manifest without text chunks. Its
    # generic transport fallback does not mean the DOCX or raster is empty.
    image_flags = [flag for flag in image_flags if flag != 'empty_content']
    if (manifest.get('schema') != 'docx-image-ocr/v1'
            or manifest.get('source_sha256') != request['source_sha256']
            or not isinstance(manifest.get('images'), list)
            or not isinstance(manifest.get('source_images'), list)
            or not isinstance(manifest.get('source_order'), dict)):
        raise ValueError('parser_product_invalid')
    flags = sorted(set(flags) | set(image_flags))
    record['image_ocr'] = {'schema': manifest['schema'], 'source_sha256': request['source_sha256'],
        'image_count': len(manifest['images']), 'unprocessed_images': manifest['unprocessed_images'],
        'status': 'pending' if manifest['images'] else 'incomplete' if image_flags else 'not_required'}
    if not manifest['images']:
        return chunks, flags, record
    raster_pdf = prepared / 'images.pdf'
    if (raster_pdf.is_symlink() or not raster_pdf.is_file() or raster_pdf.stat().st_nlink != 1
            or not 0 < raster_pdf.stat().st_size <= image_limits['output_bytes']):
        raise ValueError('parser_product_invalid')
    with raster_pdf.open('rb') as handle:
        image_pdf_sha = hashlib.file_digest(handle, 'sha256').hexdigest()
    if image_pdf_sha != manifest.get('pdf_sha256'):
        raise ValueError('source_hash_mismatch')
    raster_pdf.chmod(0o400)
    ocr_root = root / 'docx-ocr'
    ocr_root.mkdir()
    ocr_request = {**request, 'parser': 'mineru', 'source_sha256': image_pdf_sha,
                   'input_sha256': image_pdf_sha,
                   'docx_source_sha256': request['source_sha256']}
    if request.get('local_raster'):
        ocr_request['settings'] = {**request['settings'], 'MCP_RAG_MAX_PDF_PAGES': 2000}
    if request.get('process_config', {}).get('tokenizer_snapshot') is not None:
        copy_tokenizer(request['process_config']['tokenizer_snapshot'], ocr_root, budget=budget)
    conversion_options = {'legacy_doc_conversion': legacy_doc_conversion} if legacy_doc_conversion else {}
    overlap = (docx_warm.during_ocr(chunks, allowed=allowed, deadline=deadline, manifest=manifest)
               if docx_warm and request.get('local_raster') and not legacy_doc_conversion
               else nullcontext())
    with overlap:
        bundle, job, cloud_allowed = _prepare_mineru_input(
            raster_pdf, ocr_root, ocr_request, limits, allowed, task_id, attempt, deadline, budget,
            docx_warm=docx_warm, **conversion_options)
        with bundle.open('rb') as handle:
            bundle_sha = hashlib.file_digest(handle, 'sha256').hexdigest()
        ocr_request['input_sha256'] = bundle_sha
        ocr, ocr_flags, ocr_record = _auxiliary_parser_product(
            ocr_request, bundle, ocr_root / 'output', {**limits,
                'input_bytes': max(limits['input_bytes'], bundle.stat().st_size)},
            cloud_allowed, deadline, budget)
    if not cloud_allowed():
        raise ValueError('mineru_egress_denied')
    mapped, missing = remap_image_chunks(ocr, request['version_id'], manifest)
    chunks = merge_image_chunks(chunks, mapped, manifest)
    if missing:
        flags.append('docx_image_ocr_unrecognized')
    flags = sorted(set(flags) | set(ocr_flags))
    record['image_ocr'].update({'status': 'incomplete'
        if missing or manifest['unprocessed_images'] or image_flags else 'recognized',
        'pdf_page_count': manifest.get('pdf_page_count', len(manifest['images'])),
        'images': manifest['images'], 'derived_pdf_sha256': image_pdf_sha,
        'unrecognized_images': missing, 'provider_quality_flags': ocr_flags})
    record['cloud_processing'] = {**_mineru_processing_record(job),
        'source_kind': 'docx_raster_images',
        'source_sha256': (legacy_doc_conversion['source_sha256']
                          if legacy_doc_conversion else request['source_sha256']),
        'derived_pdf_sha256': image_pdf_sha}
    record['submitted_page_count'] = ocr_record.get('submitted_page_count', ocr_record['page_count'])
    return chunks, flags, record


def _mineru_processing_record(job):
    from .mineru_client import is_local_mineru_receipt

    record = {'provider': 'mineru', 'job_id': job.pk, 'reserved_pages': job.reserved_pages,
              'batch_id': job.batch_id}
    if is_local_mineru_receipt(job.batch_id):
        return {**record, 'api_version': 'v1', 'network_boundary': 'loopback_mineru_tasks',
                'result_origin': 'self_hosted_mineru_tasks_result'}
    return {**record, 'api_version': 'v4', 'network_boundary': 'supervised_official_sdk',
            'result_origin': 'official_sdk_public_result', 'sdk_version': 'mineru-open-sdk-0.2.5'}


def _remaining_parse_seconds(deadline):
    remaining = int(deadline - time.monotonic())
    if remaining <= 0:
        raise ValueError('parser_timeout')
    return remaining


class MineruLocalPreparationError(ValueError):
    """Retain the real local error while proving no SDK submission began."""


def _mineru_submission_pages(task_id, record, *, local_raster=False):
    from .models import MineruJob
    from .pdf_tiles import page_tiles
    pages = record.get('pages')
    if not pages:
        return record['page_count'], False, None
    replay_id = ParseTask.objects.filter(pk=task_id).values_list('reused_mineru_job_id', flat=True).first()
    previous = MineruJob.objects.filter(task_id=task_id).only('reserved_pages').first()
    # Existing non-tiled reservations and immutable result replays keep exactly
    # the input they originally submitted. A new generation may tile afresh.
    if replay_id is not None or previous is not None and previous.reserved_pages == record['page_count']:
        return record['page_count'], False, None
    tiles = page_tiles(pages, max_pages=2000 if local_raster else 1000)
    if len(tiles) == record['page_count']:
        return record['page_count'], False, None
    return len(tiles), True, tiles


def _prepare_mineru_input(snapshot, root, request, limits, allowed, task_id, attempt, deadline, budget,
                          *, legacy_doc_conversion=None, docx_warm=None):
    """Bind one authorized source to MinerU; source/result parsing stays isolated."""
    from .mineru_client import configured_mineru_client, is_local_mineru_receipt
    from .mineru_jobs import reserve_job, job_allowed, record_batch, fail_job, result_replay_job
    if not task_id or allowed is None or not allowed():
        raise ValueError('mineru_egress_denied')
    local_raster = bool(request.get('local_raster') and request.get('docx_source_sha256')
                        and not legacy_doc_conversion and settings.MCP_RAG_MINERU_LOCAL_API_URL)
    source_limit = request['raster_budget'] if local_raster else settings.MCP_RAG_MINERU_MAX_FILE_BYTES
    if snapshot.stat().st_size > source_limit:
        raise ValueError('mineru_input_limit')
    preflight = {**request, 'parser': 'pdf_metadata',
                 'process_config': {}, 'config_digest': process_config_digest({})}
    result = run_bounded_command(
        [sys.executable, '-I', str(Path(__file__).with_name('child.py')),
         json.dumps(preflight, ensure_ascii=True, separators=(',', ':'))],
        input_path=snapshot, output_dir=root / 'preflight',
        limits={**limits, 'wall_seconds': _remaining_parse_seconds(deadline)}, allowed=allowed,
        space_budget=budget)
    if result.cancelled:
        raise ValueError('parser_cancelled')
    if result.timed_out:
        raise ValueError('parser_timeout')
    if result.output_limited:
        raise ValueError('parse_output_limit')
    if result.returncode != 0:
        try:
            code = _failure_code(ValueError(json.loads(result.stdout).get('error_code', '')))
        except (ValueError, TypeError, AttributeError):
            code = 'mineru_preflight_failed'
        raise ValueError(code if code != 'parse_failed' else 'mineru_preflight_failed')
    _chunks, flags, record = _decode_parser_product(result.stdout, preflight)
    # This checks original page geometry and active-content metadata only.
    # Provider content never fills or overrides source-security findings.
    if 'pdf_risk_inspection_incomplete' in flags:
        raise ValueError('pdf_risk_inspection_incomplete')
    if set(flags) - {'ocr_required', 'empty_content'}:
        raise ValueError('pdf_active_content')
    submitted_pages, tiled, tiles = _mineru_submission_pages(task_id, record, local_raster=local_raster)
    conversion_options = {'legacy_doc_conversion': legacy_doc_conversion} if legacy_doc_conversion else {}
    replay = result_replay_job(task_id, attempt, submitted_pages, **conversion_options)
    reserve_options = ({'docx_source_sha256': request['docx_source_sha256']}
                       if local_raster else conversion_options)
    job = replay or reserve_job(task_id, attempt, submitted_pages, **reserve_options)
    endpoint = settings.MCP_RAG_MINERU_LOCAL_API_URL
    from threading import Lock
    budget_lock = Lock()
    receipts = [job.batch_id, *(part.get('batch_id') for part in job.parts)]
    def cloud_allowed():
        with budget_lock:
            budget.check()
        if not allowed():
            return False
        if replay is not None:
            try:
                return result_replay_job(task_id, attempt, submitted_pages, **conversion_options).pk == job.pk
            except (ValueError, AttributeError):
                return False
        return job_allowed(job.pk)
    submission_started = False
    try:
        if any(is_local_mineru_receipt(receipt) != bool(endpoint) for receipt in receipts if receipt):
            raise ValueError('mineru_transport_mismatch')
        client = configured_mineru_client(
            endpoint,
            timeout_seconds=min(settings.MCP_RAG_MINERU_TIMEOUT_SECONDS,
                                _remaining_parse_seconds(deadline)),
            max_result_bytes=min(limits['output_bytes'], 64 * 1024 * 1024),
            space_budget=budget)
        parts = None
        results = []
        if (request.get('docx_source_sha256') or tiled or record['page_count'] > 200 or job.parts or record.get('source_frame_version')
                or record.get('source_encrypted') or record.get('source_navigation_repairs')
                or record.get('source_resource_repairs')):
            from .mineru_jobs import (
                configure_parts, claim_part, record_part_batch, complete_part, release_unsubmitted_part,
            )
            prepared = root / 'prepared'
            # Persisted input identities remain immutable: reconstruct old
            # geometry at its original bound only to poll known historical
            # batches. claim_part still refuses any new >200-page submission.
            saved_maximum = max((part.get('page_count', 0) for part in job.parts), default=200)
            part_limit = (request['raster_budget'] if local_raster
                          else min(settings.MCP_RAG_PARSE_OUTPUT_BYTES, 400_000_000))
            result = run_bounded_command(
                [sys.executable, '-I', str(Path(__file__).with_name('pdf_input.py')),
                 json.dumps({'settings': request['settings'], 'max_pages': saved_maximum,
                             **({'docx_raster': True} if local_raster else {}),
                             'legacy_replay': bool(job.parts), 'tile_long_pages': tiled}, separators=(',', ':'))],
                input_path=snapshot, output_dir=prepared,
                limits={**limits, 'wall_seconds': _remaining_parse_seconds(deadline),
                        'output_bytes': part_limit, 'capture_bytes': min(part_limit, 64 * 1024**2)},
                allowed=cloud_allowed, space_budget=budget)
            if result.cancelled:
                raise ValueError('parser_cancelled')
            if result.timed_out:
                raise ValueError('parser_timeout')
            if result.output_limited:
                raise ValueError('parse_output_limit')
            try:
                manifest = json.loads(result.stdout)
            except (ValueError, TypeError):
                raise ValueError('mineru_part_manifest_invalid') from None
            if result.returncode:
                raise ValueError(_failure_code(ValueError(manifest.get('error_code', 'parse_failed'))))
            if not isinstance(manifest, dict) or set(manifest) != {'schema', 'parts'} \
                    or manifest['schema'] != 'mineru-parts/v1':
                raise ValueError('mineru_part_manifest_invalid')
            parts = manifest['parts']
            if replay is None:
                configure_parts(job.pk, parts, expected_attempt=attempt)
            elif (len(job.parts) != len(parts)
                    or [{key: saved.get(key) for key in part}
                        for saved, part in zip(job.parts, parts)] != parts):
                raise ValueError('mineru_part_manifest_invalid')
            from .mineru_jobs import reclaim_missing_local_part
            from .mineru_local_client import MissingLocalTask
            from .ocr_pipeline import ordered_parts
            # Only the local service supports two simultaneous jobs. Historical
            # replays never submit, and an existing transaction cannot be shared.
            parallel = (bool(endpoint) and replay is None and len(parts) > 1
                        and not transaction.get_connection().in_atomic_block)

            def run_part(part):
                nonlocal submission_started
                source = prepared / f"part-{part['number']:04d}.pdf"
                if source.is_symlink() or not source.is_file() or source.stat().st_nlink != 1 \
                        or source.stat().st_size != part['size']:
                    raise ValueError('mineru_part_manifest_invalid')
                if local_raster and part['size'] > settings.MCP_RAG_MINERU_MAX_FILE_BYTES:
                    raise ValueError('mineru_input_limit')
                with source.open('rb') as stream:
                    if hashlib.file_digest(stream, 'sha256').hexdigest() != part['sha256']:
                        raise ValueError('mineru_part_manifest_invalid')
                source.chmod(0o400)
                if not cloud_allowed():
                    raise ValueError('mineru_egress_denied')
                # Each local request owns its deadline and cancellation state.
                # cloud_allowed checks the shared volume lease under a mutex.
                transport = (configured_mineru_client(endpoint,
                    max_result_bytes=min(limits['output_bytes'], 64 * 1024 * 1024))
                    if parallel else client)
                claimed = (claim_part(job.pk, part['number'], expected_attempt=attempt)
                           if replay is None else job.parts[part['number'] - 1])
                submission_started = True
                for replacement in (False, True):
                    transport.timeout_seconds = min(settings.MCP_RAG_MINERU_TIMEOUT_SECONDS,
                                                    _remaining_parse_seconds(deadline))
                    try:
                        result_bytes = transport.parse(source,
                            data_id=f"{job.data_id}-p{part['number']}", batch_id=claimed['batch_id'],
                            on_batch=lambda batch_id: record_part_batch(
                                job.pk, part['number'], batch_id, expected_attempt=attempt), allowed=cloud_allowed)
                        break
                    except MissingLocalTask as error:
                        if replacement or replay is not None or not endpoint or claimed['batch_id']:
                            raise
                        if not cloud_allowed():
                            raise ValueError('mineru_egress_denied') from None
                        reclaim_missing_local_part(job.pk, part['number'], error.receipt, expected_attempt=attempt)
                    except ValueError as error:
                        if (replay is None and not claimed['batch_id']
                                and str(error) in {'mineru_local_unavailable', 'mineru_local_auth_failed'}):
                            release_unsubmitted_part(job.pk, part['number'], expected_attempt=attempt)
                        raise
                if replay is None:
                    complete_part(job.pk, part['number'], expected_attempt=attempt)
                    if docx_warm and local_raster and not tiled and len(parts) > 1:
                        docx_warm.offer_part(part=part, source=source, result_bytes=result_bytes,
                            request=request, allowed=lambda: allowed() and job_allowed(job.pk))
                _remaining_parse_seconds(deadline)
                return result_bytes

            from .pipeline_pressure import interactive_busy
            results = ordered_parts(parts, run_part, parallel=parallel, busy=interactive_busy)
        else:
            submission_started = True
            results.append(client.parse(
                snapshot, data_id=str(job.data_id), batch_id=job.batch_id,
                on_batch=(lambda batch_id: record_batch(job.pk, batch_id, expected_attempt=attempt))
                    if replay is None else None,
                allowed=cloud_allowed))
        job.refresh_from_db(fields=['batch_id'])
        if not cloud_allowed():
            raise ValueError('mineru_egress_denied')
        bundle = root / 'mineru-bundle.zip'
        with bundle.open('xb') as target:
            with zipfile.ZipFile(BudgetedWriter(target, budget), 'w', compression=zipfile.ZIP_STORED) as archive:
                archive.write(snapshot, 'source.pdf')
                if tiled:
                    archive.writestr('source-page-tiles.json', json.dumps({'schema':'source-page-tiles/v1','tiles':tiles}))
                if parts is None:
                    archive.writestr('result.zip', results[0])
                else:
                    archive.writestr('parts.json', json.dumps({'schema': 'mineru-parts/v1', 'parts': parts}))
                    for number, result_bytes in enumerate(results, 1):
                        archive.writestr(f'result-{number:04d}.zip', result_bytes)
        bundle.chmod(0o400)
        return bundle, job, cloud_allowed
    except Exception as error:
        local_failure = False
        if not submission_started:
            try:
                job.refresh_from_db(fields=['batch_id', 'parts'])
                local_failure = (not job.batch_id and all(part.get('state') == 'ready'
                    and not part.get('batch_id') for part in job.parts))
            except Exception:
                pass  # Missing current proof cannot authorize release/resubmission.
        if replay is None:
            try:
                fail_job(job.pk, 'mineru_local_preflight_failed' if local_failure else _failure_code(error),
                         expected_attempt=attempt)
            except ValueError:
                pass  # A stale worker must not overwrite the new attempt's state.
        if local_failure:
            raise MineruLocalPreparationError(_failure_code(error)) from error
        raise


def _failure_code(error):
    if isinstance(error, DiskSpaceError):
        return str(error)
    from .mineru_client import MINERU_CLIENT_ERROR_CODES
    from .mineru_jobs import MINERU_JOB_ERROR_CODES
    from .pai_chunking import PAI_CHUNKING_ERROR_CODES
    known = {
        'source_hash_mismatch', 'source_unavailable', 'unsupported_parser',
        'invalid_docx_package', 'invalid_xlsx_package', 'invalid_xls_package',
        'xls_active_content', 'xls_version_unsupported', 'pdf_invalid',
        'docx_formula_relationship_invalid', 'docx_image_manifest_mismatch',
        'docx_image_pdf_changed', 'docx_image_source_mismatch', 'source_fingerprint_changed',
        'pdf_encrypted', 'pdf_page_limit', 'pdf_pixel_limit',
        'pdf_page_tree_mismatch', 'pdf_risk_inspection_incomplete', 'pdf_active_content',
        'pdf_backend_unavailable',
        'parse_input_limit', 'parse_output_limit', 'parser_timeout',
        'disk_space_unavailable', 'disk_space_busy', 'disk_space_limit',
        'disk_space_exhausted', 'disk_space_write_failed',
        'parser_product_invalid', 'parser_cancelled', 'source_actor_not_authorized',
        'parser_service_not_authorized',
        'office_archive_entry_limit', 'office_archive_expanded_limit',
        'office_archive_compression_ratio', 'unsafe_archive_path',
        'xml_external_entity', 'security_not_cleared',
        'parse_failed', 'empty_content',
        'tokenizer_snapshot_invalid', 'tokenizer_unavailable', 'tokenizer_artifact_changed',
        'tokenizer_library_invalid', 'tokenizer_artifact_invalid', 'tokenizer_offsets_invalid',
        'tokenizer_parser_unsupported',
        'quota_unavailable', 'quota_exceeded',
        'mineru_input_limit', 'mineru_preflight_failed',
        'mineru_unsafe_archive', 'mineru_duplicate_json_field', 'mineru_json_limit',
        'mineru_result_invalid', 'mineru_table_invalid', 'mineru_geometry_unsupported',
        'mineru_bundle_invalid', 'mineru_text_invalid', 'mineru_layout_invalid',
        'mineru_content_schema_unsupported', 'mineru_source_location_invalid',
        'mineru_heading_invalid', 'mineru_version_invalid', 'mineru_egress_denied',
    } | MINERU_JOB_ERROR_CODES | MINERU_CLIENT_ERROR_CODES | PAI_CHUNKING_ERROR_CODES
    from .doc_conversion import CONVERSION_ERRORS
    known |= CONVERSION_ERRORS
    value = str(error)
    return value if value in known else 'parse_failed'


def _require_latest_task(task):
    if ParseTask.objects.filter(version_id=task.version_id, parser=task.parser,
                                generation__gt=task.generation).exists():
        raise ValueError('Parse generation is superseded')


def _source_actor_allowed(version, task=None):
    if hasattr(version, 'deletion_request'):
        return False
    from identity.models import IdentityState
    upload = version.completed_uploads.select_related('user').order_by('pk').first()
    if upload is not None:
        from knowledge_bases.services import Conflict
        from documents.model_dependencies import require_upload_models
        try:
            require_upload_models(upload)
        except Conflict:
            return False
    actor = upload.user if upload else version.document.created_by
    if task is not None:
        from reviews.feedback import reprocess_authorized
        if not reprocess_authorized(task):
            return False
        if task.source_actor_id is None or task.source_identity_revision is None:
            if not settings.LOCAL_MODE:
                return False
        elif (task.source_actor_id != actor.pk or not IdentityState.objects.filter(
                user_id=actor.pk, revision=task.source_identity_revision, user__is_active=True).exists()):
            return False
    library_id = version.document.knowledge_base_id
    # Retain ordinary source ACLs. The current sole admin may instead rely on
    # their own trusted upload receipt and the task's frozen identity revision;
    # neither a creator label nor a worker impersonated session supplies it.
    return (actor.is_active and (
        any(visible_to(actor, action).filter(pk=library_id).exists()
            for action in ('upload', 'read'))
        or (task is not None and workspace_original_source_allowed(
            version, actor, task.source_identity_revision))))


def _lock_parse_source_scope(task_id, *, actor_id=None):
    # Same actor -> library -> task/version order as conversation creation and
    # identity changes. It closes the final authorization-to-write race.
    version_id = ParseTask.objects.values_list('version_id', flat=True).get(pk=task_id)
    from reviews.models import EvidenceFeedback
    reviewer_id = EvidenceFeedback.objects.filter(reprocess_task_id=task_id).values_list(
        'reviewed_by_id', flat=True).first()
    _lock_version_source_scope(version_id, additional_actor_ids=(reviewer_id, actor_id))


def _source_upload(version):
    if version.source_upload_id is not None:
        return UploadSession.objects.filter(pk=version.source_upload_id).first()
    return version.completed_uploads.order_by('pk').first()


def _source_admitted(version, upload, security):
    from documents.verification import accepted_without_scan
    if upload is not None and upload.security_status in {
            UploadSession.SecurityStatus.REJECTED, UploadSession.SecurityStatus.UNAVAILABLE}:
        return False
    if security is not None:
        return (security.status == ParseSecurityCheck.Status.PASSED
                and security.source_sha256 == version.sha256
                and (settings.LOCAL_MODE or (security.scanner.strip()
                                            and security.signature_version.strip())))
    if upload is not None:
        return accepted_without_scan(version, upload)
    return settings.LOCAL_MODE


def _require_source_admission(version):
    if not _source_admitted(version, _source_upload(version),
                            ParseSecurityCheck.objects.filter(version=version).first()):
        raise ValueError('security_not_cleared')


def _require_parser_service_account(account_id=None, credential_revision=None, *, for_update=False):
    from identity.models import ServiceAccount
    from identity.services import authorize_service_account
    if account_id is None:
        account_id = getattr(settings, 'MCP_RAG_PARSE_SERVICE_ACCOUNT_ID', None)
    if credential_revision is None:
        credential_revision = getattr(settings, 'MCP_RAG_PARSE_SERVICE_CREDENTIAL_REVISION', None)
    if account_id in (None, 0) and credential_revision in (None, 0) and settings.LOCAL_MODE:
        return None
    if type(account_id) is not int or account_id < 1 or type(credential_revision) is not int or credential_revision < 1:
        raise ValueError('parser_service_not_authorized')
    if for_update:
        ServiceAccount.objects.select_for_update().filter(pk=account_id).first()
    try:
        return authorize_service_account(
            account_id, credential_revision=credential_revision, scope='ingestion.parse')
    except PermissionError as error:
        raise ValueError('parser_service_not_authorized') from error


def _parse_execution_allowed(task_id, attempt, *, service_account_id=None,
                             service_credential_revision=None):
    task = ParseTask.objects.select_related('version__document__created_by').filter(
        pk=task_id, attempt=attempt, status=ParseTask.Status.PROCESSING).first()
    if (task is None or _ordinary_parse_lifecycle_retained(task)
            or task.version.status == DocumentVersion.Status.WITHDRAWN):
        return False
    try:
        _require_latest_task(task)
        _require_source_admission(task.version)
        _require_parser_service_account(service_account_id, service_credential_revision)
        return _source_actor_allowed(task.version, task)
    except ValueError:
        return False


def _claim_parse(task_id, *, expected_generation=None, expected_identity_revision=None,
                 service_account_id=None, service_credential_revision=None):
    from operations.recovery_gate import recovery_locked
    from operations.resource_pressure import require_resource_capacity
    if any(value is not None and (type(value) is not int or value < 1)
           for value in (expected_generation, expected_identity_revision)):
        raise ValueError('Invalid parse message generation')
    with transaction.atomic():
        _lock_parse_source_scope(task_id)
        if recovery_locked():
            raise ValueError('recovery_in_progress')
        task = (ParseTask.objects.select_for_update()
                .select_related('version').get(pk=task_id))
        if (expected_generation is not None and task.generation != expected_generation
                or expected_identity_revision is not None
                and task.source_identity_revision != expected_identity_revision):
            raise ParseClaimRejected('Parse message is superseded')
        if task.status != ParseTask.Status.QUEUED:
            raise ParseClaimRejected('Task is not queued')
        if (_ordinary_parse_lifecycle_retained(task)
                or task.sandbox_status == ParseTask.SandboxStatus.RUNNING):
            raise ParseClaimRejected('Task requires its retained execution lifecycle')
        if task.parser == 'pdf' and (
                task.config_snapshot.get('actual_parser') != 'mineru'
                or task.config_snapshot.get('parser_engine') != 'mineru'):
            raise ParseClaimRejected('unsupported_parser')
        version = DocumentVersion.objects.select_for_update().get(pk=task.version_id)
        _require_latest_task(task)
        if version.status == DocumentVersion.Status.WITHDRAWN:
            raise ValueError('Withdrawn versions cannot be parsed')
        _require_source_admission(version)
        machine = _require_parser_service_account(
            service_account_id, service_credential_revision, for_update=True)
        if not _source_actor_allowed(version, task):
            raise ParseClaimRejected('source_actor_not_authorized')
        require_resource_capacity('parse')
        # No parser process may start without the immutable original-byte
        # reservation recorded at routing time.
        _require_parse_quota(task, version)
        if recovery_locked():
            raise ValueError('recovery_in_progress')
        previous_quota = _quota_record(task)
        task.status = ParseTask.Status.PROCESSING
        task.attempt += 1
        task.started_at = timezone.now()
        task.sandbox_status = ParseTask.SandboxStatus.RUNNING
        task.sandbox_record = {
            **sandbox_record(task.parser, status='running'),
            'attempt': task.attempt,
            'started_at': task.started_at.isoformat(),
            'machine_identity': ({'account_id': machine.pk,
                                  'credential_revision': machine.credential_revision}
                                 if machine else None),
        }
        if previous_quota is not None:
            task.sandbox_record['quota'] = previous_quota
        task.save(update_fields=[
            'status', 'attempt', 'started_at', 'sandbox_status',
            'sandbox_record', 'updated_at'])
        if version.status in {DocumentVersion.Status.RECEIVED,
                              DocumentVersion.Status.REVIEW,
                              DocumentVersion.Status.FAILED}:
            version.status = DocumentVersion.Status.PROCESSING
            version.save(update_fields=['status'])
        return task, version


def _fail_parse(task_id, error, attempt):
    from .mineru_jobs import fail_job, MineruJobError
    if _failure_code(error) == 'parse_failed':
        # The stored code stays generic; operators need the real cause.
        logger.warning('parse task %s attempt %s failed: %s', task_id, attempt,
                       type(error).__name__, exc_info=error)
    from .models import MineruJob
    with transaction.atomic():
        _lock_parse_source_scope(task_id)
        task = (ParseTask.objects.select_for_update()
                .select_related('version').get(pk=task_id))
        if _ordinary_parse_lifecycle_retained(task):
            return task
        job_id = MineruJob.objects.filter(task_id=task_id, attempt=attempt).values_list('pk', flat=True).first()
        if job_id is not None:
            try:
                fail_job(job_id, 'mineru_local_preflight_failed' if isinstance(error, MineruLocalPreparationError)
                         else _failure_code(error), expected_attempt=attempt)
            except MineruJobError:
                pass
        if task.status == ParseTask.Status.PROCESSING and task.attempt == attempt:
            quota = _release_parse_quota(task)
            task.status = ParseTask.Status.FAILED
            task.error_code = _failure_code(error)
            task.sandbox_status = (
                ParseTask.SandboxStatus.TIMED_OUT
                if task.error_code in {'worker_timeout', 'parser_timeout'}
                else ParseTask.SandboxStatus.FAILED)
            task.completed_at = timezone.now()
            task.sandbox_record = {
                **sandbox_record(task.parser, status=task.sandbox_status,
                                 error_code=task.error_code),
                'attempt': attempt,
                'completed_at': task.completed_at.isoformat(),
            }
            if quota is not None:
                task.sandbox_record['quota'] = quota
            task.save(update_fields=[
                'status', 'error_code', 'sandbox_status', 'sandbox_record',
                'completed_at', 'updated_at'])
            version = DocumentVersion.objects.select_for_update().get(pk=task.version_id)
            if version.status not in {DocumentVersion.Status.WITHDRAWN,
                                      DocumentVersion.Status.SEARCHABLE}:
                version.status = DocumentVersion.Status.FAILED
                version.save(update_fields=['status'])
        elif ((task.status == ParseTask.Status.CANCELLED or (
                task.status == ParseTask.Status.FAILED and task.error_code == 'worker_timeout'))
                and task.attempt == attempt
                and task.sandbox_status == ParseTask.SandboxStatus.RUNNING):
            # Only the original worker return handles this retained reservation.
            quota = _release_parse_quota(task)
            task.sandbox_status = (ParseTask.SandboxStatus.TIMED_OUT
                if task.status == ParseTask.Status.FAILED else ParseTask.SandboxStatus.CANCELLED)
            task.sandbox_record = {
                'attempt': attempt, 'completed_at': timezone.now().isoformat(),
            }
            if quota is not None:
                task.sandbox_record['quota'] = quota
            task.save(update_fields=['sandbox_status', 'sandbox_record', 'updated_at'])
        return task


def cancel_recovered_library_tasks(library_id):
    from knowledge_bases.models import KnowledgeBase
    if not transaction.get_connection().in_atomic_block:
        raise ValueError('Recovery cancellation requires a transaction')
    library = KnowledgeBase.objects.get(pk=library_id)
    if not (library.recovery_authorization_pending or library.recovery_content_pending):
        raise ValueError('Recovery cancellation requires quarantine')
    tasks = ParseTask.objects.filter(version__document__knowledge_base_id=library_id,
                                     status__in=['queued', 'processing', 'review'])
    # A running sandbox is not declared stopped until its actual supervisor
    # observes exit. Current source authorization stops its result publication.
    cancelled = 0
    for task in tasks.select_for_update().order_by('pk'):
        if (_ordinary_parse_lifecycle_retained(task)
                or task.sandbox_status == ParseTask.SandboxStatus.RUNNING):
            continue
        quota = _release_parse_quota(task)
        task.status = ParseTask.Status.CANCELLED
        task.error_code = 'recovery_quarantined'
        task.sandbox_status = ParseTask.SandboxStatus.CANCELLED
        task.completed_at = timezone.now()
        task.sandbox_record = {
            **sandbox_record(task.parser, status='cancelled',
                             error_code='recovery_quarantined'),
        }
        if quota is not None:
            task.sandbox_record['quota'] = quota
        task.save(update_fields=['status', 'error_code', 'sandbox_status',
                                 'completed_at', 'sandbox_record', 'updated_at'])
        cancelled += 1
    return cancelled


def process_parse_task(task_id, *, expected_generation=None, expected_identity_revision=None,
                        service_account_id=None, service_credential_revision=None):
    """先认领、再在独立事务发布产物，失败时不会留下半份数据库状态。"""
    from operations.recovery_gate import recovery_locked
    if recovery_locked():
        raise ValueError('recovery_in_progress')
    task, version = _claim_parse(
        task_id, expected_generation=expected_generation,
        expected_identity_revision=expected_identity_revision,
        service_account_id=service_account_id,
        service_credential_revision=service_credential_revision)
    attempt = task.attempt
    machine_identity = task.sandbox_record.get('machine_identity') or {}
    service_account_id = machine_identity.get('account_id')
    service_credential_revision = machine_identity.get('credential_revision')
    try:
        docx_warm = None
        if (task.parser == 'docx' and version.source_upload_id
                and version.status == DocumentVersion.Status.PROCESSING
                and settings.MCP_RAG_MINERU_LOCAL_API_URL and workspace_workflows_enabled()):
            from .docx_warm import DocxWarm
            docx_warm = DocxWarm(version)
        result = _parse_file(version, task.config_snapshot.get('actual_parser') or task.parser,
                             task_id=task.pk, attempt=attempt, limits=task.resource_limits,
                             config=task.config_snapshot, service_account_id=service_account_id,
                             service_credential_revision=service_credential_revision,
                             **({'docx_warm': docx_warm} if docx_warm else {}))
        chunks, flags = result[:2]
        from reviews.models import EvidenceFeedback
        if EvidenceFeedback.objects.filter(reprocess_task_id=task_id).exists():
            flags = [*flags, 'feedback_reprocess_requires_review']
        processing_record = result[2] if len(result) > 2 else {}
        if sum(len(chunk.text.encode('utf-8')) for chunk in chunks) > settings.MCP_RAG_PARSE_OUTPUT_BYTES:
            raise ValueError('parse_output_limit')
        with transaction.atomic():
            _lock_parse_source_scope(task_id)
            task = (ParseTask.objects.select_for_update()
                    .select_related('version').get(pk=task_id))
            if _ordinary_parse_lifecycle_retained(task):
                raise ValueError('Task requires its retained execution lifecycle')
            version = DocumentVersion.objects.select_for_update().get(pk=task.version_id)
            _require_latest_task(task)
            if task.status != ParseTask.Status.PROCESSING or task.attempt != attempt:
                raise ValueError('Task was cancelled')
            if version.status == DocumentVersion.Status.WITHDRAWN:
                raise ValueError('Withdrawn versions cannot be parsed')
            _require_source_admission(version)
            _require_parser_service_account(
                service_account_id, service_credential_revision, for_update=True)
            if not _source_actor_allowed(version, task):
                raise ValueError('source_actor_not_authorized')
            if task.config_snapshot.get('actual_parser') == 'mineru' or processing_record.get('cloud_processing'):
                from .mineru_jobs import complete_job, result_replay_job
                from .models import MineruJob
                from reviews.models import EgressPolicy
                EgressPolicy.objects.select_for_update().get(provider='mineru')
                if task.reused_mineru_job_id is not None:
                    conversion = processing_record.get('doc_conversion')
                    conversion_options = {'legacy_doc_conversion': conversion} if conversion else {}
                    job = result_replay_job(task_id, attempt,
                        processing_record.get('submitted_page_count', processing_record.get('page_count')),
                        **conversion_options)
                    if processing_record.get('cloud_processing', {}).get('job_id') != job.pk:
                        raise ValueError('mineru_job_stale')
                else:
                    job = MineruJob.objects.get(task_id=task_id)
                    complete_job(job.pk, expected_attempt=attempt)
            artifact, _ = ParseArtifact.objects.update_or_create(
                task=task,
                defaults={
                    'source_sha256': version.sha256,
                    'parser_version': processing_record.get(
                        'parser_version', f'{task.parser}-v1'),
                    'render_version': processing_record.get('render_version', ''),
                    'quality_status': (ParseArtifact.QualityStatus.REVIEW
                                       if flags else ParseArtifact.QualityStatus.READY),
                    'quality_flags': flags,
                    'processing_record': processing_record,
                    'reviewed_by': None, 'reviewed_at': None, 'review_notes': '',
                },
            )
            rows = persist_chunks(chunks, parser_version=artifact.parser_version,
                                  parse_artifact=artifact)
            # A reparse is staged until its artifact is published; the active
            # index must continue seeing only the previously published chunks.
            if ContentChunk.objects.filter(
                    version=version, parse_artifact__isnull=False,
                    is_current=True).exclude(parse_artifact=artifact).exists():
                ContentChunk.objects.filter(parse_artifact=artifact).update(is_current=False)
            elif docx_warm is not None:
                docx_warm.seed(rows, version)
            quota = _settle_parse_quota(task, version)
            task.status = ParseTask.Status.REVIEW if flags else ParseTask.Status.DONE
            task.error_code = ''
            task.sandbox_status = ParseTask.SandboxStatus.COMPLETED
            task.sandbox_record = {
                **sandbox_record(task.parser, status='completed'),
                'child_process': processing_record.get('execution_boundary', {}).get('child_process') is True,
                'machine_identity': machine_identity or None,
                'attempt': attempt,
                'completed_at': timezone.now().isoformat(),
                'quality_flags': list(flags),
                'cloud_processing': processing_record.get('cloud_processing'),
            }
            if quota is not None:
                task.sandbox_record['quota'] = quota
            task.completed_at = timezone.now()
            task.save(update_fields=[
                'status', 'error_code', 'sandbox_status', 'sandbox_record',
                'completed_at', 'updated_at'])
            if version.status != DocumentVersion.Status.SEARCHABLE:
                version.status = DocumentVersion.Status.REVIEW
                version.save(update_fields=['status'])
            # Embed now, in the worker; a workspace upload then publishes itself.
            from .auto_publication import after_parse, record_publication
            record_publication(artifact, task)
            artifact_id, parsed_task_id = artifact.pk, task_id
            transaction.on_commit(lambda: after_parse(artifact_id, parsed_task_id))
    except Exception as error:
        return _fail_parse(task_id, error, attempt)
    return ParseTask.objects.get(pk=task_id)


def recover_stale_parses(stale_seconds=3600, limit=100):
    """Record stale work; running reservations wait for the original worker."""
    if (type(stale_seconds) is not int or not 60 <= stale_seconds <= 86400
            or type(limit) is not int or not 1 <= limit <= 1000):
        raise ValueError('Invalid parse recovery bounds')
    from operations.recovery_gate import recovery_locked
    if recovery_locked():
        return 0
    cutoff = timezone.now() - timedelta(seconds=stale_seconds)
    recovered = 0
    task_ids = list(ParseTask.objects.filter(
        status=ParseTask.Status.PROCESSING, started_at__lte=cutoff
    ).exclude(sandbox_record__has_any_keys=_RETAINED_PARSE_KEYS
    ).order_by('pk').values_list('pk', flat=True)[:limit])
    for task_id in task_ids:
        with transaction.atomic():
            _lock_parse_source_scope(task_id)
            if recovery_locked():
                break
            task = ParseTask.objects.select_for_update().filter(
                pk=task_id, status=ParseTask.Status.PROCESSING,
                started_at__lte=cutoff).first()
            if task is None or _ordinary_parse_lifecycle_retained(task):
                continue
            version = DocumentVersion.objects.select_for_update().get(pk=task.version_id)
            running = task.sandbox_status == ParseTask.SandboxStatus.RUNNING
            quota = None if running else _release_parse_quota(task)
            task.status = ParseTask.Status.FAILED
            task.error_code = 'worker_timeout'
            if not running:
                task.sandbox_status = ParseTask.SandboxStatus.TIMED_OUT
                task.sandbox_record = {
                    **sandbox_record(task.parser, status='timed_out',
                                     error_code='worker_timeout'),
                    'completed_at': timezone.now().isoformat(),
                }
                if quota is not None:
                    task.sandbox_record['quota'] = quota
            task.completed_at = timezone.now()
            task.save(update_fields=[
                'status', 'error_code', 'sandbox_status', 'sandbox_record',
                'completed_at', 'updated_at'])
            if version.status == DocumentVersion.Status.PROCESSING:
                version.status = DocumentVersion.Status.FAILED
                version.save(update_fields=['status'])
            recovered += 1
    return recovered


_LOCAL_PARSE_RETRY_CODES = frozenset({
    'mineru_local_unavailable', 'mineru_timeout', 'mineru_network_error',
    'mineru_queue_full', 'mineru_rate_limited', 'mineru_upload_incomplete',
})


def _local_retry_receipts_valid(job):
    """A previous part's receipt cannot prove that a later POST was accepted."""
    from .mineru_local_client import LOCAL_RECEIPT

    refused = job.error_code == 'mineru_local_unavailable'
    if not isinstance(job.parts, list):
        return False
    if not job.parts:
        return not job.batch_id if refused else bool(LOCAL_RECEIPT.fullmatch(job.batch_id))
    # The second slot can finish before the first slot even has a receipt.
    # Check each part independently, including holes left by explicit refusal.
    ready = False
    receipts = set()
    for part in job.parts:
        if not isinstance(part, dict):
            return False
        receipt = part.get('batch_id')
        state = part.get('state')
        if state == 'ready' and receipt == '':
            ready = True
        elif (state not in ('submitted', 'done') or not isinstance(receipt, str)
              or not LOCAL_RECEIPT.fullmatch(receipt) or receipt in receipts):
            return False
        else:
            receipts.add(receipt)
    if not (job.batch_id in receipts or not receipts and not job.batch_id):
        return False
    return ready if refused else bool(job.batch_id)


def _transient_parse_retry_allowed(task, version):
    """Recheck the failed attempt under lock before reserving a retry."""
    from . import mineru_jobs
    from .models import MineruJob

    if _parse_quota_is_configured() or not settings.LOCAL_MODE:
        if _bound_parse_quota(task).state != QuotaReservation.State.RELEASED:
            return False
    job = (MineruJob.objects.select_for_update(of=('self',)).select_related('policy__approved_by')
           .filter(task=task).first())
    if task.error_code == 'disk_space_busy':
        return job is None
    if (not settings.MCP_RAG_MINERU_LOCAL_API_URL or job is None or job.status != MineruJob.Status.FAILED
            or job.attempt != task.attempt or job.error_code != task.error_code
            or not _local_retry_receipts_valid(job)):
        return False
    library = version.document.knowledge_base
    mineru_jobs._require_policy(job.policy, library)
    mineru_jobs._require_binding(job, task, job.policy, library)
    if job.batch_id:
        mineru_jobs._require_ocr_quota(job, lock=True)
    elif mineru_jobs._ocr_quota_is_configured() or not settings.LOCAL_MODE:
        reservation = mineru_jobs._ocr_reservation(job, lock=True)
        if reservation is None or reservation.state != QuotaReservation.State.RELEASED:
            return False
    return True


def requeue_lost_parses(limit=100):
    """Recover worker loss and verified transient failures in the original generation."""
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError('Invalid parse recovery bounds')
    from operations.recovery_gate import recovery_locked
    if recovery_locked():
        return 0
    now = timezone.now()
    # Narrow by local receipt or definite refusal before the bounded scan.
    transient = Q(error_code='disk_space_busy', mineru_job__isnull=True)
    if settings.MCP_RAG_MINERU_LOCAL_API_URL:
        transient |= (Q(error_code__in=_LOCAL_PARSE_RETRY_CODES)
                      & (Q(mineru_job__batch_id__startswith='localv1_')
                         | Q(error_code='mineru_local_unavailable', mineru_job__batch_id='')))
    transient &= Q(attempt__gte=1, sandbox_status=ParseTask.SandboxStatus.FAILED,
                   reused_mineru_job__isnull=True, parseartifact__isnull=True)
    eligible = _ordinary_parse_candidates().filter(
        Q(error_code='worker_timeout') | transient,
        status=ParseTask.Status.FAILED, attempt__lt=3).filter(
        Q(attempt__lt=2, completed_at__lte=now - timedelta(seconds=30))
        | Q(attempt__gte=2, completed_at__lte=now - timedelta(seconds=120)))
    task_ids = list(eligible.order_by('completed_at', 'pk').values_list('pk', flat=True)[:limit])
    requeued = 0
    for task_id in task_ids:
        with transaction.atomic():
            _lock_parse_source_scope(task_id)
            if recovery_locked():
                break
            task = eligible.select_for_update(of=('self',)).filter(pk=task_id).first()
            if task is None or _ordinary_parse_lifecycle_retained(task):
                continue
            version = DocumentVersion.objects.select_for_update().get(pk=task.version_id)
            try:
                _require_latest_task(task)
                _require_source_admission(version)
                _require_parser_service_account(for_update=True)
            except ValueError:
                continue
            if version.status == DocumentVersion.Status.WITHDRAWN or not _source_actor_allowed(version, task):
                continue
            if task.error_code != 'worker_timeout':
                try:
                    if not _transient_parse_retry_allowed(task, version):
                        continue
                except ValueError:
                    continue
            current_quota = _quota_record(task)
            retry_key = None
            if current_quota is not None and current_quota.get('state') == 'released':
                retry_key = f'{_quota_key(task)}:retry:{task.attempt + 1}'
            try:
                quota = _reserve_parse_quota(task, version,
                                              idempotency_key=retry_key)
            except QuotaError:
                continue
            if quota is None:
                quota = {
                    'state': 'legacy_local_bypass',
                    'metric': QuotaBucket.Metric.ORIGINAL_BYTES,
                    'amount': int(version.size),
                    'scope_keys': _parse_quota_keys(version),
                    'source_version_id': version.pk,
                    'generation': task.generation,
                }
            task.status = ParseTask.Status.QUEUED
            task.error_code = ''
            task.sandbox_status = ParseTask.SandboxStatus.QUEUED
            task.started_at = None
            task.completed_at = None
            task.sandbox_record = {**(task.sandbox_record or {}), 'quota': quota}
            task.save(update_fields=['status', 'error_code', 'sandbox_status',
                                     'started_at', 'completed_at', 'sandbox_record',
                                     'updated_at'])
            if version.status == DocumentVersion.Status.FAILED:
                version.status = DocumentVersion.Status.RECEIVED
                version.save(update_fields=['status'])
            requeued += 1
    return requeued


def _authorized_task(user, task_id, actions=('review', 'manage'), *,
                     for_update=True, allow_owner=True):
    tasks = ParseTask.objects.select_related('version__document')
    if for_update:
        if not tasks.filter(pk=task_id).exists():
            raise PermissionError('Task not found')
        _lock_parse_source_scope(task_id, actor_id=getattr(user, 'pk', None))
        tasks = tasks.select_for_update()
    task = tasks.filter(pk=task_id).first()
    if not task:
        raise PermissionError('Task not found')
    if not allow_owner and workflow_administrator(user) is None and (
            task.version.document.created_by_id == getattr(user, 'pk', None)
            or task.version.completed_uploads.filter(user_id=getattr(user, 'pk', None)).exists()):
        raise PermissionError('Task not found')
    if any(workflow_libraries(user, action).filter(
            pk=task.version.document.knowledge_base_id).exists() for action in actions):
        return task
    if (allow_owner
            and task.version.document.created_by_id == getattr(user, 'pk', None)
            and visible_to(user, 'upload').filter(
                pk=task.version.document.knowledge_base_id).exists()):
        return task
    raise PermissionError('Task not found')


@transaction.atomic
def cancel_parse(user, task_id):
    task = _authorized_task(user, task_id, ('review', 'manage'))
    if (task.status in {ParseTask.Status.DONE, ParseTask.Status.FAILED,
                       ParseTask.Status.CANCELLED} or task_completion_immutable(task)):
        raise ValueError('Task is terminal')
    if _ordinary_parse_lifecycle_retained(task):
        raise ValueError('Task requires its retained execution lifecycle')
    version = DocumentVersion.objects.select_for_update().get(pk=task.version_id)
    running = task.sandbox_status == ParseTask.SandboxStatus.RUNNING
    quota = None if running else _release_parse_quota(task)
    _authorized_task(user, task_id, ('review', 'manage'), for_update=False)
    task.status = ParseTask.Status.CANCELLED
    task.error_code = 'cancelled'
    if not running:
        task.sandbox_status = ParseTask.SandboxStatus.CANCELLED
        task.sandbox_record = sandbox_record(task.parser, status='cancelled',
                                             error_code='cancelled')
        if quota is not None:
            task.sandbox_record['quota'] = quota
    task.completed_at = timezone.now()
    task.save(update_fields=[
        'status', 'error_code', 'sandbox_status', 'sandbox_record',
        'completed_at', 'updated_at'])
    if version.status == DocumentVersion.Status.PROCESSING:
        version.status = DocumentVersion.Status.RECEIVED
        version.save(update_fields=['status'])
    return task


@transaction.atomic
def review_parse_artifact(user, task_id, *, approved, notes=''):
    if workspace_workflows_enabled() and workflow_administrator(user) is None:
        raise PermissionError('Task not found')
    if (getattr(settings, 'MCP_RAG_DOCUMENT_RLS_ENABLED', False)
            or getattr(settings, 'MCP_RAG_NATIVE_TEXT_EXECUTION_DATABASE_BINDING', None) is not None):
        from .artifact_review import review_protected_artifact
        return review_protected_artifact(user, task_id, approved=approved, notes=notes)
    task = _authorized_task(user, task_id, ('review',), allow_owner=False)
    if type(approved) is not bool or not isinstance(notes, str) or len(notes) > 500:
        raise ValueError('Invalid parse review')
    artifact = ParseArtifact.objects.select_for_update().filter(task=task).first()
    if (artifact is None or task.version.status not in {
            DocumentVersion.Status.REVIEW, DocumentVersion.Status.SEARCHABLE}
            or (task.version.status == DocumentVersion.Status.SEARCHABLE
                and ContentChunk.objects.filter(parse_artifact=artifact, is_current=True).exists())
            or task.status not in {ParseTask.Status.REVIEW, ParseTask.Status.DONE}):
        raise ValueError('Parse artifact is not reviewable')
    _authorized_task(user, task_id, ('review',), for_update=False, allow_owner=False)
    artifact.quality_status = (ParseArtifact.QualityStatus.APPROVED
                               if approved else ParseArtifact.QualityStatus.REJECTED)
    artifact.reviewed_by = user
    artifact.reviewed_at = timezone.now()
    artifact.review_notes = notes
    artifact.save(update_fields=[
        'quality_status', 'reviewed_by', 'reviewed_at', 'review_notes'])
    return artifact


def publish_parsed_version(user, task_id, *, publication_guard=None, index_progress=None, index_deadline=None):
    """Persist the real embedding attempt before entering its publication work."""
    if workspace_workflows_enabled() and workflow_administrator(user) is None:
        raise PermissionError('Task not found')
    if (getattr(settings, 'MCP_RAG_DOCUMENT_RLS_ENABLED', False)
            or getattr(settings, 'MCP_RAG_NATIVE_TEXT_EXECUTION_DATABASE_BINDING', None) is not None):
        # The protected path retains its original database-role admission.
        from model_gateway.dependencies import embedding_write_snapshot
        if embedding_write_snapshot().get('selection_mode') == 'embedding_write':
            raise ValueError('protected_index_transition_unavailable')
        return _publish_parsed_version(user, task_id, publication_guard=publication_guard)
    task = _authorized_task(user, task_id, ('review',), for_update=False, allow_owner=False)
    artifact = ParseArtifact.objects.filter(task=task).first()
    if (artifact_execution_accepted(artifact) and task.version.status != DocumentVersion.Status.SEARCHABLE
            and _source_actor_allowed(task.version, task)):
        from model_gateway.dependencies import embedding_write_snapshot
        from documents.model_dependencies import bind_upload_model_dependency
        snapshot = embedding_write_snapshot()
        upload_id = task.version.completed_uploads.order_by('pk').values_list('pk', flat=True).first()
        if upload_id and not snapshot.get('disabled'):
            bind_upload_model_dependency(upload_id, 'embedding', snapshot)
    return _publish_parsed_version(user, task_id, publication_guard=publication_guard,
                                   index_progress=index_progress, index_deadline=index_deadline)


@transaction.atomic
def _publish_parsed_version(user, task_id, *, publication_guard=None, index_progress=None, index_deadline=None):
    if publication_guard is not None:
        publication_guard()
    if workspace_workflows_enabled() and workflow_administrator(user) is None:
        raise PermissionError('Task not found')
    if (getattr(settings, 'MCP_RAG_DOCUMENT_RLS_ENABLED', False)
            or getattr(settings, 'MCP_RAG_NATIVE_TEXT_EXECUTION_DATABASE_BINDING', None) is not None):
        from .artifact_publication import publish_protected_artifact
        version = publish_protected_artifact(user, task_id)
        if publication_guard is not None:
            publication_guard()
        return version
    from operations.resource_pressure import require_resource_capacity
    from identity.models import IdentityState
    from knowledge_bases.models import KnowledgeBase
    from retrieval.services import publish_artifact_index
    from retrieval.models import IndexGeneration
    library_id = ParseTask.objects.filter(pk=task_id).values_list(
        'version__document__knowledge_base_id', flat=True).first()
    if not library_id or not workflow_libraries(user, 'review').filter(pk=library_id).exists():
        raise PermissionError('Task not found')
    _lock_parse_source_scope(task_id, actor_id=user.pk)
    KnowledgeBase.objects.select_for_update().get(pk=library_id)
    publisher_identity, _ = IdentityState.objects.get_or_create(user_id=user.pk)
    publisher_revision = publisher_identity.revision
    task = _authorized_task(user, task_id, ('review',), allow_owner=False)
    def require_publication_scope():
        if publication_guard is not None:
            publication_guard()
        require_resource_capacity('publish')
        from operations.authorization_gate import require_authorization_anchor
        require_authorization_anchor('knowledge_base', library_id)
        if (not IdentityState.objects.filter(user_id=user.pk, revision=publisher_revision,
                user__is_active=True).exists()
                or not workflow_libraries(user, 'review').filter(pk=library_id).exists()):
            raise PermissionError('Task not found')
        if not _source_actor_allowed(task.version, task):
            raise ValueError('source_actor_not_authorized')
        from documents.model_dependencies import require_upload_models
        from knowledge_bases.services import Conflict
        upload = task.version.completed_uploads.order_by('pk').first()
        if upload is not None:
            try:
                require_upload_models(upload, allow_published=False)
            except Conflict:
                raise ValueError('model_changed') from None
    artifact = ParseArtifact.objects.select_for_update().filter(task=task).first()
    _require_source_admission(task.version)
    require_publication_scope()
    if not _source_actor_allowed(task.version, task):
        raise ValueError('source_actor_not_authorized')
    if not artifact_execution_accepted(artifact):
        raise ValueError('Parse quality review is not complete')
    # A page routed to OCR/visual review or a failed page means this parse
    # generation is incomplete.  Manual approval may acknowledge the quality
    # findings, but it cannot turn a partial artifact into a searchable whole;
    # publish only after every required page has a completed route.
    processing_record = artifact.processing_record
    if isinstance(processing_record, dict) and processing_record.get('incomplete_pages'):
        raise ValueError('Parse quality review is not complete')
    version = DocumentVersion.objects.select_for_update().get(pk=task.version_id)
    _require_latest_task(task)
    if version.status == DocumentVersion.Status.WITHDRAWN:
        raise ValueError('Withdrawn versions cannot be published')
    if artifact.source_sha256 != version.sha256:
        raise ValueError('Source integrity failure')
    try:
        verify_private_object(version.object_key, version.sha256,
                              expected_size=version.size, max_bytes=settings.MCP_RAG_MAX_UPLOAD_BYTES)
    except ObjectVerificationError:
        raise ValueError('Source integrity failure') from None
    if version.status == DocumentVersion.Status.SEARCHABLE and IndexGeneration.objects.filter(
            knowledge_base_id=library_id, status=IndexGeneration.Status.ACTIVE,
            entries__chunk__parse_artifact=artifact).exists():
        return version
    if not ContentChunk.objects.filter(version=version, parse_artifact=artifact).exists():
        raise ValueError('No parsed evidence to publish')
    active = IndexGeneration.objects.filter(
        knowledge_base_id=library_id, status=IndexGeneration.Status.ACTIVE,
        write_active=True).first()
    if active and ((not active.embedding_configuration and active.embedding_version not in {'local-hash-v1', 'lexical-only-v1'})
                   or active.context_version != 'deterministic-v1'
                   or active.reranker_version or active.context_template_version):
        raise ValueError('Configured index pipeline is required')
    version.status = DocumentVersion.Status.SEARCHABLE
    version.save(update_fields=['status'])
    # Switch the projection inside this transaction before building. Failure
    # rolls back both the current flags and the active index generation.
    ContentChunk.objects.filter(version=version).exclude(parse_artifact=artifact).update(is_current=False)
    ContentChunk.objects.filter(parse_artifact=artifact).update(is_current=True)
    publish_artifact_index(version, artifact.pk,
        deadline=time.monotonic() + 120 if index_deadline is None else index_deadline,
        execution_guard=require_publication_scope, raise_on_failure=publication_guard is not None,
        index_progress=index_progress)
    if task.status == ParseTask.Status.REVIEW and not task_completion_immutable(task):
        task.status = ParseTask.Status.DONE
        task.save(update_fields=['status', 'updated_at'])
    return version


@transaction.atomic
def retry_parse(task_id, user):
    task = _authorized_task(user, task_id, ('review', 'manage'))
    if (_ordinary_parse_lifecycle_retained(task)
            or task.sandbox_status == ParseTask.SandboxStatus.RUNNING):
        raise ValueError('Task requires its retained execution lifecycle')
    version = DocumentVersion.objects.select_for_update().get(pk=task.version_id)
    _require_latest_task(task)
    if version.status == DocumentVersion.Status.WITHDRAWN:
        raise ValueError('Withdrawn versions cannot be parsed')
    # A PDF with an OCR/visual/page failure is deliberately stored as REVIEW,
    # because the source and the successfully parsed pages remain useful.  It
    # still cannot be published while ``incomplete_pages`` is present.  Retry
    # that task by staging a new immutable parse generation; mutating the old
    # task would overwrite its evidence artifact and make the review history
    # impossible to audit.  The retry is restricted to reviewers/managers so
    # an uploader cannot turn a quality finding into an unreviewed publication
    # path.
    from .models import MineruJob
    from .mineru_client import is_local_mineru_receipt
    from .mineru_jobs import _unsubmitted_config_failure, _utc_day, _ocr_quota_is_configured, _ocr_reservation
    expired_job = (MineruJob.objects.select_for_update().filter(task=task).first()
                   if task.status == ParseTask.Status.FAILED else None)
    expired_unsubmitted_restart = bool(expired_job
        and _unsubmitted_config_failure(expired_job)
        and type(expired_job.parts) is list and expired_job.parts == []
        and expired_job.reserved_on < _utc_day()
        and task.parser == 'pdf' and isinstance(task.config_snapshot, dict)
        and task.config_snapshot.get('parser_engine') == 'mineru'
        and task.config_snapshot.get('actual_parser') == 'mineru'
        and expired_job.source_sha256 == version.sha256
        and expired_job.config_digest == task.config_digest
        and expired_job.source_actor_id == task.source_actor_id
        and expired_job.source_identity_revision == task.source_identity_revision
        and expired_job.knowledge_base_id == version.document.knowledge_base_id
        and 0 < expired_job.initial_attempt <= expired_job.attempt <= task.attempt)
    page_limited_job = (MineruJob.objects.select_for_update().filter(task=task,
        status=MineruJob.Status.FAILED, error_code='mineru_page_limit').first()
        if task.status == ParseTask.Status.FAILED and task.error_code == 'mineru_page_limit' else None)
    page_limit_restart = bool(page_limited_job and page_limited_job.batch_id
        and page_limited_job.source_sha256 == version.sha256
        and page_limited_job.config_digest == task.config_digest
        and page_limited_job.source_actor_id == task.source_actor_id
        and page_limited_job.source_identity_revision == task.source_identity_revision
        and isinstance(page_limited_job.parts, list) and 1 <= len(page_limited_job.parts) <= 5
        and all(isinstance(part, dict) for part in page_limited_job.parts)
        and page_limited_job.parts[0].get('batch_id') == page_limited_job.batch_id
        and page_limited_job.parts[0].get('state') == 'submitted'
        and type(page_limited_job.parts[0].get('page_count')) is int
        and 200 < page_limited_job.parts[0]['page_count'] <= 600
        and all(part.get('state') == 'ready' and not part.get('batch_id')
                for part in page_limited_job.parts[1:]))
    # The local Tasks API has in-memory task identifiers. A fresh generation
    # keeps the lost receipt and accounting intact instead of reusing its ID.
    retry_receipt = expired_job
    if (retry_receipt is None and task.status == ParseTask.Status.FAILED
            and task.error_code in {'mineru_transport_mismatch', 'mineru_local_task_lost'}
            and task.reused_mineru_job_id):
        retry_receipt = MineruJob.objects.select_for_update(of=('self',)).select_related('task').filter(
            pk=task.reused_mineru_job_id, status=MineruJob.Status.SUCCEEDED,
            task__version_id=version.pk, task__generation__lt=task.generation).first()
    retired_receipt_restart = bool(settings.MCP_RAG_MINERU_LOCAL_API_URL
        and retry_receipt and retry_receipt.batch_id
        and (retry_receipt is not expired_job or retry_receipt.status == MineruJob.Status.FAILED)
        and retry_receipt.source_sha256 == version.sha256
        and retry_receipt.config_digest == task.config_digest
        and retry_receipt.source_actor_id == task.source_actor_id
        and retry_receipt.source_identity_revision == task.source_identity_revision
        and retry_receipt.knowledge_base_id == version.document.knowledge_base_id
        and (not is_local_mineru_receipt(retry_receipt.batch_id)
             or task.error_code == 'mineru_local_task_lost'))
    failed_restart = page_limit_restart or expired_unsubmitted_restart or retired_receipt_restart
    if task.status == ParseTask.Status.REVIEW or failed_restart:
        _authorized_task(user, task_id, ('review',), allow_owner=False)
        artifact = ParseArtifact.objects.select_for_update().filter(task=task).first()
        record = artifact.processing_record if artifact is not None else None
        incomplete = record.get('incomplete_pages') if isinstance(record, dict) else None
        if ((not failed_restart and (artifact is None or not isinstance(incomplete, list)
                                        or not incomplete or version.status not in {
                                            DocumentVersion.Status.REVIEW, DocumentVersion.Status.SEARCHABLE}))
                or failed_restart and (artifact is not None or version.status != DocumentVersion.Status.FAILED)
                or not workflow_libraries(user, 'review').filter(
                    pk=version.document.knowledge_base_id).exists()):
            raise ValueError('Only incomplete review tasks can be retried')
        parser = task.parser
        if parser.startswith('legacy-') or parser not in _PARSERS.values():
            raise ValueError('Parser cannot be retried')
        identity_snapshot = _source_identity_snapshot(version)
        if failed_restart:
            _require_source_admission(version)
            if not _source_actor_allowed(version, task):
                raise ValueError('source_actor_not_authorized')
        if expired_unsubmitted_restart:
            # Old-day capacity is immutable. Only fully released, exactly bound
            # local-preparation failures can use the existing new-generation path.
            original_quota = _bound_parse_quota(task)
            if (original_quota.state != QuotaReservation.State.RELEASED
                    or original_quota.actual_amount != 0):
                raise ValueError('quota_unavailable')
            if _ocr_quota_is_configured() or not settings.LOCAL_MODE:
                page_quota = _ocr_reservation(expired_job, lock=True)
                if (page_quota is None or page_quota.state != QuotaReservation.State.RELEASED
                        or page_quota.actual_amount != 0):
                    raise ValueError('mineru_quota_unavailable')
        long_scan_retry = bool(isinstance(record, dict) and any(
            type(page.get('height')) in (int,float) and type(page.get('width')) in (int,float)
            and page['height'] > 3 * page['width'] for page in record.get('pages', []) if isinstance(page, dict)))
        replay_job = (None if failed_restart or long_scan_retry else
            MineruJob.objects.filter(task=task, status=MineruJob.Status.SUCCEEDED).first())
        if (replay_job and is_local_mineru_receipt(replay_job.batch_id)
                != bool(settings.MCP_RAG_MINERU_LOCAL_API_URL)):
            replay_job = None
        next_task = ParseTask.objects.create(
            **identity_snapshot,
            version=version,
            parser=parser,
            generation=task.generation + 1,
            status=ParseTask.Status.QUEUED,
            config_snapshot=dict(task.config_snapshot or {}),
            config_version=task.config_version,
            config_revision=task.config_revision,
            config_digest=task.config_digest,
            requested_overrides=dict(task.requested_overrides or {}),
            resource_limits=dict(task.resource_limits or {}),
            reused_mineru_job=replay_job,
            sandbox_record=sandbox_record(parser),
        )
        try:
            quota = _reserve_parse_quota(next_task, version)
        except QuotaError as error:
            next_task.status = ParseTask.Status.FAILED
            next_task.error_code = ('quota_unavailable'
                                    if str(error) == 'quota_unavailable'
                                    else 'quota_exceeded')
            next_task.sandbox_status = ParseTask.SandboxStatus.FAILED
            next_task.sandbox_record = {
                **sandbox_record(parser, status='failed',
                                 error_code=next_task.error_code),
                'quota': {
                    'state': 'unavailable',
                    'metric': QuotaBucket.Metric.ORIGINAL_BYTES,
                    'amount': int(version.size),
                    'scope_keys': _parse_quota_keys(version),
                    'source_version_id': version.pk,
                    'generation': next_task.generation,
                },
            }
            next_task.completed_at = timezone.now()
            next_task.save(update_fields=[
                'status', 'error_code', 'sandbox_status', 'sandbox_record',
                'completed_at', 'updated_at'])
            raise ValueError(next_task.error_code) from error
        if quota is None:
            quota = {
                'state': 'legacy_local_bypass',
                'metric': QuotaBucket.Metric.ORIGINAL_BYTES,
                'amount': int(version.size),
                'scope_keys': _parse_quota_keys(version),
                'source_version_id': version.pk,
                'generation': next_task.generation,
            }
        next_task.sandbox_record = {**next_task.sandbox_record, 'quota': quota}
        _authorized_task(user, task_id, ('review',), for_update=False, allow_owner=False)
        next_task.save(update_fields=['sandbox_record', 'updated_at'])
        return next_task
    if task.status != ParseTask.Status.FAILED:
        raise ValueError('Only failed or incomplete review tasks can be retried')
    _require_source_admission(version)
    if not _source_actor_allowed(version, task):
        raise ValueError('source_actor_not_authorized')
    quota = _quota_record(task)
    if quota is None or quota.get('state') in {'unavailable', 'released'}:
        retry_key = None
        if quota is not None and quota.get('state') == 'released':
            retry_key = f'{_quota_key(task)}:retry:{task.attempt + 1}'
        try:
            reservation = _reserve_parse_quota(task, version,
                                               idempotency_key=retry_key)
        except QuotaError as error:
            raise ValueError('quota_unavailable' if str(error) == 'quota_unavailable'
                             else 'quota_exceeded') from error
        quota = reservation
        if quota is None:
            quota = {
                'state': 'legacy_local_bypass',
                'metric': QuotaBucket.Metric.ORIGINAL_BYTES,
                'amount': int(version.size),
                'scope_keys': _parse_quota_keys(version),
                'source_version_id': version.pk,
                'generation': task.generation,
            }
    task.status = ParseTask.Status.QUEUED
    task.error_code = ''
    task.sandbox_status = ParseTask.SandboxStatus.QUEUED
    task.sandbox_record = {**sandbox_record(task.parser), 'quota': quota}
    _require_parse_quota(task, version)
    _authorized_task(user, task_id, ('review', 'manage'), for_update=False)
    task.started_at = None
    task.completed_at = None
    task.save(update_fields=[
        'status', 'error_code', 'sandbox_status', 'sandbox_record',
        'started_at', 'completed_at', 'updated_at'])
    if version.status != DocumentVersion.Status.SEARCHABLE:
        version.status = DocumentVersion.Status.RECEIVED
        version.save(update_fields=['status'])
    return task


def dispatch_document_event(event, worker_id):
    """投递一个已认领事件；所有副作用可由同一事件重放。"""
    # A worker name is reusable after restart.  Verify the claim nonce before
    # running any side effect; checking it only in ``complete_event`` would let
    # a stale event object re-route work before its late acknowledgement is
    # rejected.
    current = (DocumentEvent.objects.filter(
        pk=getattr(event, 'pk', None),
        status=DocumentEvent.Status.PROCESSING,
        worker_id=worker_id,
        claim_token=getattr(event, 'claim_token', ''),
    ).first())
    if current is None:
        raise ValueError('Outbox event is not owned by worker')
    event = current
    if event.payload.get('version_id') not in {None, event.version_id}:
        raise ValueError('Outbox payload does not match version')
    if event.event_type == 'document.version.received':
        if not DocumentVersion.objects.filter(pk=event.version_id, deletion_request__isnull=False).exists():
            route_parse(event.version_id,
                        overrides=event.payload.get('process_overrides'), event_replay=True)
    elif event.event_type == 'document.version.withdrawn':
        with transaction.atomic():
            for task in ParseTask.objects.select_for_update().filter(
                    version_id=event.version_id,
                    status__in=[ParseTask.Status.QUEUED, ParseTask.Status.PROCESSING],
                ).order_by('pk'):
                if _ordinary_parse_lifecycle_retained(task):
                    continue
                running = task.sandbox_status == ParseTask.SandboxStatus.RUNNING
                quota = None if running else _release_parse_quota(task)
                task.status = ParseTask.Status.CANCELLED
                task.error_code = 'withdrawn'
                task.completed_at = timezone.now()
                if not running:
                    task.sandbox_status = ParseTask.SandboxStatus.CANCELLED
                    task.sandbox_record = {
                        **sandbox_record(task.parser, status='cancelled',
                                         error_code='withdrawn'),
                    }
                    if quota is not None:
                        task.sandbox_record['quota'] = quota
                task.save(update_fields=['status', 'error_code', 'sandbox_status',
                                         'completed_at', 'sandbox_record', 'updated_at'])
    elif event.event_type == 'document_governance':
        from documents.governance import acknowledge_governance_event
        acknowledge_governance_event(event)
    elif event.event_type == 'document.version.delete_core':
        from documents.deletion import execute_core_deletion
        execute_core_deletion(event, worker_id)
    else:
        raise ValueError('Unknown document event')
    complete_event(event.pk, worker_id, event.claim_token)


def dispatch_document_events(worker_id, limit=100):
    """认领并处理一批事件，返回处理数量。"""
    events = claim_events(worker_id, limit)
    handled = 0
    for event in events:
        try:
            dispatch_document_event(event, worker_id)
        except Exception as error:
            try:
                fail_event(event.pk, worker_id, _failure_code(error), event.claim_token)
            except Exception:
                pass
        handled += 1
    return handled
