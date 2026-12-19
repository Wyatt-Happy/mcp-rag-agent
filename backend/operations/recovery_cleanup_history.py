"""Offline retained cleanup audit consistency, without action or recovery authority."""
import hashlib
import json
import math
from time import monotonic
from uuid import UUID

from django.db import connection, transaction
from django.db.models import Q
from django.utils import timezone

from documents.models import Document, DocumentDeletion, DocumentVersion
from ingestion.models import ParseTask
from knowledge_bases.models import KnowledgeBase, Organization, Project
from knowledge_bases.recovery import recovery_operator
from knowledge_bases.services import Conflict
from .recovery_artifact_history import _hash, _history_visibility, _positive, _time
from .recovery_execution import _offline, execution_observation, locked_execution
from .recovery_index_inventory import _Incomplete, _budget, _inventory_visibility
from .recovery_task_inventory import _parse_source


CLEANUP_AUDIT_SCHEMA = [('id', 20, -1, True, '', 'd'),
    ('cleanup_id', 2950, -1, True, '', ''), ('sequence', 21, -1, True, '', ''),
    ('state', 1043, 20, True, '', ''), ('payload_raw', 25, -1, True, '', ''),
    ('payload_sha256', 1043, 68, True, '', ''), ('previous_sha256', 1043, 68, True, '', ''),
    ('event_sha256', 1043, 68, True, '', ''), ('created_at', 1184, -1, True, '', ''),
    ('task_id', 20, -1, True, '', '')]


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'),
        allow_nan=False).encode('utf-8')


def _cleanup_snapshot(library_id, max_rows, deadline, table):
    visibility = _inventory_visibility(deadline, models=(ParseTask, DocumentVersion,
        Document, DocumentDeletion, KnowledgeBase, Project, Organization))
    audit_visibility = _history_visibility(deadline, schemas={table: CLEANUP_AUDIT_SCHEMA})
    audits = []
    if audit_visibility:
        with connection.cursor() as cursor:
            # Full bounded ledger includes malformed/orphan/claimed-scope rows;
            # never cast possibly corrupt raw payloads while selecting scope.
            cursor.execute(f"""SELECT id,task_id,cleanup_id,sequence,state,
                    CASE WHEN pg_catalog.octet_length(payload_raw)<=8192 THEN payload_raw ELSE NULL END,
                    payload_sha256,previous_sha256,event_sha256,created_at
                FROM public.{table} ORDER BY task_id,sequence,id LIMIT %s""", [max_rows + 1])
            audits = cursor.fetchall()
        _budget(deadline)
        if len(audits) > max_rows:
            raise _Incomplete('row_limit')
    remaining = max_rows - len(audits)
    tasks = list(ParseTask.objects.filter(Q(version__document__knowledge_base_id=library_id)
        | Q(pk__in={row[1] for row in audits})).order_by('pk').select_related(
            'version__document__knowledge_base__project__organization', 'version__deletion_request')[:remaining + 1])
    _budget(deadline)
    if len(tasks) > remaining:
        raise _Incomplete('row_limit')
    payload = {'visibility': visibility, 'audit_visibility': audit_visibility, 'audits': audits,
        'tasks': [{field.attname: getattr(task, field.attname) for field in task._meta.concrete_fields}
            for task in tasks], 'sources': {str(task.pk): _parse_source(task.version) for task in tasks}}
    snapshot_hash = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=True,
        separators=(',', ':'), default=str, allow_nan=False).encode()).hexdigest()
    _budget(deadline)
    return {'audits': audits, 'tasks': tasks, 'present': bool(audit_visibility), 'sha256': snapshot_hash}


def _cleanup_payload(raw):
    if type(raw) is not str:
        return None
    try:
        encoded = raw.encode('utf-8')
        if not 0 < len(encoded) <= 8192:
            return None
        payload = json.loads(raw)
        return payload if type(payload) is dict and _canonical(payload) == encoded else None
    except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        return None


def _cleanup_evidence(record, execution, product):
    try:
        from ingestion.native_text_cleanup_contract import (
            NATIVE_CLEANUP_INTENT_VERSION, NATIVE_CLEANUP_MAX_RECORD_BYTES,
            NativeTextCleanupContractError, _inventory, _read, _receipt,
        )
        from ingestion.native_text_execution_authentication import (
            NATIVE_EXECUTION_MACHINE_FIELDS, NATIVE_EXECUTION_SOURCE_FIELDS,
            NativeExecutionAuthenticationError, _uuid, native_execution_expected_static,
        )
        from ingestion.native_text_residual_inventory import NATIVE_RESIDUAL_MAX_BYTES
    except ImportError:
        raise _Incomplete('native_cleanup_evidence_contract_unavailable') from None
    try:
        binding = {name: execution[name]
            for name in (NATIVE_EXECUTION_SOURCE_FIELDS - {'expected_attempt'}) | {'attempt'}}
        if (any(not _positive(binding[name]) for name in (
                'event_id', 'version_id', 'task_id', 'config_revision'))
                or any(type(binding[name]) is not int or binding[name] != 1 for name in ('generation', 'attempt'))):
            return None
        _uuid(binding['execution_id'])
        _uuid(binding['upload_id'])
        _uuid(record['cleanup_id'])
        machine = native_execution_expected_static(
            {name: execution[name] for name in NATIVE_EXECUTION_MACHINE_FIELDS}, execution['knowledge_base_id'])
        residual = product['residual']
        if (type(residual) is not dict or set(residual) != {'residue_id', 'retained_bytes', 'cleanup_pending'}
                or residual['residue_id'] != record['execution_id'].replace('-', '')
                or residual['cleanup_pending'] is not True or type(residual['retained_bytes']) is not int
                or not 0 <= residual['retained_bytes'] <= NATIVE_RESIDUAL_MAX_BYTES):
            return None
        intent_bytes = record['intent_raw'].encode('utf-8')
        # This projection binds retained inventory metadata, never original product bytes.
        inventory = _inventory(record['inventory_raw'].encode('utf-8'),
            {'binding': binding, 'residual': residual}, record['product_sha256'])
        workspace = inventory['workspace_stat']
        expected = {'schema_version': NATIVE_CLEANUP_INTENT_VERSION,
            'cleanup_id': record['cleanup_id'], 'binding': binding, 'machine': machine,
            'product_sha256': record['product_sha256'], 'inventory_sha256': record['inventory_sha256'],
            'object_root_identity': inventory['object_root_identity'],
            'workspace_identity': [workspace['device'], workspace['inode']],
            'retained_bytes': inventory['retained_bytes'], 'entry_count': inventory['entry_count'],
            'delete_permitted': False, 'quota_release_permitted': False, 'execution_permitted': False}
        intent = _read(intent_bytes, NATIVE_CLEANUP_MAX_RECORD_BYTES)
        if _canonical(intent) != _canonical(expected):
            return None
        receipt = None if record['state'] == 'prepared' else _receipt(
            _read(record['receipt_raw'].encode('utf-8'), NATIVE_CLEANUP_MAX_RECORD_BYTES),
            intent=intent, intent_bytes=intent_bytes, inventory=inventory)
        if receipt is not None and receipt['outcome'] != record['state']:
            return None
        return intent, receipt
    except (KeyError, ValueError, TypeError, UnicodeError, RecursionError, OverflowError,
            NativeTextCleanupContractError, NativeExecutionAuthenticationError):
        return None


def _cleanup_record(task, record_fields, execution_fields, record_limits):
    sandbox = task.sandbox_record
    if type(sandbox) is not dict:
        return None
    execution, product, record = (sandbox.get(name) for name in ('native_execution', 'native_product', 'native_cleanup'))
    if (type(execution) is not dict or set(execution) != set(execution_fields)
            or execution.get('schema_version') != 'native_text_execution/v1'
            or execution.get('phase') != 'claimed' or execution.get('supervision') is not None
            or type(product) is not dict or product.get('schema_version') != 'native_text_submission/v1'
            or type(record) is not dict or set(record) != set(record_fields)
            or record.get('schema_version') != 'native_text_cleanup_record/v1'
            or record.get('state') not in ('prepared', 'removed', 'incomplete')
            or any(record.get(name) is not False for name in (
                'delete_permitted', 'quota_release_permitted', 'execution_permitted'))):
        return None
    for name in ('cleanup_id', 'execution_id'):
        value = record.get(name)
        try:
            if type(value) is not str or str(UUID(value)) != value:
                return None
        except (ValueError, TypeError, AttributeError):
            return None
    expected = {'task_id': task.pk, 'version_id': task.version_id,
        'source_actor_id': task.source_actor_id, 'source_identity_revision': task.source_identity_revision,
        'source_sha256': task.version.sha256, 'config_digest': task.config_digest,
        'config_revision': task.config_revision, 'generation': 1, 'attempt': 1,
        'knowledge_base_id': task.version.document.knowledge_base_id}
    if (any(not _positive(value) for name, value in expected.items() if name not in ('source_sha256', 'config_digest'))
            or any(not _hash(expected[name]) for name in ('source_sha256', 'config_digest'))
            or any(execution.get(name) != value or type(execution.get(name)) is not type(value)
                for name, value in expected.items())
            or execution.get('execution_id') != record['execution_id']
            or product.get('execution_id') != record['execution_id']
            or not _hash(record.get('product_sha256')) or record['product_sha256'] != product.get('product_sha256')
            or task.parser != 'text' or task.generation != 1 or task.attempt != 1
            or task.status not in ('done', 'review') or task.sandbox_status != 'completed' or task.error_code
            or task.started_at is None or task.completed_at is None
            or task.completed_at < task.started_at or task.completed_at > timezone.now()
            or _time(execution.get('claimed_at')) != task.started_at
            or _time(product.get('completed_at')) != task.completed_at):
        return None
    prepared = _time(record['prepared_at'])
    if prepared is None or not task.completed_at <= prepared <= timezone.now():
        return None
    for name, maximum in record_limits:
        raw, claimed = record[name + '_raw'], record[name + '_sha256']
        if name == 'receipt' and record['state'] == 'prepared':
            if raw is not None or claimed is not None:
                return None
            continue
        try:
            encoded = raw.encode('utf-8') if type(raw) is str else b''
        except UnicodeError:
            return None
        if (not 0 < len(encoded) <= maximum
                or not _hash(claimed) or hashlib.sha256(encoded).hexdigest() != claimed):
            return None
    if not _hash(record['prepared_request_sha256']):
        return None
    if record['state'] == 'prepared':
        if record['acknowledged_at'] is not None or record['acknowledgement_request_sha256'] is not None:
            return None
    else:
        acknowledged = _time(record['acknowledged_at'])
        if (acknowledged is None or not prepared <= acknowledged <= timezone.now()
                or not _hash(record['acknowledgement_request_sha256'])):
            return None
    evidence = _cleanup_evidence(record, execution, product)
    return None if evidence is None else (execution, record, evidence[1])


def _cleanup_mismatches(snapshot, library_id, deadline, contract):
    version, authority_fields, record_fields, execution_fields, record_limits = contract
    mismatches = dict.fromkeys(('cross_library_history', 'cleanup_records', 'audit_payloads',
        'audit_chains', 'audit_bindings', 'missing_audit_history', 'duplicate_cleanup_ids'), 0)
    unverified = dict.fromkeys(('audit_table_absent', 'unbound_history', 'prepared_cleanup', 'incomplete_cleanup'), 0)
    if not snapshot['present']:
        unverified['audit_table_absent'] = 1
    tasks = {task.pk: task for task in snapshot['tasks']}
    grouped, owners = {}, {}
    for task in snapshot['tasks']:
        _budget(deadline)
        record = task.sandbox_record.get('native_cleanup') if type(task.sandbox_record) is dict else None
        if type(record) is dict and type(record.get('cleanup_id')) is str:
            owners.setdefault(record['cleanup_id'], set()).add(task.pk)
    for row in snapshot['audits']:
        owners.setdefault(str(row[2]), set()).add(row[1])
    for row in snapshot['audits']:
        _budget(deadline)
        task = tasks.get(row[1])
        payload = _cleanup_payload(row[5])
        authority = payload.get('authority') if payload is not None else None
        claimed = authority.get('knowledge_base_id') if type(authority) is dict else None
        if task is None:
            unverified['unbound_history'] += 1
            continue
        if task.version.document.knowledge_base_id != library_id:
            if claimed == library_id:
                mismatches['cross_library_history'] += 1
            elif not _positive(claimed):
                unverified['unbound_history'] += 1
            continue
        grouped.setdefault(task.pk, []).append((row, payload))
    for task in snapshot['tasks']:
        _budget(deadline)
        if task.version.document.knowledge_base_id != library_id:
            continue
        rows = grouped.get(task.pk, [])
        sandbox = task.sandbox_record
        if type(sandbox) is not dict or 'native_cleanup' not in sandbox:
            if rows:
                mismatches['cleanup_records'] += 1
            continue
        selected = _cleanup_record(task, record_fields, execution_fields, record_limits)
        _budget(deadline)
        if selected is None:
            mismatches['cleanup_records'] += 1
            continue
        execution, record, receipt = selected
        if len(owners.get(record['cleanup_id'], set())) != 1:
            mismatches['duplicate_cleanup_ids'] += 1
        expected_count = 1 if record['state'] == 'prepared' else 2
        if len(rows) != expected_count:
            counter = mismatches if snapshot['present'] else unverified
            counter['missing_audit_history' if snapshot['present'] else 'audit_table_absent'] += 1
        if record['state'] in ('prepared', 'incomplete'):
            unverified[record['state'] + '_cleanup'] += 1
        previous = ''
        for sequence, (row, payload) in enumerate(rows, 1):
            _budget(deadline)
            if (type(row[3]) is not int or row[3] != sequence or sequence > expected_count
                    or str(row[2]) != record['cleanup_id'] or row[7] != previous
                    or not _hash(row[6]) or not _hash(row[8])
                    or row[5] is None or hashlib.sha256(row[5].encode('utf-8')).hexdigest() != row[6]
                    or hashlib.sha256((version + '|' + previous + '|' + row[6]).encode()).hexdigest() != row[8]):
                mismatches['audit_chains'] += 1
                previous = row[8]
                continue
            previous = row[8]
            if payload is None:
                mismatches['audit_payloads'] += 1
                continue
            first = sequence == 1
            expected = {'schema_version': version, 'sequence': sequence,
                'binding': {name: value for name, value in execution.items() if name not in ('phase', 'supervision')},
                'cleanup_id': record['cleanup_id'], 'execution_id': record['execution_id'],
                'state': 'prepared' if first else record['state'],
                'product_sha256': record['product_sha256'], 'intent_sha256': record['intent_sha256'],
                'inventory_sha256': record['inventory_sha256'],
                'request_sha256': record['prepared_request_sha256' if first else 'acknowledgement_request_sha256'],
                'receipt_sha256': None if first else record['receipt_sha256'],
                'created_at': record['prepared_at' if first else 'acknowledged_at'],
                'failure_code': '' if first else receipt['failure_code']}
            authority = payload.get('authority')
            library = task.version.document.knowledge_base
            if (set(payload) != set(expected) | {'authority'}
                    or _canonical({name: value for name, value in payload.items() if name != 'authority'}) != _canonical(expected)
                    or row[4] != expected['state'] or _time(expected['created_at']) != row[9]
                    or type(authority) is not dict or set(authority) != set(authority_fields) | {'identity_source'}
                    or authority.get('identity_source') != 'managed_local'
                    or any(not _positive(authority.get(name)) for name in authority_fields)
                    or authority.get('actor_id') != task.source_actor_id
                    or authority.get('knowledge_base_id') != library.pk
                    or authority.get('project_id') != library.project_id
                    or authority.get('organization_id') != library.project.organization_id):
                mismatches['audit_bindings'] += 1
    return mismatches, unverified


@transaction.atomic
def recovery_cleanup_history(actor, library_id, execution_id, *, max_rows=1000, budget_seconds=5):
    _offline()
    if (not _positive(library_id) or type(max_rows) is not int or not 1 <= max_rows <= 1000
            or type(budget_seconds) not in (int, float) or not math.isfinite(budget_seconds)
            or not 0 < budget_seconds <= 30):
        raise ValueError('Invalid offline cleanup history bounds')
    recovery_operator(actor)
    library = KnowledgeBase.objects.select_for_update().get(pk=library_id)
    execution = locked_execution(library, execution_id)
    observation, policy_version = execution_observation(execution), library.policy_version
    report = {'execution_id': str(execution.pk), 'plan_sha256': observation[0]['plan_sha256'],
        'knowledge_base_id': library.pk, 'policy_version': policy_version,
        'status': 'incomplete', 'scan_complete': False, 'locally_consistent': False,
        'snapshot_sha256': None, 'scanned': {}, 'mismatches': {}, 'unverified': {}, 'reasons': [],
        'checked_against': 'restored_cleanup_audit_metadata_only', 'point_in_time': True,
        'release_ready': False, 'traffic_permitted': False, 'execution_permitted': False,
        'unverified_requirements': ['source_history_completeness_and_authenticity',
            'historical_human_machine_authority_and_audit_seal', 'common_recovery_watermark',
            'original_product_bytes_and_authenticity', 'current_filesystem_absence_and_process_stop',
            'quota_settlement_and_unknown_reconciliation', 'old_primary_fencing', 'full_recovery_approval']}
    deadline = monotonic() + budget_seconds
    try:
        try:
            from ingestion.native_text_cleanup_audit import (
                NATIVE_CLEANUP_AUDIT_AUTHORITY_FIELDS, NATIVE_CLEANUP_AUDIT_TABLE, NATIVE_CLEANUP_AUDIT_VERSION,
            )
            from ingestion.native_text_cleanup_rows import NATIVE_CLEANUP_RECORD_FIELDS
            from ingestion.native_text_execution_policy import NATIVE_EXECUTION_RECORD_FIELDS
            from ingestion.native_text_cleanup_contract import NATIVE_CLEANUP_MAX_RECORD_BYTES
            from ingestion.native_text_residual_inventory import NATIVE_RESIDUAL_MAX_PAYLOAD
        except ImportError:
            raise _Incomplete('native_cleanup_source_contract_unavailable') from None
        if (NATIVE_CLEANUP_AUDIT_TABLE != 'ingestion_nativetextcleanupaudit'
                or NATIVE_CLEANUP_AUDIT_VERSION != 'native_text_cleanup_audit/v1'):
            raise _Incomplete('native_cleanup_source_contract_changed')
        contract = (NATIVE_CLEANUP_AUDIT_VERSION, NATIVE_CLEANUP_AUDIT_AUTHORITY_FIELDS,
            NATIVE_CLEANUP_RECORD_FIELDS, NATIVE_EXECUTION_RECORD_FIELDS,
            (('intent', NATIVE_CLEANUP_MAX_RECORD_BYTES), ('inventory', NATIVE_RESIDUAL_MAX_PAYLOAD),
             ('receipt', NATIVE_CLEANUP_MAX_RECORD_BYTES)))
        snapshot = _cleanup_snapshot(library.pk, max_rows, deadline, NATIVE_CLEANUP_AUDIT_TABLE)
        report['scanned'] = {'audit_ledger': len(snapshot['audits']), 'tasks': len(snapshot['tasks'])}
        mismatches, unverified = _cleanup_mismatches(snapshot, library.pk, deadline, contract)
        if _cleanup_snapshot(library.pk, max_rows, deadline, NATIVE_CLEANUP_AUDIT_TABLE)['sha256'] != snapshot['sha256']:
            raise Conflict('Recovered cleanup history changed during inspection')
        unresolved = any(unverified.values())
        report.update(status='mismatch' if any(mismatches.values()) else 'requires_reconciliation' if unresolved else 'matched',
            scan_complete=True, locally_consistent=not any(mismatches.values()) and not unresolved,
            snapshot_sha256=snapshot['sha256'], mismatches=mismatches, unverified=unverified)
    except _Incomplete as incomplete:
        report['reasons'].append(str(incomplete))
    _offline()
    recovery_operator(actor)
    library.refresh_from_db()
    current = locked_execution(library, execution.pk)
    if library.policy_version != policy_version or execution_observation(current) != observation:
        raise Conflict('Recovery policy or execution changed during cleanup history inspection')
    if monotonic() >= deadline:
        report.update(status='incomplete', scan_complete=False, locally_consistent=False, snapshot_sha256=None)
        if 'time_budget' not in report['reasons']:
            report['reasons'].append('time_budget')
    return report
