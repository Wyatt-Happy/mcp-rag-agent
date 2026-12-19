"""Transaction-bound deletion approvals; no worker or file-removal authority."""
from contextlib import contextmanager
from datetime import timedelta
import hashlib

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import connection, transaction
from django.utils import timezone

from . import models
from .governance import GovernanceConflict


DELETION_APPROVAL_ENCODING = 'mra-deletion-reason-v1'
DELETION_APPROVAL_FIELDS = (
    'deletion_id', 'version_id', 'requested_revision', 'actor_id', 'identity_revision',
    'mfa_revision', 'policy_version', 'source_key', 'source_sha256', 'source_size', 'requested_at',
)
DELETION_APPROVAL_CONTEXT_KEYS = tuple('mra.deletion_approval.' + field for field in (
    'subject_id', 'identity_revision', 'mfa_revision', 'version_id', 'requested_revision',
    'recovery_locked', 'authenticated_until',
))


def deletion_reason_sha256(deletion_id, requested_revision, reason):
    if (any(type(value) is not int or not 0 < value < 2**63 for value in (deletion_id, requested_revision))
            or not isinstance(reason, str) or not reason.strip() or len(reason) > 500):
        raise ValueError('Invalid deletion approval reason')
    prefix = f'{DELETION_APPROVAL_ENCODING}:{deletion_id}:{requested_revision}:reason:'
    return hashlib.sha256(prefix.encode('ascii') + reason.encode('utf-8')).hexdigest()


@contextmanager
def deletion_approval_context(actor, version_id, requested_revision):
    if (not isinstance(actor, get_user_model()) or settings.MCP_RAG_RECOVERY_LOCK
            or any(type(value) is not int or not 0 < value < 2**63 for value in (
                actor.pk, getattr(actor, '_identity_revision', None), getattr(actor, '_mfa_revision', None),
                version_id, requested_revision))):
        raise PermissionDenied('Deletion requires authenticated identity and MFA')
    if not connection.in_atomic_block:
        raise GovernanceConflict('Deletion approval requires an enclosing transaction')
    with transaction.atomic():
        if connection.vendor != 'postgresql':
            yield
            return
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_catalog.current_setting(key,true) '
                'FROM pg_catalog.unnest(%s::text[]) AS keys(key)', [list(DELETION_APPROVAL_CONTEXT_KEYS)])
            previous = [row[0] or '' for row in cursor.fetchall()]
            if any(previous):
                raise GovernanceConflict('Deletion approval connection has an existing context')
            values = [str(actor.pk), str(actor._identity_revision), str(actor._mfa_revision),
                      str(version_id), str(requested_revision), '0',
                      (timezone.now() + timedelta(seconds=60)).isoformat()]
            cursor.execute('SELECT pg_catalog.set_config(key,value,true) FROM ROWS FROM '
                '(pg_catalog.unnest(%s::text[]),pg_catalog.unnest(%s::text[])) AS binding(key,value)',
                [list(DELETION_APPROVAL_CONTEXT_KEYS), values])
        yield
        with connection.cursor() as cursor:
            cursor.execute('SELECT pg_catalog.set_config(key,value,true) FROM ROWS FROM '
                '(pg_catalog.unnest(%s::text[]),pg_catalog.unnest(%s::text[])) AS binding(key,value)',
                [list(DELETION_APPROVAL_CONTEXT_KEYS), previous])


def recorded_deletion_approval(operation):
    approval = models.DocumentDeletionApproval.objects.filter(
        deletion_id=operation.pk, requested_revision=operation.requested_revision).first()
    expected = {
        'deletion_id': operation.pk, 'version_id': operation.version_id,
        'requested_revision': operation.requested_revision, 'actor_id': operation.requested_by_id,
        'identity_revision': operation.identity_revision, 'mfa_revision': operation.mfa_revision,
        'policy_version': operation.policy_version, 'source_key': operation.source_key,
        'source_sha256': operation.source_sha256, 'source_size': operation.source_size,
        'requested_at': operation.requested_at,
    }
    if (approval is None or approval.origin not in {'authenticated', 'migration_snapshot'}
            or approval.reason_encoding != DELETION_APPROVAL_ENCODING
            or any(getattr(approval, name) != value for name, value in expected.items()
                   if name != 'mfa_revision' or approval.origin == 'authenticated')
            or approval.reason_sha256 != deletion_reason_sha256(
                operation.pk, operation.requested_revision, operation.reason)
            or approval.origin == 'migration_snapshot' and (approval.mfa_revision is not None
                or approval.previous_revision is not None or approval.continue_retirement_id is not None)):
        raise PermissionDenied('Deletion approval history is unavailable')
    return approval


def current_deletion_approval(operation, *, actor=None):
    approval = recorded_deletion_approval(operation)
    if approval.origin != 'authenticated' or approval.mfa_revision is None:
        raise PermissionDenied('Deletion approval history is unavailable')
    if actor is not None and (approval.actor_id != actor.pk
            or approval.identity_revision != getattr(actor, '_identity_revision', None)
            or approval.mfa_revision != getattr(actor, '_mfa_revision', None)):
        raise PermissionDenied('Deletion approval requires explicit reapproval')
    return approval


def record_deletion_approval(operation, *, previous_revision=None, continue_retirement=None):
    if not connection.in_atomic_block:
        raise GovernanceConflict('Deletion approval requires an enclosing transaction')
    if (operation.mfa_revision is None
            or previous_revision is not None and (
                type(previous_revision) is not int or not 0 < previous_revision < operation.requested_revision)
            or continue_retirement is not None and (
                continue_retirement.deletion_id != operation.pk
                or continue_retirement.version_id != operation.version_id
                or continue_retirement.deletion_revision >= operation.requested_revision
                or continue_retirement.result != 'retired')):
        raise GovernanceConflict('Deletion approval generation changed')
    return models.DocumentDeletionApproval.objects.create(
        deletion_id=operation.pk, version_id=operation.version_id,
        requested_revision=operation.requested_revision, actor_id=operation.requested_by_id,
        identity_revision=operation.identity_revision, mfa_revision=operation.mfa_revision,
        policy_version=operation.policy_version, source_key=operation.source_key,
        source_sha256=operation.source_sha256, source_size=operation.source_size,
        requested_at=operation.requested_at, origin='authenticated', previous_revision=previous_revision,
        continue_retirement=continue_retirement, reason_encoding=DELETION_APPROVAL_ENCODING,
        reason_sha256=deletion_reason_sha256(operation.pk, operation.requested_revision, operation.reason))


def deletion_notification_approval(event, operation, *, retirement=None):
    payload = event.payload
    if (event.event_type != 'document.version.delete_core' or event.version_id != operation.version_id
            or not isinstance(payload, dict)
            or payload.keys() - {'reason'} != {'version_id', 'request_revision', 'actor_id', 'policy_version'}
            or any(type(payload.get(field)) is not int or not 0 < payload[field] < 2**63
                for field in ('version_id', 'request_revision', 'actor_id', 'policy_version'))
            or payload['version_id'] != operation.version_id
            or payload['request_revision'] > operation.requested_revision
            or event.event_key != f'delete-core:{operation.version_id}:{payload["request_revision"]}'):
        raise GovernanceConflict('Deletion notification changed')
    approval = models.DocumentDeletionApproval.objects.filter(
        deletion_id=operation.pk, version_id=operation.version_id,
        requested_revision=payload['request_revision'], actor_id=payload['actor_id'],
        policy_version=payload['policy_version']).first()
    if approval is None or approval.reason_encoding != DELETION_APPROVAL_ENCODING:
        raise GovernanceConflict('Deletion notification approval history is unavailable')
    if retirement is not None:
        if (approval.origin != 'authenticated' or approval.mfa_revision is None
                or approval.continue_retirement_id != retirement.pk
                or retirement.deletion_id != operation.pk or retirement.version_id != operation.version_id
                or approval.requested_revision <= retirement.deletion_revision or 'reason' in payload):
            raise GovernanceConflict('Deletion continuation notification changed')
    elif (approval.continue_retirement_id is not None
            or approval.origin not in {'authenticated', 'migration_snapshot'}):
        raise GovernanceConflict('Deletion notification approval changed')
    if retirement is None:
        try:
            digest = deletion_reason_sha256(operation.pk, approval.requested_revision, payload.get('reason'))
        except ValueError:
            raise GovernanceConflict('Deletion notification reason changed') from None
        if digest != approval.reason_sha256:
            raise GovernanceConflict('Deletion notification reason changed')
    return approval
