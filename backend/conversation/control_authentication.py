"""Authenticate a task-bound control worker with deployment-pinned Ed25519 keys.

No account ID, scope string or Python principal alone authenticates a worker.
The caller supplies the original signed bytes and the task metadata read from
the database. Consumption and idempotent receipts belong to the later fixed
control procedure; this module cannot terminate a run or settle its budget.
"""
import base64
import hashlib
import json
import re
from datetime import timedelta
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from django.conf import settings
from django.db import transaction
from django.utils import timezone

from identity.models import ServiceAccount
from identity.services import authorize_service_account, verify_service_account_audit_chain
from operations.authorization_anchor import AnchorVerificationError, _unique_pairs, _utc
from operations.authorization_gate import AuthorizationAnchorGateError, _read_bounded


CONTROL_TASK_AUTH_FIELDS = (
    'task_id', 'deployment_id', 'service_account_id', 'machine_revision',
    'credential_revision', 'scope', 'action', 'reason_code', 'snapshot_sha256',
)
CONTROL_REASON_CODES = {
    'cancel': ('cancelled', 'identity_disabled', 'access_revoked', 'client_disconnected', 'source_deleted'),
    'fail': ('budget_unavailable', 'model_unavailable', 'invalid_model_response',
             'generation_failed', 'worker_timeout'),
    'settle': ('quota_reconcile',),
}


class ControlAuthenticationError(PermissionError):
    pass


def _control_task_metadata(expected):
    if (not isinstance(expected, dict) or set(expected) != set(CONTROL_TASK_AUTH_FIELDS)
            or any(type(expected[name]) is not int or not 0 < expected[name] < 2**63
                   for name in ('service_account_id', 'machine_revision', 'credential_revision'))
            or not isinstance(expected['deployment_id'], str)
            or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', expected['deployment_id'])
            or not isinstance(expected['scope'], str)
            or not re.fullmatch(r'conversation:run:[1-9][0-9]{0,18}:control', expected['scope'])
            or int(expected['scope'].split(':')[2]) >= 2**63
            or not isinstance(expected['action'], str) or expected['action'] not in CONTROL_REASON_CODES
            or expected['reason_code'] not in CONTROL_REASON_CODES[expected['action']]
            or not isinstance(expected['snapshot_sha256'], str)
            or not re.fullmatch(r'[0-9a-f]{64}', expected['snapshot_sha256'])):
        raise ControlAuthenticationError('conversation_control_task_invalid')
    try:
        if not isinstance(expected['task_id'], str) or str(UUID(expected['task_id'])) != expected['task_id']:
            raise ValueError
    except (ValueError, AttributeError):
        raise ControlAuthenticationError('conversation_control_task_invalid') from None


def _control_trust_entry(deployment_id, key_id):
    try:
        raw = _read_bounded(getattr(settings, 'MCP_RAG_CONVERSATION_CONTROL_TRUST_FILE', ''), 65536)
        trust = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_pairs)
        if (not isinstance(trust, dict) or set(trust) != {'format_version', 'workers'}
                or type(trust['format_version']) is not int or trust['format_version'] != 1
                or not isinstance(trust['workers'], list) or not 1 <= len(trust['workers']) <= 32):
            raise ValueError
        entries = {}
        for entry in trust['workers']:
            if (not isinstance(entry, dict) or set(entry) != {
                    'deployment_id', 'key_id', 'public_key_file', 'service_account_id',
                    'machine_revision', 'credential_revision'}
                    or any(not isinstance(entry[name], str)
                           or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', entry[name])
                           for name in ('deployment_id', 'key_id'))
                    or any(type(entry[name]) is not int or not 0 < entry[name] < 2**63
                           for name in ('service_account_id', 'machine_revision', 'credential_revision'))):
                raise ValueError
            identity = (entry['deployment_id'], entry['key_id'])
            if identity in entries:
                raise ValueError
            entries[identity] = entry
        entry = entries.get((deployment_id, key_id))
        if entry is None:
            raise ValueError
        public_key = _read_bounded(entry['public_key_file'], 8192)
        return entry, public_key
    except (ValueError, TypeError, UnicodeError, RecursionError, AuthorizationAnchorGateError):
        raise ControlAuthenticationError('conversation_control_trust_unavailable') from None


def authenticate_control_worker(raw, *, expected):
    """Verify original bytes and current machine state inside the caller's transaction.

    Trust configuration and public-key paths come only from deployment settings.
    Expected metadata must come from the immutable task, never request JSON.
    Returned metadata contains no question, answer, model configuration or key.
    """
    if not transaction.get_connection().in_atomic_block:
        raise ControlAuthenticationError('conversation_control_requires_transaction')
    _control_task_metadata(expected)
    if not isinstance(raw, bytes) or not 1 <= len(raw) <= 8192:
        raise ControlAuthenticationError('conversation_control_request_invalid')
    try:
        envelope = json.loads(raw.decode('utf-8'), object_pairs_hook=_unique_pairs)
        if not isinstance(envelope, dict) or set(envelope) != {'payload', 'signature'}:
            raise ValueError
        payload = envelope['payload']
        if (not isinstance(payload, dict) or set(payload) != set(CONTROL_TASK_AUTH_FIELDS) | {
                'format_version', 'key_id', 'issued_at', 'expires_at'}
                or type(payload['format_version']) is not int or payload['format_version'] != 1
                or any(type(payload[name]) is not type(value) or payload[name] != value
                       for name, value in expected.items())
                or not isinstance(payload['key_id'], str)
                or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', payload['key_id'])):
            raise ValueError
        entry, public_key = _control_trust_entry(payload['deployment_id'], payload['key_id'])
        if any(entry[name] != expected[name] for name in (
                'service_account_id', 'machine_revision', 'credential_revision')):
            raise ValueError
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                               separators=(',', ':'), allow_nan=False).encode('utf-8')
        key = load_pem_public_key(public_key)
        if not isinstance(key, Ed25519PublicKey) or not isinstance(envelope['signature'], str):
            raise ValueError
        signature = base64.b64decode(envelope['signature'], validate=True)
        key.verify(signature, canonical)
        issued, expires = _utc(payload['issued_at']), _utc(payload['expires_at'])
        now = timezone.now()
        if (not timedelta(0) < expires - issued <= timedelta(seconds=60)
                or issued > now + timedelta(seconds=5) or expires <= now):
            raise ValueError
    except (ValueError, TypeError, UnicodeError, RecursionError, InvalidSignature, AnchorVerificationError):
        raise ControlAuthenticationError('conversation_control_authentication_failed') from None
    # Lock before the existing authorization and chain checks, serializing
    # credential rotation/disable with the ensuing control transaction.
    machine = ServiceAccount.objects.select_for_update().filter(
        pk=expected['service_account_id']).first()
    if machine is None or machine.revision != expected['machine_revision']:
        raise ControlAuthenticationError('conversation_control_machine_changed')
    authorize_service_account(machine.pk, credential_revision=expected['credential_revision'],
                              scope=expected['scope'])
    if not verify_service_account_audit_chain(machine.pk):
        raise ControlAuthenticationError('conversation_control_machine_audit_invalid')
    return {**expected, 'key_id': payload['key_id'],
            'request_sha256': hashlib.sha256(canonical).hexdigest(),
            'authenticated_until': expires.isoformat()}
