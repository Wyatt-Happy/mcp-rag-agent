import hashlib
import json
import math
from datetime import datetime, timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from knowledge_bases.models import KnowledgeBase
from knowledge_bases.services import visible_to
from identity.models import IdentityState
from operations.models import QuotaBucket, QuotaReservation
from operations.quota import (
    QuotaError, QuotaExceeded, _bound_kb_quota_reservation, _find_buckets,
    release_quota, reserve_quota, settle_quota,
)
from .models import AgentRun, AgentToolCall
from .tools import ToolCall, validate_tool_call


class AgentConflict(Exception):
    pass


def _agent_quota_key(run):
    return f'agent:run:{run.pk}:generation:1:model_tokens'


def _agent_quota_is_configured():
    return QuotaBucket.objects.filter(metric=QuotaBucket.Metric.MODEL_TOKENS).exists()


def _agent_quota_required():
    return _agent_quota_is_configured() or not settings.LOCAL_MODE


def _agent_quota_keys(knowledge_base_id):
    short_key = f'kb:{knowledge_base_id}'
    long_key = f'knowledge_base:{knowledge_base_id}'
    day = timezone.now().date().isoformat()
    rows = QuotaBucket.objects.filter(
        metric=QuotaBucket.Metric.MODEL_TOKENS,
        enabled=True, scope_key__in=(short_key, long_key))
    configured = {(row.scope_key, row.window_key) for row in rows}
    for scope in (short_key, long_key):
        if (scope, day) in configured:
            return [f'{scope}@{day}']
    if (short_key, 'lifetime') in configured:
        return [f'{short_key}@lifetime']
    if (long_key, 'lifetime') in configured:
        return [f'{long_key}@lifetime']
    return [f'{short_key}@lifetime']


@transaction.atomic
def _reserve_agent_quota(run):
    if not _agent_quota_required():
        return None
    buckets = _find_buckets(QuotaBucket.Metric.MODEL_TOKENS, _agent_quota_keys(run.knowledge_base_id))
    if len(buckets) != 1 or buckets[0].scope_kind != QuotaBucket.Scope.KNOWLEDGE_BASE:
        raise QuotaExceeded('quota_unavailable')
    keys = [f'{bucket.scope_key}@{bucket.window_key}' for bucket in buckets]
    reservation = reserve_quota(
        metric=QuotaBucket.Metric.MODEL_TOKENS, amount=int(run.max_tokens),
        bucket_keys=keys,
        idempotency_key=_agent_quota_key(run),
        metadata={
            'scope_keys': keys,
            'run_id': run.pk, 'knowledge_base_id': run.knowledge_base_id,
            'max_tokens': int(run.max_tokens),
        })
    if reservation.state != QuotaReservation.State.RESERVED:
        raise QuotaExceeded('quota_unavailable')
    return _agent_reservation(run)


def _agent_reservation(run):
    reservation = _bound_kb_quota_reservation(
        idempotency_key=_agent_quota_key(run), metric=QuotaBucket.Metric.MODEL_TOKENS,
        amount=run.max_tokens, knowledge_base_id=run.knowledge_base_id,
        owner={'run_id': run.pk, 'knowledge_base_id': run.knowledge_base_id,
               'max_tokens': run.max_tokens}, lock=True)
    if (type(run.token_count) is not int or run.token_count < 0
            or reservation.state == QuotaReservation.State.RELEASED and run.token_count != 0
            or reservation.state == QuotaReservation.State.SETTLED
            and reservation.actual_amount != min(run.token_count, run.max_tokens)):
        raise QuotaExceeded('quota_unavailable')
    return reservation


@transaction.atomic
def _require_agent_quota(run):
    if not _agent_quota_required():
        return None
    try:
        reservation = _agent_reservation(run)
    except QuotaError as error:
        raise AgentConflict('Agent budget unavailable') from error
    if (reservation is None or reservation.metric != QuotaBucket.Metric.MODEL_TOKENS
            or reservation.amount != int(run.max_tokens)
            or reservation.state != QuotaReservation.State.RESERVED):
        raise AgentConflict('Agent budget unavailable')
    return reservation


@transaction.atomic
def _release_agent_quota(run):
    if not _agent_quota_required():
        return None
    reservation = _agent_reservation(run)
    if reservation is None or reservation.state != QuotaReservation.State.RESERVED:
        return reservation
    # Cancellation returns only unused capacity. A planner may already have
    # conservatively booked tokens before its upstream request was interrupted.
    if run.token_count:
        return settle_quota(reservation.idempotency_key,
                            actual_amount=min(int(run.token_count), reservation.amount))
    return release_quota(reservation.idempotency_key)


@transaction.atomic
def _settle_agent_quota(run):
    if not _agent_quota_required():
        return None
    reservation = _agent_reservation(run)
    if reservation is None or reservation.state == QuotaReservation.State.RELEASED:
        raise AgentConflict('Agent budget unavailable')
    if reservation.state == QuotaReservation.State.RESERVED:
        return settle_quota(reservation.idempotency_key,
                            actual_amount=min(int(run.token_count), reservation.amount))
    return reservation


def expire_runs(*, limit=100):
    """Close overdue durable runs without replaying uncertain model/tool work."""
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError('Expiry batch must be between 1 and 1000')
    cutoff = timezone.now()
    active = (AgentRun.Status.PENDING, AgentRun.Status.RUNNING, AgentRun.Status.PAUSED)
    eligible = (Q(status__in=active, deadline_at__lte=cutoff)
                | Q(status__in=[AgentRun.Status.CANCELLED, AgentRun.Status.FAILED],
                    quota_reconciliation_pending=True))
    candidates = list(AgentRun.objects.filter(eligible)
                      .order_by('deadline_at', 'pk').values_list('pk', flat=True)[:limit])
    expired = 0
    for run_id in candidates:
        with transaction.atomic():
            run = AgentRun.objects.select_for_update().filter(
                eligible, pk=run_id).first()
            if run is None:
                continue
            if run.quota_reconciliation_pending:
                reservation = _agent_reservation(run)
                if (reservation is None or reservation.metric != QuotaBucket.Metric.MODEL_TOKENS
                        or reservation.amount != run.max_tokens):
                    raise AgentConflict('Agent budget unavailable')
            _release_agent_quota(run)
            if run.status in {AgentRun.Status.CANCELLED, AgentRun.Status.FAILED}:
                run.quota_reconciliation_pending = False
                run.save(update_fields=['quota_reconciliation_pending', 'updated_at'])
                expired += 1
                continue
            run.status = AgentRun.Status.FAILED
            run.workflow_result = {}
            run.checkpoint = {}
            run.checkpoint_sources_known = False
            run.save(update_fields=['status', 'workflow_result', 'checkpoint',
                                    'checkpoint_sources_known', 'updated_at'])
            AgentToolCall.objects.filter(run=run, status=AgentToolCall.Status.AUTHORIZED).update(
                status=AgentToolCall.Status.FAILED, result={},
                error_code='run_deadline_exceeded', completed_at=cutoff)
            expired += 1
    return expired


def _positive_int(value, maximum):
    return type(value) is int and 0 < value <= maximum


def _key(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise ValueError('Invalid idempotency key')
    return value.strip()


def _active_user(user):
    return (getattr(user, 'is_authenticated', False)
            and getattr(user, 'is_active', False)
            and _positive_int(getattr(user, 'pk', None), 2**63 - 1))


def _lock_actor(user):
    subject = get_user_model().objects.select_for_update().filter(
        pk=getattr(user, 'pk', None), is_active=True).first()
    if subject is None:
        raise PermissionError('Current identity is required')
    state, _created = IdentityState.objects.get_or_create(user=subject)
    if hasattr(user, '_identity_revision') and user._identity_revision != state.revision:
        raise PermissionError('Current identity is required')
    return state.revision


def _json(value):
    def reject(item):
        if isinstance(item, dict):
            return any(not isinstance(key, str) or reject(child)
                       for key, child in item.items())
        if isinstance(item, list):
            return any(reject(child) for child in item)
        return type(item) not in (str, int, float, bool, type(None)) or (
            type(item) is float and not math.isfinite(item))

    if not isinstance(value, dict) or reject(value):
        raise ValueError('Checkpoint must be a JSON object')
    encoded = json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False)
    if len(encoded.encode()) > 65536:
        raise ValueError('Checkpoint is too large')
    return encoded


def _fingerprint(value):
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


@transaction.atomic
def dispatch_run(user, knowledge_base_id, *, policy_version, idempotency_key,
                 max_steps, max_calls, max_tokens, deadline_at, request_context=None):
    if (not _active_user(user)
            or not _positive_int(knowledge_base_id, 2**63 - 1)
            or not _positive_int(policy_version, 2**63 - 1)
            or not _positive_int(max_steps, 64)
            or not _positive_int(max_calls, 32)
            or not _positive_int(max_tokens, 1_000_000)
            or not isinstance(deadline_at, datetime)
            or timezone.is_naive(deadline_at) or deadline_at <= timezone.now()
            or deadline_at > timezone.now() + timedelta(hours=24)):
        raise ValueError('Invalid agent run')
    key = _key(idempotency_key)
    identity_revision = _lock_actor(user)
    library = KnowledgeBase.objects.select_for_update().filter(pk=knowledge_base_id).first()
    if (not library or library.policy_version != policy_version
            or not visible_to(user, 'read').filter(pk=knowledge_base_id).exists()):
        raise PermissionError('Current authorization is required')
    request = {
        'knowledge_base_id': knowledge_base_id, 'policy_version': policy_version,
        'max_steps': max_steps, 'max_calls': max_calls, 'max_tokens': max_tokens,
        'deadline_at': deadline_at.isoformat(),
    }
    if request_context is not None:
        request['context'] = json.loads(_json(request_context))
    fingerprint = _fingerprint(request)
    existing = AgentRun.objects.select_for_update().filter(
        user=user, idempotency_key=key).first()
    if existing:
        if existing.content_retired_at is not None or existing.identity_revision != identity_revision:
            raise PermissionError('Agent content is no longer available')
        if existing.request_fingerprint != fingerprint:
            raise AgentConflict('Idempotency key was used for another run')
        return existing
    run = AgentRun.objects.create(
        user=user, knowledge_base=library, policy_version=policy_version,
        identity_revision=identity_revision,
        idempotency_key=key, request_fingerprint=fingerprint,
        max_steps=max_steps, max_calls=max_calls, max_tokens=max_tokens,
        deadline_at=deadline_at,
        checkpoint_sources_known=True,
    )
    try:
        _reserve_agent_quota(run)
    except QuotaError as error:
        raise AgentConflict('Agent budget unavailable') from error
    return run


def _lock_run(run_id, user, expected_policy_version):
    if (not _active_user(user) or not _positive_int(run_id, 2**63 - 1)
            or not _positive_int(expected_policy_version, 2**63 - 1)):
        raise PermissionError('Current authorization is required')
    identity_revision = _lock_actor(user)
    candidate = AgentRun.objects.filter(pk=run_id, user=user).first()
    if not candidate:
        raise PermissionError('Current authorization is required')
    library = KnowledgeBase.objects.select_for_update().filter(pk=candidate.knowledge_base_id).first()
    run = AgentRun.objects.select_for_update().get(pk=candidate.pk)
    if (run.identity_revision != identity_revision
            or run.content_retired_at is not None or not library or run.policy_version != expected_policy_version
            or library.policy_version != expected_policy_version
            or not visible_to(user, 'read').filter(pk=run.knowledge_base_id).exists()):
        raise PermissionError('Current authorization is required')
    return run


def _ensure_active(run):
    if run.status not in {AgentRun.Status.PENDING, AgentRun.Status.RUNNING, AgentRun.Status.PAUSED}:
        raise ValueError('Agent run is not active')


def advance_run(run_id, user, *, expected_policy_version, checkpoint,
                steps=0, calls=0, tokens=0):
    encoded_checkpoint = _json(checkpoint)
    increments = ((steps, 64), (calls, 32), (tokens, 1_000_000))
    if any(type(value) is not int or value < 0 or value > maximum
           for value, maximum in increments):
        raise ValueError('Invalid agent usage')
    if calls:
        raise ValueError('Tool calls must pass through authorize_tool_call')
    expired = False
    with transaction.atomic():
        run = _lock_run(run_id, user, expected_policy_version)
        _ensure_active(run)
        _require_agent_quota(run)
        if run.deadline_at <= timezone.now():
            run.status = AgentRun.Status.FAILED
            _release_agent_quota(run)
            run.save(update_fields=['status', 'updated_at'])
            expired = True
        else:
            totals = (run.step_count + steps, run.call_count + calls, run.token_count + tokens)
            reserved_steps = AgentToolCall.objects.filter(run=run, status='authorized').count()
            if (totals[0] + reserved_steps > run.max_steps or totals[1] > run.max_calls
                    or totals[2] > run.max_tokens):
                raise ValueError('Agent budget exceeded')
            run.step_count, run.call_count, run.token_count = totals
            run.checkpoint = json.loads(encoded_checkpoint)
            run.checkpoint_sources_known = (not checkpoint or (
                set(checkpoint) == {'last_tool_call_id', 'status'}
                and type(checkpoint['last_tool_call_id']) is int
                and checkpoint['status'] == 'completed'
                and AgentToolCall.objects.filter(pk=checkpoint['last_tool_call_id'], run=run,
                                                status='completed', source_version_ids__isnull=False).exists()))
            run.status = AgentRun.Status.RUNNING
            run.save(update_fields=[
                'step_count', 'call_count', 'token_count', 'checkpoint',
                'status', 'updated_at', 'checkpoint_sources_known',
            ])
    if expired:
        raise ValueError('Agent run deadline exceeded')
    return run


@transaction.atomic
def cancel_run(run_id, user, *, defer_quota=False):
    if not _active_user(user) or not _positive_int(run_id, 2**63 - 1):
        raise PermissionError('Current identity is required')
    _lock_actor(user)
    run = AgentRun.objects.select_for_update().filter(pk=run_id, user=user).first()
    if not run:
        raise PermissionError('Current identity is required')
    if run.status == AgentRun.Status.CANCELLED:
        return run
    if run.status in {AgentRun.Status.COMPLETED, AgentRun.Status.FAILED}:
        raise ValueError('Finished agent run cannot be cancelled')
    run.status, run.cancelled_at = AgentRun.Status.CANCELLED, timezone.now()
    try:
        _require_agent_quota(run)
        _release_agent_quota(run)
    except (QuotaError, AgentConflict) as error:
        if not defer_quota:
            raise AgentConflict('Agent budget unavailable') from error
        # Identity revocation must commit even when the accounting dependency
        # is unavailable. The durable flag keeps cancelled runs discoverable.
        run.quota_reconciliation_pending = True
    run.save(update_fields=['status', 'cancelled_at', 'quota_reconciliation_pending', 'updated_at'])
    return run


def complete_run(run_id, user, *, expected_policy_version):
    expired = False
    with transaction.atomic():
        run = _lock_run(run_id, user, expected_policy_version)
        _ensure_active(run)
        if run.deadline_at <= timezone.now():
            run.status, expired = AgentRun.Status.FAILED, True
            _release_agent_quota(run)
        else:
            _settle_agent_quota(run)
            run.status = AgentRun.Status.COMPLETED
        run.save(update_fields=['status', 'updated_at'])
    if expired:
        raise ValueError('Agent run deadline exceeded')
    return run


def authorize_tool_call(run_id, user, call, *, expected_policy_version,
                        idempotency_key, audience='mcp-rag'):
    key = _key(idempotency_key)
    expired = False
    with transaction.atomic():
        run = _lock_run(run_id, user, expected_policy_version)
        _ensure_active(run)
        _require_agent_quota(run)
        if run.deadline_at <= timezone.now():
            run.status = AgentRun.Status.FAILED
            _release_agent_quota(run)
            run.save(update_fields=['status', 'updated_at'])
            expired = True
        else:
            scope = frozenset({f'kb:{run.knowledge_base_id}'})
            if not validate_tool_call(call, audience=audience, scope=scope):
                raise PermissionError('Tool call is not permitted')
            digest = _fingerprint({'name': call.name, 'arguments': call.arguments})
            existing = AgentToolCall.objects.select_for_update().filter(
                run=run, idempotency_key=key).first()
            if existing:
                if existing.name != call.name or existing.arguments_digest != digest:
                    raise AgentConflict('Idempotency key was used for another tool call')
                return existing
            if run.call_count >= run.max_calls:
                raise ValueError('Agent tool-call budget exceeded')
            reserved_steps = AgentToolCall.objects.filter(run=run, status='authorized').count()
            if run.step_count + reserved_steps >= run.max_steps:
                raise ValueError('Agent step budget exceeded')
            sequence = run.call_count + 1
            invocation = AgentToolCall.objects.create(
                run=run, idempotency_key=key, name=call.name,
                arguments_digest=digest, sequence=sequence,
            )
            run.call_count, run.status = sequence, AgentRun.Status.RUNNING
            run.save(update_fields=['call_count', 'status', 'updated_at'])
    if expired:
        raise ValueError('Agent run deadline exceeded')
    return invocation
