"""Read restored parse truth without claiming execution, delivery or recovery approval."""
import hashlib
import json
import math
import re
from time import monotonic
from uuid import UUID

from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.db.models import Q

from documents.models import Document, DocumentDeletion, DocumentEvent, DocumentVersion, UploadSession
from documents.verification import accepted_without_scan
from identity.models import IdentityState
from ingestion.models import ContentChunk, ParseArtifact, ParseSecurityCheck, ParseTask
from ingestion.publication import artifact_execution_accepted
from ingestion.process_config import PROCESS_CONFIG_SCHEMA_VERSION, parser_for_config, process_config_digest
from ingestion.services import _quota_key, _quota_metadata, _quota_record
from knowledge_bases.models import KnowledgeBase, Organization, Project
from knowledge_bases.recovery import recovery_operator
from knowledge_bases.services import Conflict
from .models import QuotaBucket, QuotaReservation
from .quota import _bucket_keys
from .recovery_execution import _offline, execution_observation, locked_execution
from .recovery_index_inventory import _Incomplete, _budget, _invalid_lineage, _inventory_visibility
from .recovery_replay import _source


RECEIVED_BINDING_COLUMNS = frozenset((
    'initial_parse_task_id', 'initial_parse_source_sha256',
    'initial_parse_config_digest', 'initial_parse_binding_sha256',
))


def _received_binding_schema(deadline):
    _budget(deadline)
    fields = {field.attname: field for field in DocumentEvent._meta.concrete_fields}
    present = RECEIVED_BINDING_COLUMNS.intersection(fields)
    with connection.cursor() as cursor:
        cursor.execute("""SELECT attname,atttypid,atttypmod,attnotnull,attgenerated,attidentity
            FROM pg_catalog.pg_attribute WHERE attrelid=pg_catalog.to_regclass(%s)
                AND attnum>0 AND NOT attisdropped AND attname=ANY(%s)""",
            ['public.documents_documentevent', sorted(RECEIVED_BINDING_COLUMNS)])
        columns = cursor.fetchall()
    _budget(deadline)
    expected = {(name, 20 if name == 'initial_parse_task_id' else 1043,
        -1 if name == 'initial_parse_task_id' else 68, False, '', '') for name in present}
    if len(columns) != len(expected) or set(columns) != expected:
        raise _Incomplete('initial_received_binding_schema_unverified')
    if not present:
        return False
    if present != RECEIVED_BINDING_COLUMNS:
        raise _Incomplete('initial_received_binding_schema_incomplete')
    relation = fields['initial_parse_task_id']
    if (not relation.is_relation or relation.related_model is not ParseTask
            or relation.name != 'initial_parse_task' or not relation.null
            or any(fields[name].get_internal_type() != 'CharField' or fields[name].max_length != 64
                or not fields[name].null for name in RECEIVED_BINDING_COLUMNS - {'initial_parse_task_id'})):
        raise _Incomplete('initial_received_binding_schema_unverified')
    return True


def _native_upload_schema(deadline):
    _budget(deadline)
    field = next((field for field in UploadSession._meta.concrete_fields
        if field.attname == 'completion_source_version'), None)
    with connection.cursor() as cursor:
        cursor.execute("""SELECT a.atttypid,a.atttypmod,a.attcollation,a.attnotnull,
                a.attgenerated,a.attidentity,d.adbin IS NOT NULL
            FROM pg_catalog.pg_attribute a LEFT JOIN pg_catalog.pg_attrdef d
                ON d.adrelid=a.attrelid AND d.adnum=a.attnum
            WHERE a.attrelid=pg_catalog.to_regclass(%s) AND a.attnum>0
                AND NOT a.attisdropped AND a.attname='completion_source_version'""",
            ['public.documents_uploadsession'])
        columns = cursor.fetchall()
    _budget(deadline)
    if field is None and not columns:
        return False
    if (field is None or field.name != 'completion_source_version'
            or field.get_internal_type() != 'CharField' or field.max_length != 64 or not field.null
            or columns != [(1043, 68, 100, False, '', '', False)]):
        raise _Incomplete('native_upload_source_schema_unverified')
    return True


def _parse_source(version):
    deletion = getattr(version, 'deletion_request', None)
    library = version.document.knowledge_base
    return {'identity': _source(version), 'status': version.status,
        'scope': [library.project.organization_id, library.project_id, library.pk],
        'governance_revision': version.governance_revision,
        'deletion_status': deletion.status if deletion else None}


def _task_snapshot(library_id, max_rows, deadline):
    visibility = _inventory_visibility(deadline, models=(ParseTask, ParseArtifact,
        ContentChunk, DocumentEvent, ParseSecurityCheck, IdentityState, get_user_model(),
        QuotaReservation, QuotaBucket, DocumentVersion, Document, DocumentDeletion,
        KnowledgeBase, Project, Organization))
    tables, remaining = {}, max_rows
    binding_schema = _received_binding_schema(deadline)

    def collect(name, query):
        nonlocal remaining
        _budget(deadline)
        rows = list(query.order_by('pk')[:remaining + 1])
        _budget(deadline)
        if len(rows) > remaining:
            raise _Incomplete('row_limit')
        tables[name] = rows
        remaining -= len(rows)
        return rows

    source_related = ('document__knowledge_base__project__organization', 'deletion_request')
    event_scope = Q(version__document__knowledge_base_id=library_id)
    if binding_schema:
        event_scope |= Q(initial_parse_task__version__document__knowledge_base_id=library_id)
    events = collect('events', DocumentEvent.objects.filter(event_scope).distinct().select_related(
        *('version__' + path for path in source_related)))
    linked_ids = ({row.initial_parse_task_id for row in events if row.initial_parse_task_id is not None}
        if binding_schema else set())
    tasks = collect('tasks', ParseTask.objects.filter(Q(version__document__knowledge_base_id=library_id)
        | Q(parseartifact__chunks__version__document__knowledge_base_id=library_id)
        | Q(pk__in=linked_ids)).distinct().select_related(
            *('version__' + path for path in source_related)))
    native_tasks = [task for task in tasks if type(task.sandbox_record) is dict
        and 'native_execution' in task.sandbox_record
        and _parse_source(task.version)['deletion_status'] != 'core_purged']
    unscanned_uploads = Q(pk__in={task.version.source_upload_id for task in tasks
        if task.version.source_upload_id is not None}, security_status='not_performed')
    upload_scope = unscanned_uploads
    upload_visibility, upload_schema = [], None
    if native_tasks:
        upload_visibility = _inventory_visibility(deadline, models=(UploadSession,),
            unavailable_reason='native_upload_visibility_unverified')
        upload_schema = _native_upload_schema(deadline)
        upload_ids = set()
        for task in native_tasks:
            _budget(deadline)
            claim = task.sandbox_record['native_execution']
            raw = claim.get('upload_id') if type(claim) is dict else None
            try:
                parsed = UUID(raw) if type(raw) is str else None
                if parsed is not None and parsed.int and str(parsed) == raw:
                    upload_ids.add(parsed)
            except (ValueError, AttributeError):
                pass
        upload_scope |= Q(upload_id__in=upload_ids) | Q(completed_version_id__in={task.version_id for task in native_tasks})
    else:
        upload_visibility = _inventory_visibility(deadline, models=(UploadSession,),
            unavailable_reason='upload_visibility_unverified')
    collect('uploads', UploadSession.objects.filter(upload_scope))
    task_ids = {row.pk for row in tasks}
    collect('artifacts', ParseArtifact.objects.filter(Q(task__version__document__knowledge_base_id=library_id)
        | Q(chunks__version__document__knowledge_base_id=library_id)
        | Q(task_id__in=task_ids)).distinct().select_related(
            *('task__version__' + path for path in source_related)))
    collect('chunks', ContentChunk.objects.filter(Q(version__document__knowledge_base_id=library_id)
        | Q(parse_artifact__task__version__document__knowledge_base_id=library_id)
        | Q(parse_artifact__task_id__in=task_ids)).select_related(
        *('version__' + path for path in source_related)))
    collect('security_checks', ParseSecurityCheck.objects.filter(version_id__in={task.version_id for task in tasks}))
    collect('identities', IdentityState.objects.filter(user_id__in={task.source_actor_id for task in tasks}
        - {None}).select_related('user'))
    keys = set()
    for task in tasks:
        _budget(deadline)
        keys.add(_quota_key(task))
        record = _quota_record(task)
        if record and isinstance(record.get('idempotency_key'), str) and len(record['idempotency_key']) <= 200:
            keys.add(record['idempotency_key'])
    reservations = collect('reservations', QuotaReservation.objects.filter(idempotency_key__in=keys))
    bucket_ids = set()
    for reservation in reservations:
        _budget(deadline)
        if isinstance(reservation.bucket_ids, list):
            bucket_ids.update(value for value in reservation.bucket_ids if type(value) is int and 0 < value < 2**63)
    collect('buckets', QuotaBucket.objects.filter(pk__in=bucket_ids))
    payload = {name: [{field.attname: getattr(row, field.attname) for field in row._meta.concrete_fields}
        for row in rows] for name, rows in tables.items()}
    payload['visibility'] = visibility
    payload['initial_binding_schema'] = binding_schema
    payload['native_upload_visibility'] = upload_visibility
    payload['native_upload_source_schema'] = upload_schema
    payload['native_document_names'] = {str(task.version_id): task.version.document.name for task in native_tasks}
    payload['sources'] = {str(task.version_id): _parse_source(task.version) for task in tasks}
    payload['artifact_sources'] = {str(row.pk): _parse_source(row.task.version) for row in tables['artifacts']}
    payload['chunk_sources'] = {str(row.pk): _parse_source(row.version) for row in tables['chunks']}
    payload['event_sources'] = {str(row.pk): _parse_source(row.version) for row in tables['events']}
    payload['identity_activity'] = {str(row.user_id): row.user.is_active for row in tables['identities']}
    try:
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=True,
            separators=(',', ':'), default=str, allow_nan=False).encode()).hexdigest()
    except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        raise _Incomplete('task_snapshot_encoding_unverified') from None
    _budget(deadline)
    return {**tables, 'native_upload_source_schema': upload_schema, 'sha256': digest}


def _received_event_binding(event, tasks, linked_tasks, binding_schema):
    if not binding_schema:
        return 'unverified' if event.event_type == 'document.version.received' else None
    values = {name: getattr(event, name) for name in RECEIVED_BINDING_COLUMNS}
    if all(value is None for value in values.values()):
        return 'unverified' if event.event_type == 'document.version.received' else None
    if (event.event_type != 'document.version.received' or any(value is None for value in values.values())
            or type(event.initial_parse_task_id) is not int or not 0 < event.initial_parse_task_id < 2**63
            or any(type(values[name]) is not str or re.fullmatch(r'[0-9a-f]{64}', values[name]) is None
                for name in RECEIVED_BINDING_COLUMNS - {'initial_parse_task_id'})):
        return 'mismatch'
    task = tasks.get(event.initial_parse_task_id)
    if (task is None or task.pk in linked_tasks or task.version_id != event.version_id
            or task.generation != 1 or task.parser != 'text'
            or task.config_version != PROCESS_CONFIG_SCHEMA_VERSION
            or event.initial_parse_source_sha256 != event.version.sha256
            or event.initial_parse_config_digest != task.config_digest
            or task.created_at < event.created_at):
        return 'mismatch'
    linked_tasks.add(task.pk)
    try:
        from ingestion.received_parse_link_codec import (
            RECEIVED_PARSE_BINDING_VERSION, received_parse_binding_sha256,
        )
    except ImportError:
        raise _Incomplete('initial_received_binding_codec_unavailable') from None
    try:
        digest = received_parse_binding_sha256({'schema_version': RECEIVED_PARSE_BINDING_VERSION,
            'event_id': event.pk, 'task_id': task.pk, 'version_id': event.version_id,
            'source_sha256': event.version.sha256, 'config_digest': task.config_digest})
    except (ValueError, TypeError):
        return 'mismatch'
    return 'matched' if digest == event.initial_parse_binding_sha256 else 'mismatch'


def _task_quota(task, reservations, buckets, mismatches, unverified, observations, totals):
    record = _quota_record(task)
    if record is None:
        if task.status == 'review' and task.error_code in {'unsupported_format', 'conversion_required', 'security_not_cleared'}:
            return
        unverified['missing_quota_binding'] += 1
        return
    if not isinstance(record.get('state'), str):
        mismatches['quota_bindings'] += 1
        return
    if task.status == 'review' and task.error_code in {'unsupported_format', 'conversion_required', 'security_not_cleared'}:
        mismatches['quota_bindings'] += 1
    allowed = {f'kb:{task.version.document.knowledge_base_id}', f'knowledge_base:{task.version.document.knowledge_base_id}'}
    scope_keys = record.get('scope_keys')
    try:
        if not isinstance(scope_keys, list) or len(_bucket_keys(scope_keys)) != 1:
            raise ValueError('Invalid parse quota scope')
        scope, separator, window = scope_keys[0].rpartition('@')
        if not separator:
            scope, window = scope_keys[0], None
        if scope not in allowed:
            raise ValueError('Invalid parse quota scope')
    except (ValueError, TypeError):
        mismatches['quota_bindings'] += 1
        return
    if record.get('state') in {'legacy_local_bypass', 'unavailable'}:
        expected = {'state': record['state'], 'metric': 'original_bytes', 'amount': task.version.size,
            'scope_keys': scope_keys, 'source_version_id': task.version_id, 'generation': task.generation}
        if json.dumps(record, sort_keys=True) != json.dumps(expected, sort_keys=True):
            mismatches['quota_bindings'] += 1
        if record['state'] == 'legacy_local_bypass':
            unverified['legacy_quota_bypass'] += 1
        elif task.status != 'failed' or task.error_code not in {'quota_unavailable', 'quota_exceeded'}:
            mismatches['quota_bindings'] += 1
        return
    key = record.get('idempotency_key')
    if not isinstance(key, str) or re.fullmatch(re.escape(_quota_key(task)) + r'(?::retry:[1-9][0-9]*)?', key) is None:
        mismatches['quota_bindings'] += 1
        return
    reservation = reservations.get(key)
    if reservation is None:
        mismatches['quota_bindings'] += 1
        return
    ids = reservation.bucket_ids
    if (not isinstance(ids, list) or len(ids) != len(scope_keys)
            or any(type(value) is not int or not 0 < value < 2**63 for value in ids)
            or len(set(ids)) != len(ids)):
        mismatches['quota_bindings'] += 1
        return
    metadata = reservation.metadata if isinstance(reservation.metadata, dict) else {}
    expected_owner = {'task_id': task.pk, 'version_id': task.version_id, 'generation': task.generation}
    owner = {name: metadata.get(name) for name in expected_owner}
    if (reservation.metric != 'original_bytes' or reservation.amount != task.version.size
            or reservation.state not in QuotaReservation.State.values
            or json.dumps(owner, sort_keys=True) != json.dumps(expected_owner, sort_keys=True)
            or json.dumps(metadata.get('scope_keys'), sort_keys=True) != json.dumps(scope_keys, sort_keys=True)
            or json.dumps(record, sort_keys=True) != json.dumps(_quota_metadata(task, reservation), sort_keys=True)):
        mismatches['quota_bindings'] += 1
    if (reservation.actual_amount > reservation.amount or reservation.amount <= 0
            or reservation.state != 'settled' and reservation.actual_amount != 0
            or (reservation.settled_at is not None) != (reservation.state in {'settled', 'released'})):
        mismatches['quota_bindings'] += 1
    if (task.status in {'queued', 'processing'} or task.sandbox_status == 'running') and reservation.state != 'reserved':
        mismatches['quota_bindings'] += 1
    if task.status in {'done', 'review'} and (reservation.state != 'settled'
            or reservation.actual_amount != task.version.size):
        mismatches['quota_bindings'] += 1
    if task.status in {'failed', 'cancelled'} and reservation.state == 'reserved':
        observations['terminal_tasks_retaining_reservation'] += 1
    if reservation.idempotency_key in totals['seen']:
        return
    totals['seen'].add(reservation.idempotency_key)
    for bucket_id in ids:
        bucket = buckets.get(bucket_id)
        if (bucket is None or bucket.metric != 'original_bytes' or bucket.scope_kind != 'knowledge_base'
                or bucket.scope_key != scope or not bucket.window_key
                or window is not None and bucket.window_key != window):
            mismatches['quota_bindings'] += 1
            continue
        if window is None:
            # Legacy short scope keys do not freeze the chosen window. The
            # referenced bucket alone cannot independently prove that choice.
            unverified['unqualified_quota_window'] += 1
        if reservation.state == 'reserved':
            totals['reserved'][bucket_id] = totals['reserved'].get(bucket_id, 0) + reservation.amount
        elif reservation.state == 'settled':
            totals['consumed'][bucket_id] = totals['consumed'].get(bucket_id, 0) + reservation.actual_amount
        if not bucket.enabled and reservation.state == 'reserved':
            unverified['disabled_reserved_bucket'] += 1


def _native_upload_binding(task, claim, event, upload_index, source_schema):
    from django.utils import timezone
    candidates = upload_index['uuid'].get(claim['upload_id'], [])
    if len(candidates) != 1:
        return 'mismatch'
    upload = candidates[0]
    version, library_id = task.version, task.version.document.knowledge_base_id
    expected_fields = {'completed_version_id': task.version_id, 'user_id': task.source_actor_id,
        'knowledge_base_id': library_id, 'total_size': version.size, 'received_size': version.size}
    if (type(upload.upload_id) is not UUID or type(version.size) is not int or version.size <= 0
            or any(type(getattr(upload, name)) is not int or getattr(upload, name) != value
                for name, value in expected_fields.items()) or upload.status != 'finished'
            or upload.document_id is not None and (type(upload.document_id) is not int or upload.document_id != version.document_id)
            or upload.sha256 != version.sha256 or upload.name != version.document.name
            or not upload.name.lower().endswith(('.txt', '.md'))
            or version.object_key != f'objects/{library_id}/{version.sha256[:2]}/{upload.upload_id.hex}'
            or type(upload.process_overrides) is not dict
            or json.dumps(upload.process_overrides, sort_keys=True, allow_nan=False)
                != json.dumps(task.requested_overrides, sort_keys=True, allow_nan=False)
            or upload.created_at is None or event.created_at < upload.created_at
            or event.created_at > timezone.now() or task.created_at > task.started_at):
        return 'mismatch'
    expected = {'version_id': version.pk, 'knowledge_base_id': library_id,
        'sha256': version.sha256, 'object_key': version.object_key}
    if upload.process_overrides:
        expected['process_overrides'] = upload.process_overrides
    if (type(event.payload) is not dict or json.dumps(event.payload, sort_keys=True, allow_nan=False)
            != json.dumps(expected, sort_keys=True, allow_nan=False)):
        return 'mismatch'
    marker = getattr(upload, 'completion_source_version', None)
    if source_schema is not True or marker is None:
        return 'unverified'
    if marker != 'received_upload_source/v1' or len(upload_index['marked_version'].get(task.version_id, [])) != 1:
        return 'mismatch'
    if upload.security_checked_at is None or upload.security_checked_at > timezone.now():
        return 'mismatch'
    if upload.security_status != 'passed':
        return 'unverified' if upload.security_status in ('pending', 'unavailable', 'rejected') else 'mismatch'
    if upload.security_checked_at > task.started_at:
        return 'mismatch'
    return 'matched'


def _native_artifact_metadata(task, artifact, chunks, claim, deadline):
    from ingestion.native_text_product import NATIVE_TEXT_PRODUCT_MAX_BYTES

    config, record = task.config_snapshot, artifact.processing_record
    if (type(config) is not dict or type(record) is not dict
            or type(config.get('chunk_size')) is not int or not 0 < config['chunk_size'] < 2**63
            or type(config.get('chunk_overlap')) is not int or not 0 <= config['chunk_overlap'] < config['chunk_size']
            or config.get('parent_chunk_size') is not None and (type(config['parent_chunk_size']) is not int
                or not 0 < config['parent_chunk_size'] < 2**63)):
        return False
    fields = {'safety_rule_version', 'unicode_findings', 'unicode_findings_truncated',
        'process_config_digest', 'parser_version', 'render_version', 'execution_boundary'}
    if config.get('tokenizer_snapshot') is not None:
        fields.add('token_chunking')
    if config.get('parent_chunk_size') is not None:
        fields.add('parent_chunking')
    if (set(record) != fields or record['process_config_digest'] != task.config_digest
            or record['parser_version'] != artifact.parser_version or record['render_version'] != ''
            or type(record['safety_rule_version']) is not str or not record['safety_rule_version']
            or type(record['unicode_findings']) is not list or type(record['unicode_findings_truncated']) is not bool):
        return False
    flags = set()
    for flag in artifact.quality_flags:
        _budget(deadline)
        if type(flag) is not str or not 1 <= len(flag) <= 128 or flag in flags:
            return False
        flags.add(flag)
    boundary = record['execution_boundary']
    if (type(boundary) is not dict or set(boundary) != {'schema_version', 'execution_id', 'task_id',
                'attempt', 'generation', 'profile_sha256', 'duration_milliseconds',
                'whole_scope_stopped', 'direct_launcher_reaped'}
            or boundary['schema_version'] != 'native_text_boundary/v1'
            or any(type(boundary[name]) is not type(claim[name]) or boundary[name] != claim[name]
                for name in ('execution_id', 'task_id', 'generation', 'attempt'))
            or boundary['whole_scope_stopped'] is not True or boundary['direct_launcher_reaped'] is not True
            or type(boundary['profile_sha256']) is not str or re.fullmatch(r'[0-9a-f]{64}', boundary['profile_sha256']) is None
            or type(boundary['duration_milliseconds']) is not int or not 0 <= boundary['duration_milliseconds'] < 10**10):
        return False
    by_id, ordinals, remaining = {}, set(), NATIVE_TEXT_PRODUCT_MAX_BYTES
    for chunk in chunks:
        _budget(deadline)
        if (chunk.version_id != task.version_id or chunk.parse_artifact_id != artifact.pk
                or chunk.parser_version != artifact.parser_version
                or type(chunk.chunk_id) is not str or not 1 <= len(chunk.chunk_id) <= 160
                or not chunk.chunk_id.startswith(f'{task.version_id}:body:') or chunk.chunk_id in by_id
                or type(chunk.ordinal) is not int or not 0 <= chunk.ordinal < len(chunks) or chunk.ordinal in ordinals
                or type(chunk.text) is not str or not 1 <= len(chunk.text) <= remaining
                or type(chunk.locator) is not dict or chunk.locator.get('section') != 'body'
                or set(chunk.locator) - {'section', 'table_id'}
                or chunk.content_kind not in ('paragraph', 'table_row_group', 'parent', 'child')
                or type(chunk.source_spans) is not list or chunk.source_spans
                or type(chunk.section_path) is not list or chunk.section_path
                or chunk.context_header != '' or type(chunk.table_data) is not dict
                or chunk.parent_id is not None and (type(chunk.parent_id) is not str
                    or not 1 <= len(chunk.parent_id) <= 160 or chunk.parent_id == chunk.chunk_id)):
            return False
        remaining -= len(chunk.text.encode('utf-8'))
        if remaining < 0:
            return False
        by_id[chunk.chunk_id] = chunk
        ordinals.add(chunk.ordinal)
    for chunk in chunks:
        _budget(deadline)
        if chunk.parent_id is not None:
            parent = by_id.get(chunk.parent_id)
            if parent is None or parent.content_kind != 'parent' or chunk.text not in parent.text:
                return False
        seen, parent_id = set(), chunk.parent_id
        while parent_id is not None:
            _budget(deadline)
            if parent_id not in by_id or parent_id in seen or len(seen) >= 32:
                return False
            seen.add(parent_id)
            parent_id = by_id[parent_id].parent_id
    if 'parent_chunking' in fields:
        expected = {'unit': 'token' if 'token_chunking' in fields else 'character',
            'parent_size': config['parent_chunk_size'], 'child_size': config['chunk_size'],
            'child_overlap': config['chunk_overlap'],
            'parent_count': sum(chunk.content_kind == 'parent' for chunk in chunks),
            'linked_children': sum(chunk.parent_id is not None for chunk in chunks)}
        if json.dumps(record['parent_chunking'], sort_keys=True) != json.dumps(expected, sort_keys=True):
            return False
    if 'token_chunking' in fields:
        tokens = record['token_chunking']
        if (type(tokens) is not dict or set(tokens) != {'unit', 'tokenizer', 'chunk_size', 'chunk_overlap', 'counts'}
                or tokens['unit'] != 'token' or type(tokens['counts']) is not list or len(tokens['counts']) != len(chunks)
                or any(json.dumps(tokens[name], sort_keys=True) != json.dumps(config[name], sort_keys=True)
                    for name in ('chunk_size', 'chunk_overlap'))
                or json.dumps(tokens['tokenizer'], sort_keys=True) != json.dumps(config['tokenizer_snapshot'], sort_keys=True)):
            return False
        for chunk, count in zip(sorted(chunks, key=lambda row: row.ordinal), tokens['counts']):
            _budget(deadline)
            budget = config.get('parent_chunk_size', config['chunk_size']) if chunk.content_kind == 'parent' else config['chunk_size']
            if (type(count) is not dict or set(count) != {'chunk_id', 'tokens', 'budget'}
                    or count['chunk_id'] != chunk.chunk_id or type(count['tokens']) is not int or not 0 <= count['tokens'] < 2**63
                    or type(count['budget']) is not int or count['budget'] != budget):
                return False
    _budget(deadline)
    return True


def _native_task_records(task, artifact, chunks, events, binding_schema, upload_index, source_schema, deadline):
    sandbox = task.sandbox_record
    if (type(sandbox) is not dict or not any(name in sandbox for name in (
            'native_execution', 'native_product', 'native_cleanup'))):
        return 'mismatch' if artifact is not None and artifact.parser_version == 'native-text-source-v1' else None
    try:
        from ingestion.native_text_execution_policy import NATIVE_EXECUTION_RECORD_FIELDS
        from ingestion.native_text_execution_authentication import (
            NATIVE_EXECUTION_MACHINE_FIELDS, NativeExecutionAuthenticationError,
            _uuid, native_execution_expected_static, native_execution_observation,
        )
        from ingestion.native_text_submission_rows import NATIVE_SUBMISSION_RECORD_FIELDS
        from ingestion.native_text_product import NATIVE_TEXT_PARSER_VERSION, NATIVE_TEXT_SOURCE_MAX_CHUNKS
        from ingestion.native_text_residual_inventory import NATIVE_RESIDUAL_MAX_BYTES
    except ImportError:
        raise _Incomplete('native_task_source_contract_unavailable') from None
    from django.utils import timezone
    from .recovery_artifact_history import _hash, _positive, _time
    try:
        claim = sandbox.get('native_execution')
        if (type(claim) is not dict or set(claim) != set(NATIVE_EXECUTION_RECORD_FIELDS)
                or claim['schema_version'] != 'native_text_execution/v1'
                or task.parser != 'text' or task.generation != 1 or task.attempt != 1
                or task.started_at is None or task.started_at > timezone.now()
                or _time(claim['claimed_at']) != task.started_at):
            return 'mismatch'
        expected = {'task_id': task.pk, 'version_id': task.version_id,
            'source_actor_id': task.source_actor_id, 'source_identity_revision': task.source_identity_revision,
            'source_sha256': task.version.sha256, 'config_digest': task.config_digest,
            'config_revision': task.config_revision, 'knowledge_base_id': task.version.document.knowledge_base_id,
            'generation': 1, 'attempt': 1}
        if (any(not _positive(value) for name, value in expected.items() if name not in ('source_sha256', 'config_digest'))
                or any(not _hash(expected[name]) for name in ('source_sha256', 'config_digest'))
                or any(type(claim[name]) is not type(value) or claim[name] != value for name, value in expected.items())
                or not _positive(claim['event_id'])):
            return 'mismatch'
        _uuid(claim['execution_id'])
        _uuid(claim['upload_id'])
        native_execution_expected_static(
            {name: claim[name] for name in NATIVE_EXECUTION_MACHINE_FIELDS}, claim['knowledge_base_id'])
        event = events.get(claim['event_id'])
        if (event is None or event.version_id != task.version_id or event.event_type != 'document.version.received'
                or sum(row.version_id == task.version_id and row.event_type == 'document.version.received'
                    for row in events.values()) != 1):
            return 'mismatch'
        binding = _received_event_binding(event, {task.pk: task}, set(), binding_schema)
        if binding not in ('matched', 'unverified'):
            return 'mismatch'
        upload_binding = _native_upload_binding(task, claim, event, upload_index, source_schema)
        if upload_binding == 'mismatch':
            return 'mismatch'
        if upload_binding == 'unverified':
            binding = 'upload_unverified'
        product = sandbox.get('native_product')
        if 'native_product' not in sandbox:
            if (artifact is not None or chunks or 'native_cleanup' in sandbox or task.status != 'processing'
                    or task.sandbox_status != 'running' or task.completed_at is not None):
                return 'mismatch'
            if claim['phase'] == 'scope_unknown':
                native_execution_observation(claim['supervision'], claim)
                if task.error_code != 'parse_supervision_unknown':
                    return 'mismatch'
            elif claim['phase'] != 'claimed' or claim['supervision'] is not None or task.error_code:
                return 'mismatch'
            return binding
        if (type(product) is not dict or set(product) != set(NATIVE_SUBMISSION_RECORD_FIELDS)
                or product['schema_version'] != 'native_text_submission/v1'
                or claim['phase'] != 'claimed' or claim['supervision'] is not None
                or product['execution_id'] != claim['execution_id'] or not _hash(product['product_sha256'])
                or task.status not in ('done', 'review') or task.sandbox_status != 'completed' or task.error_code
                or task.completed_at is None or not task.started_at <= task.completed_at <= timezone.now()
                or _time(product['completed_at']) != task.completed_at or artifact is None
                or type(product['artifact_id']) is not int or product['artifact_id'] != artifact.pk
                or type(product['chunk_count']) is not int or not 0 <= product['chunk_count'] <= NATIVE_TEXT_SOURCE_MAX_CHUNKS
                or product['chunk_count'] != len(chunks) or artifact.created_at != task.completed_at
                or artifact.parser_version != NATIVE_TEXT_PARSER_VERSION or artifact.render_version != ''
                or type(artifact.quality_flags) is not list or bool(artifact.quality_flags) != (task.status == 'review')
                or not chunks and not artifact.quality_flags or type(artifact.processing_record) is not dict):
            return 'mismatch'
        if not _native_artifact_metadata(task, artifact, chunks, claim, deadline):
            return 'mismatch'
        residual = product['residual']
        if (type(residual) is not dict or set(residual) != {'residue_id', 'retained_bytes', 'cleanup_pending'}
                or residual['residue_id'] != claim['execution_id'].replace('-', '')
                or residual['cleanup_pending'] is not True or type(residual['retained_bytes']) is not int
                or not 0 <= residual['retained_bytes'] <= NATIVE_RESIDUAL_MAX_BYTES):
            return 'mismatch'
        return binding
    except (KeyError, ValueError, TypeError, UnicodeError, RecursionError, OverflowError, NativeExecutionAuthenticationError):
        return 'mismatch'


def _publication_event_binding(event, tasks, artifacts):
    payload = event.payload
    fields = {'task_id', 'artifact_id', 'generation', 'source_sha256'}
    if (not isinstance(payload, dict) or not fields <= payload.keys()
            or payload.keys() - fields - {'embedding'}
            or any(type(payload[name]) is not int or not 0 < payload[name] < 2**63
                for name in ('task_id', 'artifact_id', 'generation'))
            or type(payload['source_sha256']) is not str
            or re.fullmatch(r'[0-9a-f]{64}', payload['source_sha256']) is None
            or ('embedding' in payload or event.attempts != 0)
                and not isinstance(payload.get('embedding'), dict)):
        return False
    task, artifact = tasks.get(payload['task_id']), artifacts.get(payload['artifact_id'])
    return (task is not None and artifact is not None
        and task.version_id == event.version_id and artifact.task_id == task.pk
        and task.generation == payload['generation']
        and payload['source_sha256'] == artifact.source_sha256 == event.version.sha256
        and event.event_key == f'auto-publish:{task.pk}:{artifact.pk}')


def _task_mismatches(snapshot, library_id, deadline):
    from ingestion.auto_publication import PUBLICATION_EVENT, PUBLICATION_MAX_ATTEMPTS

    mismatches = dict.fromkeys(('cross_library_references', 'task_states', 'task_configurations',
        'artifact_sources', 'chunk_sources', 'chunk_parent_lineage', 'published_chunk_sources',
        'security_sources', 'outbox_states', 'outbox_payloads', 'quota_bindings', 'quota_lower_bounds',
        'initial_received_task_binding', 'native_task_records'), 0)
    unverified = dict.fromkeys(('legacy_task_configuration', 'missing_source_identity', 'missing_quota_binding',
        'legacy_quota_bypass', 'unqualified_quota_window', 'disabled_reserved_bucket', 'legacy_chunk_lineage',
        'initial_received_task_binding', 'missing_security_clearance', 'security_scanner_identity',
        'terminal_worker_stop_proof', 'unknown_outbox_event_type', 'native_initial_binding', 'native_upload_binding'), 0)
    observations = dict.fromkeys(('running_sandboxes', 'processing_outbox_events', 'worker_timeout_tasks',
        'source_identity_changed', 'terminal_tasks_retaining_reservation', 'retired_task_sources',
        'matched_initial_received_bindings', 'matched_native_task_records'), 0)
    tasks = {row.pk: row for row in snapshot['tasks']}
    artifacts = {row.task_id: row for row in snapshot['artifacts']}
    by_artifact = {row.pk: row for row in snapshot['artifacts']}
    events = {row.pk: row for row in snapshot['events']}
    upload_index = {'uuid': {}, 'marked_version': {}}
    uploads_by_id = {}
    for upload in snapshot['uploads']:
        _budget(deadline)
        uploads_by_id[upload.pk] = upload
        upload_index['uuid'].setdefault(str(upload.upload_id), []).append(upload)
        if getattr(upload, 'completion_source_version', None) == 'received_upload_source/v1':
            upload_index['marked_version'].setdefault(upload.completed_version_id, []).append(upload)
    native_chunks = {}
    for chunk in snapshot['chunks']:
        native_chunks.setdefault(chunk.parse_artifact_id, []).append(chunk)
    binding_schema = _received_binding_schema(deadline)
    identities = {row.user_id: row for row in snapshot['identities']}
    security_checks = {row.version_id: row for row in snapshot['security_checks']}
    reservations = {row.idempotency_key: row for row in snapshot['reservations']}
    buckets = {row.pk: row for row in snapshot['buckets']}
    totals = {'seen': set(), 'reserved': {}, 'consumed': {}}
    for task in snapshot['tasks']:
        _budget(deadline)
        if task.version.document.knowledge_base_id != library_id:
            mismatches['cross_library_references'] += 1
        if (task.status not in ParseTask.Status.values or task.sandbox_status not in ParseTask.SandboxStatus.values
                or not isinstance(task.sandbox_record, dict)):
            mismatches['task_states'] += 1
        if task.sandbox_status == 'running':
            observations['running_sandboxes'] += 1
        if task.error_code == 'worker_timeout':
            observations['worker_timeout_tasks'] += 1
        retired = _parse_source(task.version)['deletion_status'] == 'core_purged'
        if retired:
            observations['retired_task_sources'] += 1
            continue
        if task.status in {'failed', 'cancelled'} and (task.attempt > 0 or task.started_at is not None):
            unverified['terminal_worker_stop_proof'] += 1
        artifact = artifacts.get(task.pk)
        native = _native_task_records(task, artifact, native_chunks.get(artifact.pk, []) if artifact else [],
            events, binding_schema, upload_index, snapshot['native_upload_source_schema'], deadline)
        _budget(deadline)
        if native == 'mismatch':
            mismatches['native_task_records'] += 1
        elif native == 'unverified':
            unverified['native_initial_binding'] += 1
        elif native == 'upload_unverified':
            unverified['native_upload_binding'] += 1
        elif native == 'matched':
            observations['matched_native_task_records'] += 1
        gate_review = (task.status == 'review' and artifact is None
            and task.error_code in {'unsupported_format', 'conversion_required', 'security_not_cleared'})
        supervision = task.sandbox_record.get('supervision') if isinstance(task.sandbox_record, dict) else None
        retained_timeout = (task.sandbox_status == 'running' and task.attempt > 0
            and task.started_at is not None and task.completed_at is not None
            and task.started_at <= task.completed_at
            and (task.error_code == 'worker_timeout'
                or task.error_code == 'parse_supervision_unknown' and isinstance(supervision, dict)
                and supervision.get('schema_version') == 'parse_supervision/v1'))
        if (task.status == 'processing' and (task.attempt < 1 or task.started_at is None
                    or task.sandbox_status != 'running' or task.completed_at is not None)
                or task.status in {'done', 'review'} and not gate_review and (artifact is None
                    or task.sandbox_status != 'completed' or task.completed_at is None or task.error_code != '')
                or gate_review and (task.sandbox_status != 'failed' or task.completed_at is not None)
                or task.status == 'failed' and (not (task.sandbox_status in {'failed', 'timed_out'} or retained_timeout)
                    or task.completed_at is None or not task.error_code)
                or task.status == 'cancelled' and (task.sandbox_status not in {'cancelled', 'running'}
                    or task.completed_at is None or not task.error_code)
                or task.status == 'queued' and (task.sandbox_status != 'queued' or task.completed_at is not None)):
            mismatches['task_states'] += 1
        config = task.config_snapshot
        if not isinstance(config, dict) or not config or not task.config_digest:
            unverified['legacy_task_configuration'] += 1
        else:
            try:
                actual = '' if task.parser == 'routing' else task.parser if task.parser.startswith('legacy-') else parser_for_config(config, task.parser)
                if (task.config_version != PROCESS_CONFIG_SCHEMA_VERSION or config.get('schema_version') != PROCESS_CONFIG_SCHEMA_VERSION
                        or type(config.get('config_revision')) is not int or config['config_revision'] != task.config_revision
                        or config.get('actual_parser') != actual or process_config_digest(config) != task.config_digest):
                    mismatches['task_configurations'] += 1
            except (ValueError, TypeError):
                mismatches['task_configurations'] += 1
        identity = identities.get(task.source_actor_id)
        if task.source_actor_id is None or task.source_identity_revision is None or identity is None:
            unverified['missing_source_identity'] += 1
        elif not identity.user.is_active or identity.revision != task.source_identity_revision:
            observations['source_identity_changed'] += 1
        security = security_checks.get(task.version_id)
        if security is None:
            needs_source_record = task.status in {'queued', 'processing'} or artifact is not None
            if needs_source_record and (native is not None or not accepted_without_scan(
                    task.version, uploads_by_id.get(task.version.source_upload_id))):
                unverified['missing_security_clearance'] += 1
        elif (security.source_sha256 != task.version.sha256
                or security.status not in ParseSecurityCheck.Status.values):
            mismatches['security_sources'] += 1
        else:
            if security.status != 'passed' and (task.status in {'queued', 'processing'} or artifact is not None):
                unverified['missing_security_clearance'] += 1
            if security.status == 'passed' and (not security.scanner.strip() or not security.signature_version.strip()):
                unverified['security_scanner_identity'] += 1
        _task_quota(task, reservations, buckets, mismatches, unverified, observations, totals)
    for artifact in snapshot['artifacts']:
        _budget(deadline)
        if artifact.task.version.document.knowledge_base_id != library_id:
            mismatches['cross_library_references'] += 1
        if (artifact.task_id not in tasks or artifact.source_sha256 != artifact.task.version.sha256
                or not artifact.parser_version.strip() or artifact.quality_status not in ParseArtifact.QualityStatus.values):
            mismatches['artifact_sources'] += 1
    for chunk in snapshot['chunks']:
        _budget(deadline)
        if chunk.version.document.knowledge_base_id != library_id:
            mismatches['cross_library_references'] += 1
        artifact = by_artifact.get(chunk.parse_artifact_id)
        if chunk.parse_artifact_id is None:
            unverified['legacy_chunk_lineage'] += 1
        elif (artifact is None or artifact.task.version_id != chunk.version_id
                or artifact.parser_version != chunk.parser_version or artifact.source_sha256 != chunk.version.sha256):
            mismatches['chunk_sources'] += 1
        if chunk.is_current and chunk.version.status == 'searchable' and not hasattr(chunk.version, 'deletion_request'):
            if not artifact_execution_accepted(artifact):
                mismatches['published_chunk_sources'] += 1
    mismatches['chunk_parent_lineage'] = len(_invalid_lineage(snapshot['chunks'], deadline))
    linked_tasks = set()
    for event in snapshot['events']:
        _budget(deadline)
        if event.version.document.knowledge_base_id != library_id:
            mismatches['cross_library_references'] += 1
        binding = _received_event_binding(event, tasks, linked_tasks, binding_schema)
        if binding == 'mismatch':
            mismatches['initial_received_task_binding'] += 1
        elif binding == 'unverified':
            unverified['initial_received_task_binding'] += 1
        elif binding == 'matched':
            observations['matched_initial_received_bindings'] += 1
        processing = event.status == 'processing'
        publication = event.event_type == PUBLICATION_EVENT
        # This event's failed lease is a retry deadline, not an active claim.
        publication_retry = (publication and event.status == 'failed'
            and type(event.attempts) is int and 0 < event.attempts < PUBLICATION_MAX_ATTEMPTS)
        publication_state_invalid = publication and (
            type(event.attempts) is not int or not 0 <= event.attempts <= PUBLICATION_MAX_ATTEMPTS
            or (event.attempts == 0) != (event.status == 'pending')
            or event.worker_id != ('automatic-publication' if processing else '')
            or bool(event.last_error) != (event.status == 'failed'))
        if (event.status not in DocumentEvent.Status.values
                or processing and (not event.worker_id.strip() or re.fullmatch(r'[0-9a-f]{32}', event.claim_token) is None or event.locked_until is None)
                or not processing and (event.claim_token != ''
                    or event.locked_until is not None and not publication_retry)
                or (event.completed_at is not None) != (event.status == 'completed')
                or publication_state_invalid):
            mismatches['outbox_states'] += 1
        if processing:
            observations['processing_outbox_events'] += 1
        if event.event_type not in {PUBLICATION_EVENT, 'document.version.received', 'document.version.withdrawn',
                'document_governance', 'document.version.delete_core'}:
            unverified['unknown_outbox_event_type'] += 1
        if not isinstance(event.payload, dict) or any(name in event.payload and (
                type(event.payload[name]) is not int or event.payload[name] != expected)
                for name, expected in (('version_id', event.version_id), ('knowledge_base_id', library_id))):
            mismatches['outbox_payloads'] += 1
        if event.event_type == 'document.version.received':
            if (not isinstance(event.payload, dict)
                    or any(type(event.payload.get(name)) is not int or event.payload[name] != expected
                        for name, expected in (('version_id', event.version_id), ('knowledge_base_id', library_id)))
                    or event.payload.get('sha256') != event.version.sha256
                    or event.payload.get('object_key') != event.version.object_key
                    or event.event_key != f'document-version:{event.version_id}:received'):
                mismatches['outbox_payloads'] += 1
        if publication and not _publication_event_binding(event, tasks, by_artifact):
            mismatches['outbox_payloads'] += 1
    for bucket in snapshot['buckets']:
        _budget(deadline)
        if (bucket.reserved < totals['reserved'].get(bucket.pk, 0)
                or bucket.consumed < totals['consumed'].get(bucket.pk, 0)
                or bucket.reserved + bucket.consumed > bucket.limit):
            mismatches['quota_lower_bounds'] += 1
    return mismatches, unverified, observations


@transaction.atomic
def recovery_task_inventory(actor, library_id, execution_id, *, max_rows=1000, budget_seconds=5):
    _offline()
    if (type(library_id) is not int or not 0 < library_id < 2**63
            or type(max_rows) is not int or not 1 <= max_rows <= 1000
            or type(budget_seconds) not in (int, float) or not math.isfinite(budget_seconds)
            or not 0 < budget_seconds <= 30):
        raise ValueError('Invalid offline task inventory bounds')
    recovery_operator(actor)
    library = KnowledgeBase.objects.select_for_update().get(pk=library_id)
    execution = locked_execution(library, execution_id)
    observation, policy_version = execution_observation(execution), library.policy_version
    plan = observation[0]
    report = {'execution_id': str(execution.pk), 'plan_sha256': plan['plan_sha256'],
        'knowledge_base_id': library.pk, 'policy_version': policy_version, 'snapshot_sha256': None,
        'status': 'incomplete', 'scan_complete': False, 'locally_consistent': False,
        'scanned': {}, 'mismatches': {}, 'unverified': {}, 'observations': {}, 'reasons': [],
        'checked_against': 'restored_database_only', 'point_in_time': True,
        'release_ready': False, 'traffic_permitted': False, 'execution_permitted': False,
        'unverified_requirements': ['original_worker_stop_proofs', 'broker_delivery_truth',
            'source_authorization_deltas', 'security_scanner_current_validity', 'tokenizer_artifact_bytes',
            'native_original_upload_bytes_machine_audit_and_product_authenticity',
            'artifact_review_publication_history',
            'orphan_and_global_quota_balance', 'common_recovery_watermark', 'old_primary_fencing', 'full_recovery_approval']}
    deadline = monotonic() + budget_seconds
    try:
        snapshot = _task_snapshot(library.pk, max_rows, deadline)
        report['scanned'] = {name: len(rows) for name, rows in snapshot.items()
            if name not in ('sha256', 'native_upload_source_schema')}
        mismatches, unverified, observations = _task_mismatches(snapshot, library.pk, deadline)
        if _task_snapshot(library.pk, max_rows, deadline)['sha256'] != snapshot['sha256']:
            raise Conflict('Recovered task truth changed during inspection')
        unresolved = any(unverified.values()) or any(observations[name] for name in (
            'running_sandboxes', 'processing_outbox_events', 'worker_timeout_tasks',
            'source_identity_changed', 'terminal_tasks_retaining_reservation'))
        status = 'mismatch' if any(mismatches.values()) else 'requires_reconciliation' if unresolved else 'matched'
        report.update(snapshot_sha256=snapshot['sha256'], scan_complete=True, status=status,
            locally_consistent=not any(mismatches.values()) and not unresolved,
            mismatches=mismatches, unverified=unverified, observations=observations)
    except _Incomplete as incomplete:
        report['reasons'].append(str(incomplete))
    _offline()
    recovery_operator(actor)
    library.refresh_from_db()
    current = locked_execution(library, execution.pk)
    if library.policy_version != policy_version or execution_observation(current) != observation:
        raise Conflict('Recovery policy or execution changed during task inspection')
    if monotonic() >= deadline:
        report.update(status='incomplete', scan_complete=False, locally_consistent=False, snapshot_sha256=None)
        if 'time_budget' not in report['reasons']:
            report['reasons'].append('time_budget')
    return report
