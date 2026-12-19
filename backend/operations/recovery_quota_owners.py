"""Inspect restored quota owners in both directions without authorising work."""
import hashlib
import json
import math
import re
from time import monotonic

from django.db import transaction
from django.db.models import Q

from agents.models import AgentRun
from conversation.models import Conversation, ConversationRun, ConversationClarification
from documents.models import Document, DocumentVersion
from ingestion.models import MineruJob, ParseTask
from knowledge_bases.models import KnowledgeBase
from knowledge_bases.recovery import recovery_operator
from knowledge_bases.services import Conflict
from reviews.models import ReviewTask
from .recovery_execution import _offline, execution_observation, locked_execution
from .recovery_index_inventory import _Incomplete, _budget
from .recovery_quota_inventory import _integer, _ledger_mismatches, _ledger_snapshot, _ledger_visibility


def _owner_key(key):
    if type(key) is not str:
        return None
    number = r'([1-9][0-9]{0,18})'
    patterns = (
        ('parse', rf'parse:{number}:generation:{number}(?::retry:{number})?'),
        ('mineru', rf'mineru:task:{number}:generation:{number}(?::retry:{number})?'),
        ('conversation', rf'conversation:run:{number}:generation:1:(model_tokens|qa_concurrency)'),
        ('agent', rf'agent:run:{number}:generation:1:model_tokens'),
        ('screening', rf'review:screen:{number}:model_tokens'),
    )
    for kind, pattern in patterns:
        match = re.fullmatch(pattern, key)
        if match is None:
            continue
        parts = match.groups()
        if any(int(value) >= 2**63 for value in parts if value and value.isdecimal()):
            return None
        return kind, int(parts[0]), parts[1:]
    return None


def _owners_snapshot(max_rows, deadline):
    ledger = _ledger_snapshot(max_rows, deadline)
    visibility = _ledger_visibility(deadline, models=(ParseTask, DocumentVersion, Document,
        ConversationRun, Conversation, ConversationClarification, AgentRun, ReviewTask, MineruJob, KnowledgeBase))
    # The frozen recovery contract owns generation:1 only. Do not reinterpret
    # clarification/resumed owners or their released first slots as orphan data.
    if ConversationRun._base_manager.filter(Q(status='awaiting_input')
            | Q(concurrency_generation__gt=1) | Q(clarification_request__isnull=False)).exists():
        raise _Incomplete('conversation_clarification_recovery_unsupported')
    bindings = {row['id']: _owner_key(row['idempotency_key']) for row in ledger['reservations']}
    tables, remaining = {}, max_rows - len(ledger['buckets']) - len(ledger['reservations'])

    def collect(name, query, fields):
        nonlocal remaining
        _budget(deadline)
        rows = list(query.order_by('pk').values(*fields)[:remaining + 1])
        _budget(deadline)
        if len(rows) > remaining:
            raise _Incomplete('row_limit')
        tables[name] = rows
        remaining -= len(rows)
        return rows

    def ids(*kinds):
        return {binding[1] for binding in bindings.values() if binding and binding[0] in kinds}

    tasks = collect('tasks', ParseTask._base_manager.all(),
        ('id', 'version_id', 'generation', 'attempt', 'status', 'sandbox_status', 'sandbox_record'))
    runs = collect('runs', ConversationRun._base_manager.all(),
        ('id', 'conversation_id', 'token_budget', 'status', 'content_retired_at'))
    agents = collect('agents', AgentRun._base_manager.all(),
        ('id', 'knowledge_base_id', 'max_tokens', 'token_count', 'status',
            'quota_reconciliation_pending', 'content_retired_at'))
    reviews = collect('reviews', ReviewTask._base_manager.filter(
        Q(kind__startswith='local_screen_') | Q(pk__in=ids('screening'))),
        ('id', 'version_id', 'kind', 'input_sha256', 'content_retired_at',
            'decision_details__local_screening__quota_key'))
    jobs = collect('jobs', MineruJob._base_manager.all(),
        ('id', 'task_id', 'knowledge_base_id', 'source_sha256', 'initial_attempt', 'attempt',
            'reserved_pages', 'reserved_on', 'status'))
    versions = collect('versions', DocumentVersion._base_manager.filter(
        pk__in={row['version_id'] for row in tasks + reviews}),
        ('id', 'document_id', 'sha256', 'size', 'status'))
    documents = collect('documents', Document._base_manager.filter(
        pk__in={row['document_id'] for row in versions}), ('id', 'knowledge_base_id'))
    conversations = collect('conversations', Conversation._base_manager.filter(
        pk__in={row['conversation_id'] for row in runs}), ('id', 'knowledge_base_id'))
    collect('libraries', KnowledgeBase._base_manager.filter(pk__in={
        row['knowledge_base_id'] for row in agents + jobs + documents + conversations}), ('id',))
    payload = {'ledger_sha256': ledger['sha256'], 'visibility': visibility, **tables}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=True,
        separators=(',', ':'), default=str, allow_nan=False).encode()).hexdigest()
    _budget(deadline)
    return {'ledger': ledger, 'bindings': bindings, **tables, 'sha256': digest}


def _same_fields(actual, expected):
    # JSON equality must distinguish booleans from numeric owner IDs.
    return type(actual) is dict and json.dumps({name: actual.get(name) for name in expected},
        sort_keys=True, allow_nan=False) == json.dumps(expected, sort_keys=True, allow_nan=False)


def _owner_scope(reservation, library_id, buckets, *, screening=False):
    ids = reservation['bucket_ids']
    if (type(ids) is not list or len(ids) != 1 or not _integer(ids[0], positive=True)):
        return False, False
    bucket = buckets.get(ids[0])
    allowed = {f'kb:{library_id}', f'knowledge_base:{library_id}'}
    if (bucket is None or bucket['scope_kind'] != 'knowledge_base'
            or bucket['scope_key'] not in allowed or bucket['metric'] != reservation['metric']):
        return False, False
    if screening:
        # This producer never saved scope_keys; its bucket is not window provenance.
        return True, False
    keys = reservation['metadata'].get('scope_keys')
    if (type(keys) is not list or len(keys) != 1 or type(keys[0]) is not str
            or not 1 <= len(keys[0]) <= 128):
        return False, False
    scope, separator, window = keys[0].rpartition('@')
    if not separator:
        scope = keys[0]
    if scope != bucket['scope_key'] or separator and (not window or window != bucket['window_key']):
        return False, False
    return True, bool(separator)


def _owners_mismatches(snapshot, deadline):
    mismatches = dict.fromkeys(('malformed_owner_keys', 'missing_owners', 'missing_source_links',
        'owner_records', 'missing_owner_reservations', 'owner_metadata', 'owner_metrics',
        'owner_amounts', 'owner_scopes', 'owner_states', 'parse_records'), 0)
    unresolved = dict.fromkeys(('unknown_owner_contract', 'unqualified_original_window',
        'historical_or_unbound_parse_record', 'ocr_attempt_history', 'screening_source_and_amount',
        'retired_owners', 'agent_reconciliation_pending', 'conversation_without_quota_evidence',
        'agent_without_quota_evidence', 'ocr_without_quota_evidence', 'screening_without_quota_evidence'), 0)
    tables = {name: {row['id']: row for row in snapshot[name]} for name in (
        'tasks', 'runs', 'agents', 'reviews', 'jobs', 'versions', 'documents', 'conversations', 'libraries')}
    buckets = {row['id']: row for row in snapshot['ledger']['buckets']}
    for name, rows in tables.items():
        _budget(deadline)
        if len(rows) != len(snapshot[name]) or any(not _integer(value, positive=True) for value in rows):
            mismatches['owner_records'] += 1
    jobs = {}
    for job in snapshot['jobs']:
        _budget(deadline)
        jobs.setdefault(job['task_id'], []).append(job)
    keys = {row['idempotency_key'] for row in snapshot['ledger']['reservations']}
    for name, model in (('tasks', ParseTask), ('runs', ConversationRun), ('agents', AgentRun)):
        for owner in snapshot[name]:
            _budget(deadline)
            if owner['status'] not in model.Status.values:
                mismatches['owner_states'] += 1
    for owner in snapshot['tasks'] + snapshot['reviews']:
        _budget(deadline)
        version = tables['versions'].get(owner['version_id'])
        document = tables['documents'].get(version['document_id']) if version else None
        if document is None or document['knowledge_base_id'] not in tables['libraries']:
            mismatches['missing_source_links'] += 1
        if version is not None and not re.fullmatch(r'[0-9a-f]{64}', version['sha256']):
            mismatches['owner_metadata'] += 1
    for run in snapshot['runs']:
        _budget(deadline)
        conversation = tables['conversations'].get(run['conversation_id'])
        if conversation is None or conversation['knowledge_base_id'] not in tables['libraries']:
            mismatches['missing_source_links'] += 1
        if not _integer(run['token_budget'], positive=True):
            mismatches['owner_records'] += 1
        expected_keys = {f"conversation:run:{run['id']}:generation:1:{metric}"
            for metric in ('model_tokens', 'qa_concurrency')}
        present = expected_keys & keys
        if present:
            mismatches['missing_owner_reservations'] += len(expected_keys - present)
        else:
            # Local-mode runs predate the ledger; current settings cannot prove
            # whether both rows were required when this run was created.
            unresolved['conversation_without_quota_evidence'] += 1
    for owner in snapshot['runs'] + snapshot['agents'] + snapshot['reviews']:
        _budget(deadline)
        if owner['content_retired_at'] is not None:
            unresolved['retired_owners'] += 1
    for owner in snapshot['agents']:
        _budget(deadline)
        if owner['knowledge_base_id'] not in tables['libraries']:
            mismatches['missing_source_links'] += 1
        if (not _integer(owner['max_tokens'], positive=True) or not _integer(owner['token_count'])
                or type(owner['quota_reconciliation_pending']) is not bool):
            mismatches['owner_records'] += 1
        if owner['quota_reconciliation_pending']:
            unresolved['agent_reconciliation_pending'] += 1
        if f"agent:run:{owner['id']}:generation:1:model_tokens" not in keys:
            unresolved['agent_without_quota_evidence'] += 1
    for task in snapshot['tasks']:
        _budget(deadline)
        if not _integer(task['generation'], positive=True) or not _integer(task['attempt']):
            mismatches['owner_records'] += 1
        record = task['sandbox_record']
        record = record.get('quota') if type(record) is dict else None
        if type(record) is dict and record.get('state') in ('reserved', 'settled', 'released'):
            key = record.get('idempotency_key')
            binding = _owner_key(key)
            if (binding is None or binding[0] != 'parse' or binding[1] != task['id']
                    or int(binding[2][0]) != task['generation']):
                mismatches['parse_records'] += 1
            if type(key) is not str or key not in keys:
                mismatches['missing_owner_reservations'] += 1
        else:
            unresolved['historical_or_unbound_parse_record'] += 1
    for review in snapshot['reviews']:
        _budget(deadline)
        version = tables['versions'].get(review['version_id'])
        if version is not None and review['input_sha256'] != version['sha256']:
            mismatches['owner_metadata'] += 1
        key = review['decision_details__local_screening__quota_key']
        if key is None:
            unresolved['screening_without_quota_evidence'] += 1
        else:
            if key != f"review:screen:{review['id']}:model_tokens":
                mismatches['owner_metadata'] += 1
            if type(key) is not str or key not in keys:
                mismatches['missing_owner_reservations'] += 1
    ocr_task_ids = {binding[1] for binding in snapshot['bindings'].values()
        if binding is not None and binding[0] == 'mineru'}
    for job in snapshot['jobs']:
        _budget(deadline)
        task = tables['tasks'].get(job['task_id'])
        version = tables['versions'].get(task['version_id']) if task else None
        document = tables['documents'].get(version['document_id']) if version else None
        if (document is None or job['knowledge_base_id'] not in tables['libraries']
                or document['knowledge_base_id'] != job['knowledge_base_id']
                or version['sha256'] != job['source_sha256']):
            mismatches['missing_source_links'] += 1
        if (len(jobs[job['task_id']]) != 1 or job['status'] not in MineruJob.Status.values
                or not _integer(job['reserved_pages'], positive=True)
                or not _integer(job['initial_attempt'], positive=True)
                or not _integer(job['attempt'], positive=True)
                or job['attempt'] < job['initial_attempt']
                or task is not None and job['attempt'] > task['attempt']):
            mismatches['owner_records'] += 1
        if job['task_id'] not in ocr_task_ids:
            unresolved['ocr_without_quota_evidence'] += 1
        unresolved['ocr_attempt_history'] += 1
    linked = 0
    for reservation in snapshot['ledger']['reservations']:
        _budget(deadline)
        binding = snapshot['bindings'][reservation['id']]
        if binding is None:
            key = reservation['idempotency_key']
            if type(key) is str and key.startswith(('parse:', 'mineru:', 'conversation:', 'agent:', 'review:screen:')):
                mismatches['malformed_owner_keys'] += 1
            else:
                unresolved['unknown_owner_contract'] += 1
            continue
        kind, owner_id, parts = binding
        owner = tables[{'parse': 'tasks', 'mineru': 'tasks', 'conversation': 'runs',
            'agent': 'agents', 'screening': 'reviews'}[kind]].get(owner_id)
        if owner is None:
            mismatches['missing_owners'] += 1
            continue
        metadata = reservation['metadata']
        if type(metadata) is not dict:
            mismatches['owner_metadata'] += 1
            continue
        linked += 1
        amount, expected = None, {}
        metric = {'parse': 'original_bytes', 'mineru': 'ocr_pages',
            'conversation': parts[0] if kind == 'conversation' else '',
            'agent': 'model_tokens', 'screening': 'model_tokens'}[kind]
        if reservation['metric'] != metric:
            mismatches['owner_metrics'] += 1
        if kind in ('parse', 'mineru', 'screening'):
            version = tables['versions'].get(owner['version_id'])
            document = tables['documents'].get(version['document_id']) if version else None
            if document is None:
                mismatches['missing_source_links'] += 1
                continue
            library_id = document['knowledge_base_id']
            if kind in ('parse', 'mineru'):
                expected = {'task_id': owner_id, 'version_id': owner['version_id'], 'generation': int(parts[0])}
                if owner['generation'] != int(parts[0]):
                    mismatches['owner_metadata'] += 1
            if kind == 'parse':
                amount = version['size']
                if (not _integer(owner['attempt'])
                        or parts[1] is not None and int(parts[1]) > owner['attempt'] + 1):
                    mismatches['owner_metadata'] += 1
                record = owner['sandbox_record']
                record = record.get('quota') if type(record) is dict else None
                if type(record) is not dict or record.get('idempotency_key') != reservation['idempotency_key']:
                    unresolved['historical_or_unbound_parse_record'] += 1
                else:
                    expected_record = {name: reservation[name] for name in (
                        'idempotency_key', 'metric', 'amount', 'actual_amount', 'state', 'bucket_ids')}
                    expected_record.update(scope_keys=metadata.get('scope_keys'),
                        source_version_id=owner['version_id'], generation=owner['generation'])
                    if json.dumps(record, sort_keys=True, allow_nan=False) != json.dumps(expected_record, sort_keys=True):
                        mismatches['parse_records'] += 1
                    if ((owner['status'] in ('queued', 'processing') or owner['sandbox_status'] == 'running')
                            and reservation['state'] != 'reserved'
                            or owner['status'] in ('done', 'review') and reservation['state'] != 'settled'):
                        mismatches['owner_states'] += 1
                if reservation['state'] == 'settled' and reservation['actual_amount'] != amount:
                    mismatches['owner_amounts'] += 1
            elif kind == 'mineru':
                candidates = jobs.get(owner_id, [])
                job = candidates[0] if len(candidates) == 1 else None
                attempt = metadata.get('attempt')
                if (job is None or job['knowledge_base_id'] != library_id
                        or job['source_sha256'] != version['sha256']):
                    mismatches['missing_source_links'] += 1
                if (not _integer(attempt, positive=True) or attempt > owner['attempt']
                        or parts[1] is not None and attempt != int(parts[1])):
                    mismatches['owner_metadata'] += 1
                # The job mutates on retry. Do not use its newest page count/date
                # to certify the historical reservation's amount or window.
            else:
                unresolved['screening_source_and_amount'] += 1
                expected = {'review_task_id': owner_id, 'accounting': 'input_bytes_plus_output_cap'}
                if (not owner['kind'].startswith('local_screen_') or not _same_fields(metadata.get('source'),
                        {'version_id': owner['version_id'], 'knowledge_base_id': library_id,
                            'source_sha256': version['sha256']}) or owner['input_sha256'] != version['sha256']):
                    mismatches['owner_metadata'] += 1
                if reservation['state'] == 'released':
                    mismatches['owner_states'] += 1
                if reservation['state'] == 'settled' and reservation['actual_amount'] != reservation['amount']:
                    mismatches['owner_amounts'] += 1
        elif kind == 'conversation':
            conversation = tables['conversations'].get(owner['conversation_id'])
            if conversation is None:
                mismatches['missing_source_links'] += 1
                continue
            library_id = conversation['knowledge_base_id']
            expected = {'run_id': owner_id, 'knowledge_base_id': library_id, 'token_budget': owner['token_budget']}
            amount = owner['token_budget'] if metric == 'model_tokens' else 1
            if (owner['status'] in ('queued', 'running') and reservation['state'] != 'reserved'
                    or owner['status'] == 'completed' and reservation['state'] != (
                        'settled' if metric == 'model_tokens' else 'released')
                    or metric == 'qa_concurrency' and reservation['state'] == 'settled'):
                mismatches['owner_states'] += 1
            if reservation['state'] == 'settled' and reservation['actual_amount'] != amount:
                mismatches['owner_amounts'] += 1
        else:
            library_id = owner['knowledge_base_id']
            amount = owner['max_tokens']
            expected = {'run_id': owner_id, 'knowledge_base_id': library_id, 'max_tokens': amount}
            if (owner['status'] in ('pending', 'running', 'paused') and reservation['state'] != 'reserved'
                    or reservation['state'] == 'released' and owner['token_count'] != 0):
                mismatches['owner_states'] += 1
            if reservation['state'] == 'settled' and reservation['actual_amount'] != min(owner['token_count'], amount):
                mismatches['owner_amounts'] += 1
        if library_id not in tables['libraries']:
            mismatches['missing_source_links'] += 1
        if not _same_fields(metadata, expected):
            mismatches['owner_metadata'] += 1
        if amount is not None and (not _integer(amount, positive=True) or reservation['amount'] != amount):
            mismatches['owner_amounts'] += 1
        scoped, qualified = _owner_scope(reservation, library_id, buckets, screening=kind == 'screening')
        if not scoped:
            mismatches['owner_scopes'] += 1
        elif not qualified:
            unresolved['unqualified_original_window'] += 1
    return mismatches, unresolved, linked


@transaction.atomic
def recovery_quota_owners(actor, library_id, execution_id, *, max_rows=1000, budget_seconds=5):
    """Compare the full bounded ledger and present owners under quarantine."""
    _offline()
    if (not _integer(library_id, positive=True) or type(max_rows) is not int or not 1 <= max_rows <= 1000
            or type(budget_seconds) not in (int, float) or not math.isfinite(budget_seconds)
            or not 0 < budget_seconds <= 30):
        raise ValueError('Invalid offline quota owner bounds')
    recovery_operator(actor)
    library = KnowledgeBase.objects.select_for_update().get(pk=library_id)
    execution = locked_execution(library, execution_id)
    observation, policy_version = execution_observation(execution), library.policy_version
    report = {'execution_id': str(execution.pk), 'plan_sha256': observation[0]['plan_sha256'],
        'knowledge_base_id': library.pk, 'policy_version': policy_version,
        'inventory_scope': 'entire_restored_quota_ledger_and_present_business_owners',
        'checked_against': 'restored_database_only', 'point_in_time': True,
        'status': 'incomplete', 'scan_complete': False, 'snapshot_sha256': None,
        'accounting_balanced': False, 'owner_bindings_consistent': False, 'locally_consistent': False,
        'scanned': {}, 'linked_reservations': 0, 'mismatches': {}, 'unresolved': {}, 'observations': {}, 'reasons': [],
        'release_ready': False, 'traffic_permitted': False, 'execution_permitted': False,
        'unverified_requirements': ['source_ledger_and_owner_completeness', 'historical_owner_and_window_provenance',
            'current_authorization', 'worker_stop_and_broker_delivery_truth', 'original_resource_usage',
            'common_recovery_watermark', 'old_primary_fencing', 'full_recovery_approval']}
    deadline = monotonic() + budget_seconds
    try:
        snapshot = _owners_snapshot(max_rows, deadline)
        ledger_mismatches, observations = _ledger_mismatches(snapshot['ledger'], deadline)
        mismatches, unresolved, linked = _owners_mismatches(snapshot, deadline)
        if _owners_snapshot(max_rows, deadline)['sha256'] != snapshot['sha256']:
            raise Conflict('Recovered quota owners changed during inspection')
        balanced, consistent = not any(ledger_mismatches.values()), not any(mismatches.values())
        pending = any(unresolved.values()) or observations['reserved_reservations'] or observations['empty_ledger']
        report.update(status='mismatch' if not balanced or not consistent else 'requires_reconciliation' if pending else 'matched',
            scan_complete=True, snapshot_sha256=snapshot['sha256'], accounting_balanced=balanced,
            owner_bindings_consistent=consistent, locally_consistent=balanced and consistent and not pending,
            scanned={**{name: len(snapshot['ledger'][name]) for name in ('buckets', 'reservations')},
                **{name: len(snapshot[name]) for name in ('tasks', 'runs', 'agents', 'reviews', 'jobs',
                    'versions', 'documents', 'conversations', 'libraries')}},
            linked_reservations=linked, mismatches={'ledger': ledger_mismatches, 'owners': mismatches},
            unresolved=unresolved, observations=observations)
    except _Incomplete as incomplete:
        report['reasons'].append(str(incomplete))
    _offline()
    recovery_operator(actor)
    library.refresh_from_db()
    current = locked_execution(library, execution.pk)
    if library.policy_version != policy_version or execution_observation(current) != observation:
        raise Conflict('Recovery policy or execution changed during quota owner inspection')
    if monotonic() >= deadline:
        report.update(status='incomplete', scan_complete=False, snapshot_sha256=None,
            accounting_balanced=False, owner_bindings_consistent=False, locally_consistent=False)
        if 'time_budget' not in report['reasons']:
            report['reasons'].append('time_budget')
    return report
