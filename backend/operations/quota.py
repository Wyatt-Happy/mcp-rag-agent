"""Single transactional resource ledger for T18 capacity and runtime safety.

Every caller reserves its worst-case amount before doing work.  The rows are
ordinary PostgreSQL rows and are locked in primary-key order, so concurrent
requests cannot allocate the same capacity. A reservation key is the retry
identity: confirming usage or releasing a terminal reservation is a no-op.
Amounts count resources, never money; compatibility names remain unchanged.
"""

from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone

from .models import QuotaBucket, QuotaReservation


class QuotaError(Exception):
    """Base class for an unavailable or conflicting budget."""


class QuotaExceeded(QuotaError):
    """The configured budget cannot accept the requested reservation."""


class QuotaConflict(QuotaError):
    """An idempotency key was reused with a different reservation."""


@dataclass(frozen=True)
class QuotaSnapshot:
    used: int
    limit: int
    reserved: int
    consumed: int
    threshold: str
    buckets: tuple

    def as_dict(self):
        return {
            'used': self.used, 'limit': self.limit, 'reserved': self.reserved,
            'consumed': self.consumed, 'threshold': self.threshold,
            'buckets': list(self.buckets),
        }


def _positive_int(value, label):
    if type(value) is not int or value <= 0:
        raise ValueError(f'{label} must be a positive integer')
    return value


def _bucket_keys(value):
    if isinstance(value, (str, bytes)):
        value = [value]
    try:
        keys = list(value)
    except TypeError as error:
        raise ValueError('bucket_keys must be a non-empty iterable') from error
    if not keys or any(not isinstance(key, str) or not key or len(key) > 128 for key in keys):
        raise ValueError('Invalid quota bucket key')
    canonical = []
    for key in keys:
        if '@' in key:
            scope, window = key.rsplit('@', 1)
            if not scope or not window:
                raise ValueError('Invalid quota bucket key')
        else:
            scope, window = key, 'lifetime'
        canonical.append((scope, window))
    if len(set(canonical)) != len(canonical):
        raise ValueError('Duplicate quota bucket scope')
    return keys


def _find_buckets(metric, keys, *, lock=False, include_disabled=False):
    if not isinstance(metric, str) or metric not in QuotaBucket.Metric.values:
        raise ValueError('Invalid quota metric')
    parsed = []
    for key in keys:
        if '@' in key:
            scope, window = key.rsplit('@', 1)
            if not scope or not window:
                raise ValueError('Invalid quota bucket key')
            parsed.append((key, scope, window))
        else:
            parsed.append((key, key, None))
    query = QuotaBucket.objects.filter(metric=metric,
        scope_key__in={scope for _, scope, _ in parsed})
    if not include_disabled:
        query = query.filter(enabled=True)
    if lock:
        query = query.select_for_update()
    rows = list(query.order_by('pk'))
    by_key = {}
    for row in rows:
        by_key.setdefault(row.scope_key, []).append(row)
    chosen = []
    for key, scope, window in parsed:
        candidates = by_key.get(scope, [])
        if not candidates:
            raise QuotaExceeded('quota_unavailable')
        # A caller can use a fully-qualified ``scope@window`` key.  For the
        # short form, lifetime is the only unambiguous fallback.
        if window is not None:
            candidates = [row for row in candidates if row.window_key == window]
        elif len(candidates) > 1:
            candidates = [row for row in candidates if row.window_key == 'lifetime']
        if len(candidates) != 1:
            raise QuotaExceeded('quota_unavailable')
        chosen.append(candidates[0])
    return chosen


def _bound_kb_quota_reservation(*, idempotency_key, metric, amount,
                                knowledge_base_id, owner, lock=False):
    """Bind one model-owner reservation to its saved KB accounting window."""
    if (type(knowledge_base_id) is not int or knowledge_base_id <= 0
            or type(amount) is not int or amount <= 0
            or not isinstance(owner, dict) or not owner):
        raise QuotaExceeded('quota_unavailable')
    rows = QuotaReservation.objects
    if lock:
        rows = rows.select_for_update()
    reservation = rows.filter(idempotency_key=idempotency_key).first()
    metadata = reservation.metadata if reservation is not None else None
    if (reservation is None or reservation.metric != metric
            or type(reservation.amount) is not int or reservation.amount != amount
            or not isinstance(metadata, dict)
            or any(type(metadata.get(name)) is not type(value) or metadata.get(name) != value
                   for name, value in owner.items())
            or reservation.state not in QuotaReservation.State.values
            or type(reservation.actual_amount) is not int
            or not 0 <= reservation.actual_amount <= amount
            or reservation.state != QuotaReservation.State.SETTLED and reservation.actual_amount != 0):
        raise QuotaExceeded('quota_unavailable')
    bucket_ids = reservation.bucket_ids
    scope_keys = metadata.get('scope_keys')
    if (not isinstance(bucket_ids, list) or len(bucket_ids) != 1
            or type(bucket_ids[0]) is not int or bucket_ids[0] <= 0
            or not isinstance(scope_keys, list) or len(scope_keys) != 1
            or not isinstance(scope_keys[0], str) or not 1 <= len(scope_keys[0]) <= 128):
        raise QuotaExceeded('quota_unavailable')
    buckets = QuotaBucket.objects
    if lock:
        buckets = buckets.select_for_update()
    bucket = buckets.filter(pk=bucket_ids[0]).first()
    if (bucket is None or not bucket.enabled or bucket.metric != metric
            or bucket.scope_kind != QuotaBucket.Scope.KNOWLEDGE_BASE
            or bucket.scope_key not in {f'kb:{knowledge_base_id}', f'knowledge_base:{knowledge_base_id}'}
            or not isinstance(bucket.window_key, str) or not 1 <= len(bucket.window_key) <= 32
            or '@' in bucket.window_key
            or scope_keys[0] != f'{bucket.scope_key}@{bucket.window_key}'):
        raise QuotaExceeded('quota_unavailable')
    return reservation


def reserve_quota(*, metric, amount, bucket_keys, idempotency_key, metadata=None):
    """Atomically reserve *amount* against every named bucket.

    Missing or disabled configuration fails closed with ``quota_unavailable``.
    Repeating a key with the same metric, amount and buckets returns the original row.
    """
    _positive_int(amount, 'amount')
    if not isinstance(idempotency_key, str) or not idempotency_key or len(idempotency_key) > 200:
        raise ValueError('Invalid quota idempotency key')
    keys = _bucket_keys(bucket_keys)
    if metadata is not None and not isinstance(metadata, dict):
        raise ValueError('metadata must be an object')
    with transaction.atomic():
        # The unique key arbitrates even when concurrent callers target
        # different buckets. Claim/lock the reservation before any bucket,
        # matching usage-confirmation/release lock order. An unsuccessful reservation
        # rolls back this provisional row with the surrounding transaction.
        existing, created = QuotaReservation.objects.select_for_update().get_or_create(
            idempotency_key=idempotency_key,
            defaults={'metric': metric, 'amount': amount,
                      'bucket_ids': [], 'metadata': metadata or {}})
        if not created:
            if existing.metric != metric or existing.amount != amount:
                raise QuotaConflict('Quota idempotency key was reused')
            # A retry is bound to the same scope set as the first attempt.
            # Retired buckets remain identifiable for a retry. A missing or
            # different scope must never impersonate the original request.
            requested_ids = [bucket.pk for bucket in _find_buckets(
                metric, keys, include_disabled=True)]
            if sorted(requested_ids) != sorted(existing.bucket_ids or []):
                raise QuotaConflict('Quota idempotency scope was reused')
            return existing
        buckets = _find_buckets(metric, keys, lock=True)
        for bucket in buckets:
            if bucket.reserved + bucket.consumed + amount > bucket.limit:
                raise QuotaExceeded('quota_exceeded')
        for bucket in buckets:
            bucket.reserved += amount
            bucket.save(update_fields=['reserved', 'updated_at'])
        existing.bucket_ids = [bucket.pk for bucket in buckets]
        existing.save(update_fields=['bucket_ids'])
        return existing


def _locked_reservation(idempotency_key):
    if not isinstance(idempotency_key, str) or not idempotency_key:
        raise ValueError('Invalid quota idempotency key')
    try:
        return QuotaReservation.objects.select_for_update().get(idempotency_key=idempotency_key)
    except QuotaReservation.DoesNotExist as error:
        raise QuotaConflict('Quota reservation not found') from error


def _locked_reservation_buckets(reservation):
    ids = reservation.bucket_ids
    if (not isinstance(ids, list) or not ids or
            any(type(value) is not int or value < 1 for value in ids) or len(set(ids)) != len(ids)):
        raise QuotaExceeded('quota_unavailable')
    buckets = list(QuotaBucket.objects.select_for_update().filter(
        pk__in=ids, metric=reservation.metric, enabled=True).order_by('pk'))
    if len(buckets) != len(ids):
        raise QuotaExceeded('quota_unavailable')
    return buckets


def settle_quota(idempotency_key, *, actual_amount=None):
    """Commit observed usage and release the unused part of a reservation."""
    with transaction.atomic():
        reservation = _locked_reservation(idempotency_key)
        if reservation.state != QuotaReservation.State.RESERVED:
            return reservation
        if actual_amount is None:
            actual_amount = reservation.amount
        if type(actual_amount) is not int or not 0 <= actual_amount <= reservation.amount:
            raise ValueError('actual_amount must be between zero and reserved amount')
        buckets = _locked_reservation_buckets(reservation)
        for bucket in buckets:
            # The reservation itself made this capacity safe.  Keeping this
            # guard catches manual DB edits and fails closed before mutation.
            if bucket.reserved < reservation.amount or bucket.consumed + actual_amount > bucket.limit:
                raise QuotaExceeded('quota_unavailable')
        for bucket in buckets:
            bucket.reserved -= reservation.amount
            bucket.consumed += actual_amount
            bucket.save(update_fields=['reserved', 'consumed', 'updated_at'])
        reservation.actual_amount = actual_amount
        reservation.state = QuotaReservation.State.SETTLED
        reservation.settled_at = timezone.now()
        reservation.save(update_fields=['actual_amount', 'state', 'settled_at'])
        return reservation


def release_quota(idempotency_key):
    """Release a pending reservation; repeated calls are harmless."""
    with transaction.atomic():
        reservation = _locked_reservation(idempotency_key)
        if reservation.state != QuotaReservation.State.RESERVED:
            return reservation
        buckets = _locked_reservation_buckets(reservation)
        if any(bucket.reserved < reservation.amount for bucket in buckets):
            raise QuotaExceeded('quota_unavailable')
        for bucket in buckets:
            bucket.reserved -= reservation.amount
            bucket.save(update_fields=['reserved', 'updated_at'])
        reservation.state = QuotaReservation.State.RELEASED
        reservation.settled_at = timezone.now()
        reservation.save(update_fields=['state', 'settled_at'])
        return reservation


def quota_threshold(used, limit):
    if limit <= 0 or used * 100 >= limit * 95:
        return 'critical'
    if used * 100 >= limit * 90:
        return 'high'
    if used * 100 >= limit * 80:
        return 'warning'
    return 'normal'


def quota_snapshot(*, metric, bucket_keys):
    """Return a bounded read model suitable for operations dashboards."""
    keys = _bucket_keys(bucket_keys)
    buckets = _find_buckets(metric, keys)
    rows = tuple({
        'id': bucket.pk, 'scope_key': bucket.scope_key, 'window_key': bucket.window_key,
        'limit': bucket.limit, 'reserved': bucket.reserved, 'consumed': bucket.consumed,
        'used': bucket.reserved + bucket.consumed,
    } for bucket in buckets)
    # A reservation must fit every bucket; the most constrained bucket drives
    # the displayed threshold and action.
    current = max(rows, key=lambda row: (row['used'] / row['limit']) if row['limit'] else 1)
    return QuotaSnapshot(used=current['used'], limit=current['limit'],
                         reserved=sum(row['reserved'] for row in rows),
                         consumed=sum(row['consumed'] for row in rows),
                         threshold=quota_threshold(current['used'], current['limit']),
                         buckets=rows).as_dict()
