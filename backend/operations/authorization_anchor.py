"""Offline verification of independently signed authorization checkpoints.

The caller supplies deployment-managed trust material, never a web request.
This inspector cannot sign checkpoints, reset fences or authorize writes.
"""
import base64
import hashlib
import json
import logging
from datetime import datetime, timedelta
from threading import Lock
from time import monotonic

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from django.db import transaction
from django.utils import timezone

from knowledge_bases.audit_chain import CHAIN_VERSION, _payload, event_digest
from knowledge_bases.models import AccessChange, OrganizationAccessChange, ProjectAccessChange
from knowledge_bases.recovery import recovery_operator
from .recovery_execution import _offline


_SEEN_SEQUENCES = {}
_SEQUENCE_LOCK = Lock()
_MODELS = {'organization': OrganizationAccessChange, 'project': ProjectAccessChange,
           'knowledge_base': AccessChange}
_IDENTITY_FIELDS = {'deployment_id', 'dataset_id', 'scope', 'scope_id', 'chain_generation', 'key_id'}
_PAYLOAD_FIELDS = _IDENTITY_FIELDS | {
    'format_version', 'chain_version', 'seal_sequence', 'first_event_id', 'last_event_id',
    'event_count', 'tail_digest', 'sequence_digest', 'scope_policy_version', 'first_policy_version', 'last_policy_version',
    'verified_through_at', 'issued_at'}


class AnchorVerificationError(ValueError):
    """An untrusted, inconsistent or incomplete checkpoint cannot be accepted."""


class AnchorGenerationAdvanced(AnchorVerificationError):
    """A correctly authenticated in-flight generation lost to a newer reader."""

    def __init__(self, report=None):
        # Only _verify_anchor_snapshot attaches this after its full prefix
        # inspection. The online group still checks every other pinned scope.
        self.report = report
        super().__init__('anchor_generation_advanced')


def _sequence_snapshot():
    with _SEQUENCE_LOCK:
        return dict(_SEEN_SEQUENCES)


def _check_sequences(records, observation, *, record=False):
    """Never lower a watermark; distinguish an already-old pin from a race."""
    with _SEQUENCE_LOCK:
        advanced = False
        updates = []
        for expected, sequence, fingerprint in records:
            identity = tuple(expected[field] for field in (
                'deployment_id', 'dataset_id', 'scope', 'scope_id', 'chain_generation'))
            observed = observation.get(identity)
            current = _SEEN_SEQUENCES.get(identity)
            if observed and (observed[0] > sequence
                             or observed[0] == sequence and observed[1] != fingerprint):
                raise AnchorVerificationError('anchor_replay_detected')
            if current:
                if current[0] == sequence and current[1] != fingerprint:
                    raise AnchorVerificationError('anchor_replay_detected')
                if current[0] > sequence:
                    advanced = True
            if record:
                updates.append((identity, (sequence, fingerprint)))
        # A hard error in any scope wins over an otherwise benign advancement.
        if advanced:
            raise AnchorGenerationAdvanced()
        _SEEN_SEQUENCES.update(updates)


def _check_sequence(expected, sequence, fingerprint, observation, *, record=False):
    _check_sequences(((expected, sequence, fingerprint),), observation, record=record)


def _unique_pairs(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise AnchorVerificationError('anchor_duplicate_field')
        value[key] = item
    return value


def _utc(value):
    try:
        if not isinstance(value, str) or len(value) > 40:
            raise ValueError
        moment = datetime.fromisoformat(value)
        if moment.utcoffset() != timedelta(0):
            raise ValueError
        return moment
    except (TypeError, ValueError):
        raise AnchorVerificationError('anchor_invalid_utc_time') from None


def _read_envelope(raw, public_key, expected, minimum_sequence):
    if (not isinstance(raw, bytes) or not 1 <= len(raw) <= 65536
            or not isinstance(public_key, bytes) or not 1 <= len(public_key) <= 8192
            or not isinstance(expected, dict) or set(expected) != _IDENTITY_FIELDS
            or type(minimum_sequence) is not int or minimum_sequence < 1):
        raise AnchorVerificationError('anchor_trust_configuration_invalid')
    for key in _IDENTITY_FIELDS - {'scope_id'}:
        value = expected[key]
        if (not isinstance(value, str) or not value.strip() or len(value) > 128
                or any(ord(character) < 32 or ord(character) == 127 for character in value)):
            raise AnchorVerificationError('anchor_trust_configuration_invalid')
    if type(expected['scope_id']) is not int or expected['scope_id'] < 1 or expected['scope'] not in _MODELS:
        raise AnchorVerificationError('anchor_trust_configuration_invalid')
    try:
        envelope = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_pairs)
        if not isinstance(envelope, dict) or set(envelope) != {'payload', 'signature'}:
            raise ValueError
        payload = envelope['payload']
        if not isinstance(payload, dict) or set(payload) != _PAYLOAD_FIELDS:
            raise ValueError
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                               separators=(',', ':'), allow_nan=False).encode('utf-8')
        key = load_pem_public_key(public_key)
        if not isinstance(key, Ed25519PublicKey):
            raise ValueError
        signature = base64.b64decode(envelope['signature'], validate=True)
        key.verify(signature, canonical)
    except (ValueError, TypeError, UnicodeError, RecursionError, InvalidSignature):
        raise AnchorVerificationError('anchor_source_authentication_failed') from None
    if (any(type(payload[key]) is not type(expected[key]) or payload[key] != expected[key]
            for key in _IDENTITY_FIELDS)
            or type(payload['format_version']) is not int or payload['format_version'] != 1
            or payload['chain_version'] != CHAIN_VERSION):
        raise AnchorVerificationError('anchor_identity_mismatch')
    if (type(payload['seal_sequence']) is not int or payload['seal_sequence'] < minimum_sequence
            or type(payload['event_count']) is not int or payload['event_count'] < 0
            or type(payload['scope_policy_version']) is not int or payload['scope_policy_version'] < 1):
        raise AnchorVerificationError('anchor_sequence_or_count_invalid')
    fields = ('first_event_id', 'last_event_id', 'first_policy_version', 'last_policy_version')
    if payload['event_count'] == 0:
        if (any(payload[field] is not None for field in fields)
                or payload['tail_digest'] != '' or payload['sequence_digest'] != ''):
            raise AnchorVerificationError('anchor_empty_baseline_invalid')
    elif (any(type(payload[field]) is not int or payload[field] < 1 for field in fields)
            or payload['first_event_id'] > payload['last_event_id']
            or payload['first_policy_version'] > payload['last_policy_version']
            or payload['scope_policy_version'] != payload['last_policy_version']
            or any(not isinstance(payload[field], str) or len(payload[field]) != 64
                   or any(character not in '0123456789abcdef' for character in payload[field])
                   for field in ('tail_digest', 'sequence_digest'))):
        raise AnchorVerificationError('anchor_prefix_metadata_invalid')
    return payload, hashlib.sha256(canonical).hexdigest()


def _inspect_chain_events(events, resource, payload, *, max_events, deadline, cutoff,
                          verification_cutoff=None):
    """Pure fold shared by locked online reads and the isolated MVCC signer."""
    if resource.policy_version < payload['scope_policy_version']:
        raise AnchorVerificationError('anchor_policy_rollback')
    previous = ''
    version = resource.audit_start_version
    count = 0
    previous_id = 0
    snapshot = hashlib.sha256()
    for event in events:
        if monotonic() >= deadline or count >= max_events:
            raise AnchorVerificationError('anchor_inspection_incomplete')
        count += 1
        if (version < 1 or event.policy_version != version or event.previous_digest != previous
                or event.pk <= previous_id):
            raise AnchorVerificationError('anchor_current_chain_corrupt')
        digest = event_digest(**_payload(scope=payload['scope'], scope_id=resource.pk,
            actor_id=event.actor_id, subject_id=event.subject_id, policy_version=event.policy_version,
            action=event.action, details=event.details, previous_digest=previous, created_at=event.created_at))
        if digest != event.event_digest:
            raise AnchorVerificationError('anchor_current_chain_corrupt')
        snapshot.update(f'{event.pk}:{digest};'.encode('ascii'))
        if count <= payload['event_count'] and event.created_at > cutoff + timedelta(seconds=5):
            raise AnchorVerificationError('anchor_cutoff_precedes_events')
        if verification_cutoff is not None and event.created_at > verification_cutoff + timedelta(seconds=5):
            raise AnchorVerificationError('anchor_cutoff_precedes_events')
        if count == 1 and payload['event_count'] and (
                event.pk != payload['first_event_id'] or event.policy_version != payload['first_policy_version']):
            raise AnchorVerificationError('anchor_prefix_mismatch')
        if count == 1 and not payload['event_count']:
            creation_action = {'organization': 'organization_create', 'project': 'project_create',
                               'knowledge_base': 'library_create'}[payload['scope']]
            if not (event.policy_version == payload['scope_policy_version'] + 1
                    or payload['scope_policy_version'] == 1 and event.policy_version == 1
                    and event.action == creation_action):
                raise AnchorVerificationError('anchor_empty_baseline_discontinuity')
        if count == payload['event_count'] and (
                event.pk != payload['last_event_id'] or event.policy_version != payload['last_policy_version']
                or digest != payload['tail_digest'] or snapshot.hexdigest() != payload['sequence_digest']):
            raise AnchorVerificationError('anchor_prefix_mismatch')
        previous = digest
        previous_id = event.pk
        version += 1
    if count < payload['event_count']:
        raise AnchorVerificationError('anchor_sealed_prefix_truncated')
    if (count and version - 1 != resource.policy_version
            or not count and (resource.audit_start_version != 0
                              or resource.policy_version != payload['scope_policy_version'])):
        raise AnchorVerificationError('anchor_current_chain_corrupt')
    return count, previous, resource.audit_start_version, resource.policy_version, snapshot.hexdigest()


def _inspect_chain(model, resource, payload, *, max_events, deadline, cutoff, nowait=False):
    # The online/offline verifier keeps its existing locks. Only the separate
    # deployment signer supplies ordinary SELECT events to the pure fold above.
    rows = model.objects.select_for_update(nowait=nowait).filter(
        **{payload['scope'] + '_id': resource.pk}).order_by('policy_version', 'pk')
    return _inspect_chain_events(rows.iterator(chunk_size=100), resource, payload,
        max_events=max_events, deadline=deadline, cutoff=cutoff)


@transaction.atomic
def _verify_anchor_snapshot(raw, public_key, *, expected, minimum_sequence,
                            max_age_seconds=900, max_events=10000, budget_seconds=10,
                            nowait=False, _sequence_observation=None):
    """Shared bounded inspector; callers separately enforce operator/action policy."""
    if (type(max_age_seconds) is not int or not 1 <= max_age_seconds <= 86400
            or type(max_events) is not int or not 1 <= max_events <= 10000
            or type(budget_seconds) is not int or not 1 <= budget_seconds <= 30):
        raise AnchorVerificationError('anchor_inspection_bounds_invalid')
    deadline = monotonic() + budget_seconds
    observation = _sequence_snapshot() if _sequence_observation is None else _sequence_observation
    expected = dict(expected) if isinstance(expected, dict) else expected
    payload, fingerprint = _read_envelope(raw, public_key, expected, minimum_sequence)
    cutoff, issued = _utc(payload['verified_through_at']), _utc(payload['issued_at'])
    now = timezone.now()
    if cutoff > issued or issued > now + timedelta(seconds=5) or cutoff > now + timedelta(seconds=5):
        raise AnchorVerificationError('anchor_clock_invalid')
    advanced = False
    try:
        _check_sequence(expected, payload['seal_sequence'], fingerprint, observation)
    except AnchorGenerationAdvanced:
        # Losing to a newer reader does not prove this older prefix is sound.
        # Keep the original locked inspection and let any hard error win.
        advanced = True
    model = _MODELS[payload['scope']]
    resource_model = model._meta.get_field(payload['scope']).remote_field.model
    resource = resource_model.objects.select_for_update(nowait=nowait).filter(pk=payload['scope_id']).first()
    if resource is None:
        raise AnchorVerificationError('anchor_scope_unavailable')
    first = _inspect_chain(model, resource, payload, max_events=max_events, deadline=deadline, cutoff=cutoff, nowait=nowait)
    resource.refresh_from_db()
    second = _inspect_chain(model, resource, payload, max_events=max_events, deadline=deadline, cutoff=cutoff, nowait=nowait)
    if first != second or monotonic() >= deadline:
        raise AnchorVerificationError('anchor_snapshot_changed_or_incomplete')
    # A higher signature becomes the process watermark only after its complete
    # chain inspection succeeds. The mutex never spans the database scan.
    try:
        _check_sequence(expected, payload['seal_sequence'], fingerprint, observation, record=not advanced)
    except AnchorGenerationAdvanced:
        advanced = True
    age = max(0, (timezone.now() - cutoff).total_seconds())
    report = {'status': 'matched' if age <= max_age_seconds else 'stale',
            'prefix_verified': True, 'seal_sequence': payload['seal_sequence'],
            'sealed_event_count': payload['event_count'], 'current_event_count': first[0],
            'verified_through_at': payload['verified_through_at'], 'age_seconds': age,
            'max_age_seconds': max_age_seconds, 'minimum_sequence': minimum_sequence,
            'anchor_sha256': fingerprint, 'traffic_permitted': False, 'high_risk_write_permitted': False,
            'limitations': ['deployment_trust_and_minimum_sequence_supplied_by_operator',
                            'unsealed_tail_not_externally_protected', 'cross_process_replay_floor_requires_independent_storage',
                            'online_action_gate_not_connected', 'deployment_fencing_unverified']}
    if advanced:
        raise AnchorGenerationAdvanced(report)
    return report


@transaction.atomic
def verify_authorization_anchor(actor, raw, public_key, *, expected, minimum_sequence,
                                max_age_seconds=900, max_events=10000, budget_seconds=10):
    """Offline operator report; success never authorizes traffic release."""
    observation = _sequence_snapshot()
    _offline()
    operator = recovery_operator(actor)
    expected = dict(expected) if isinstance(expected, dict) else expected
    report = _verify_anchor_snapshot(raw, public_key, expected=expected,
        minimum_sequence=minimum_sequence, max_age_seconds=max_age_seconds,
        max_events=max_events, budget_seconds=budget_seconds, _sequence_observation=observation)
    _offline()
    recovery_operator(actor)
    # Operator revalidation can take time: recheck the process high-water mark.
    _check_sequence(expected, report['seal_sequence'], report['anchor_sha256'], observation)
    logging.getLogger(__name__).info('authorization_anchor_checked actor_id=%s scope=%s scope_id=%s sequence=%s',
        operator.pk, expected['scope'], expected['scope_id'], report['seal_sequence'])
    return report
