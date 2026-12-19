"""Offline whole-ledger arithmetic; never releases reservations or recovery fences."""
import hashlib
import json
import math
from time import monotonic

from django.db import transaction

from knowledge_bases.models import KnowledgeBase
from knowledge_bases.recovery import recovery_operator
from knowledge_bases.services import Conflict
from .models import QuotaBucket, QuotaReservation
from .recovery_execution import _offline, execution_observation, locked_execution
from .recovery_index_inventory import _Incomplete, _budget, _inventory_visibility


def _ledger_visibility(deadline, *, models=(QuotaBucket, QuotaReservation)):
    """An RLS-filtered or shadowed relation cannot establish whole-ledger sums."""
    return _inventory_visibility(deadline, models=models,
        unavailable_reason='whole_ledger_visibility_unverified')


def _ledger_snapshot(max_rows, deadline):
    visibility = _ledger_visibility(deadline)
    tables, remaining = {}, max_rows
    for name, model in (('buckets', QuotaBucket), ('reservations', QuotaReservation)):
        _budget(deadline)
        fields = [field.attname for field in model._meta.concrete_fields]
        rows = list(model._base_manager.order_by('pk').values(*fields)[:remaining + 1])
        _budget(deadline)
        if len(rows) > remaining:
            raise _Incomplete('row_limit')
        tables[name] = rows
        remaining -= len(rows)
    payload = {'visibility': visibility, **tables}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=True,
        separators=(',', ':'), default=str, allow_nan=False).encode()).hexdigest()
    _budget(deadline)
    return {**tables, 'sha256': digest}


def _integer(value, *, positive=False):
    return type(value) is int and (1 if positive else 0) <= value < 2**63


def _ledger_mismatches(snapshot, deadline):
    mismatches = dict.fromkeys(('bucket_records', 'ambiguous_bucket_selection',
        'reservation_records', 'duplicate_reservation_keys', 'reservation_bucket_lists',
        'missing_bucket_references', 'cross_metric_references', 'reserved_totals', 'consumed_totals'), 0)
    observations = dict.fromkeys(('reserved_reservations', 'settled_reservations',
        'released_reservations', 'disabled_buckets_with_reservations', 'empty_ledger'), 0)
    buckets = {}
    expected_reserved, expected_consumed, selections, keys, reservation_ids = {}, {}, set(), set(), set()
    for bucket in snapshot['buckets']:
        _budget(deadline)
        if not _integer(bucket['id'], positive=True) or bucket['id'] in buckets:
            mismatches['bucket_records'] += 1
            continue
        buckets[bucket['id']] = bucket
        if (bucket['scope_kind'] not in QuotaBucket.Scope.values or bucket['metric'] not in QuotaBucket.Metric.values
                or type(bucket['scope_key']) is not str or not 1 <= len(bucket['scope_key']) <= 128
                or type(bucket['window_key']) is not str or not 1 <= len(bucket['window_key']) <= 32
                or type(bucket['enabled']) is not bool or bucket['updated_at'] is None
                or any(not _integer(bucket[field]) for field in ('limit', 'reserved', 'consumed'))):
            mismatches['bucket_records'] += 1
            continue
        if bucket['reserved'] + bucket['consumed'] > bucket['limit']:
            mismatches['bucket_records'] += 1
        selection = (bucket['scope_key'], bucket['window_key'], bucket['metric'])
        if selection in selections:
            mismatches['ambiguous_bucket_selection'] += 1
        selections.add(selection)
    for reservation in snapshot['reservations']:
        _budget(deadline)
        state = reservation['state']
        if (not _integer(reservation['id'], positive=True) or reservation['id'] in reservation_ids
                or reservation['created_at'] is None
                or reservation['metric'] not in QuotaBucket.Metric.values or state not in QuotaReservation.State.values
                or not _integer(reservation['amount'], positive=True) or not _integer(reservation['actual_amount'])
                or reservation['actual_amount'] > reservation['amount']
                or state != 'settled' and reservation['actual_amount'] != 0
                or (reservation['settled_at'] is not None) != (state in ('settled', 'released'))
                or type(reservation['metadata']) is not dict
                or type(reservation['idempotency_key']) is not str or not 1 <= len(reservation['idempotency_key']) <= 200):
            mismatches['reservation_records'] += 1
            continue
        reservation_ids.add(reservation['id'])
        key = reservation['idempotency_key']
        if key in keys:
            mismatches['duplicate_reservation_keys'] += 1
        keys.add(key)
        observations[state + '_reservations'] += 1
        ids = reservation['bucket_ids']
        if (type(ids) is not list or not ids or len(ids) > 1000
                or any(not _integer(value, positive=True) for value in ids)
                or len(set(ids)) != len(ids)):
            mismatches['reservation_bucket_lists'] += 1
            continue
        for bucket_id in ids:
            _budget(deadline)
            bucket = buckets.get(bucket_id)
            if bucket is None:
                mismatches['missing_bucket_references'] += 1
                continue
            if bucket['metric'] != reservation['metric']:
                mismatches['cross_metric_references'] += 1
            if state == 'reserved':
                expected_reserved[bucket_id] = expected_reserved.get(bucket_id, 0) + reservation['amount']
            elif state == 'settled':
                expected_consumed[bucket_id] = expected_consumed.get(bucket_id, 0) + reservation['actual_amount']
    for bucket in buckets.values():
        _budget(deadline)
        if bucket['enabled'] is False and expected_reserved.get(bucket['id'], 0) > 0:
            observations['disabled_buckets_with_reservations'] += 1
        if type(bucket['reserved']) is not int or bucket['reserved'] != expected_reserved.get(bucket['id'], 0):
            mismatches['reserved_totals'] += 1
        if type(bucket['consumed']) is not int or bucket['consumed'] != expected_consumed.get(bucket['id'], 0):
            mismatches['consumed_totals'] += 1
    observations['empty_ledger'] = int(not snapshot['buckets'] and not snapshot['reservations'])
    return mismatches, observations


@transaction.atomic
def recovery_quota_inventory(actor, library_id, execution_id, *, max_rows=1000, budget_seconds=5):
    """Inspect all quota rows under an offline operator's existing global authority."""
    _offline()
    if (type(library_id) is not int or not 0 < library_id < 2**63
            or type(max_rows) is not int or not 1 <= max_rows <= 1000
            or type(budget_seconds) not in (int, float) or not math.isfinite(budget_seconds)
            or not 0 < budget_seconds <= 30):
        raise ValueError('Invalid offline quota inventory bounds')
    recovery_operator(actor)
    library = KnowledgeBase.objects.select_for_update().get(pk=library_id)
    execution = locked_execution(library, execution_id)
    observation, policy_version = execution_observation(execution), library.policy_version
    plan = observation[0]
    report = {'execution_id': str(execution.pk), 'plan_sha256': plan['plan_sha256'],
        'knowledge_base_id': library.pk, 'policy_version': policy_version, 'snapshot_sha256': None,
        'inventory_scope': 'entire_restored_quota_ledger', 'checked_against': 'restored_database_only',
        'status': 'incomplete', 'scan_complete': False, 'accounting_balanced': False,
        'locally_consistent': False, 'point_in_time': True, 'scanned': {},
        'mismatches': {}, 'observations': {}, 'reasons': [],
        'release_ready': False, 'traffic_permitted': False, 'execution_permitted': False,
        'unverified_requirements': ['reservation_business_owner_and_original_scope_window',
            'source_ledger_completeness', 'original_worker_stop_proofs', 'broker_delivery_truth',
            'current_quota_policy_and_capacity', 'common_recovery_watermark',
            'old_primary_fencing', 'full_recovery_approval']}
    deadline = monotonic() + budget_seconds
    try:
        snapshot = _ledger_snapshot(max_rows, deadline)
        report['scanned'] = {name: len(snapshot[name]) for name in ('buckets', 'reservations')}
        mismatches, observations = _ledger_mismatches(snapshot, deadline)
        if _ledger_snapshot(max_rows, deadline)['sha256'] != snapshot['sha256']:
            raise Conflict('Recovered quota ledger changed during inspection')
        balanced = not any(mismatches.values())
        unresolved = bool(observations['reserved_reservations'] or observations['empty_ledger'])
        status = 'mismatch' if not balanced else 'requires_reconciliation' if unresolved else 'matched'
        report.update(status=status, scan_complete=True, snapshot_sha256=snapshot['sha256'],
            accounting_balanced=balanced, locally_consistent=balanced and not unresolved,
            mismatches=mismatches, observations=observations)
    except _Incomplete as incomplete:
        report['reasons'].append(str(incomplete))
    _offline()
    recovery_operator(actor)
    library.refresh_from_db()
    current = locked_execution(library, execution.pk)
    if library.policy_version != policy_version or execution_observation(current) != observation:
        raise Conflict('Recovery policy or execution changed during quota inspection')
    if monotonic() >= deadline:
        report.update(status='incomplete', scan_complete=False, accounting_balanced=False,
            locally_consistent=False, snapshot_sha256=None)
        if 'time_budget' not in report['reasons']:
            report['reasons'].append('time_budget')
    return report
