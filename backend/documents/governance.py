"""Retention and legal-hold controls for immutable document versions.

The retention record is deliberately kept on ``DocumentVersion`` so callers
cannot delete an immutable source while consulting a separate, stale policy
row.  Updating it is an optimistic, audited transaction.  This module does
not grant access and is intentionally independent from publication status.
"""
from __future__ import annotations

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from knowledge_bases.services import visible_to
from knowledge_bases.models import KnowledgeBase

from .models import DocumentEvent, DocumentVersion


class GovernanceConflict(Exception):
    """The caller's governance revision is stale."""


class RetentionBlocked(Exception):
    """A physical deletion is prohibited by retention or legal hold."""


def _positive_int(value):
    return type(value) is int and value > 0


def _validate_retention_until(value):
    if value is not None and (
        not hasattr(value, 'tzinfo') or not timezone.is_aware(value)
    ):
        raise ValueError('retention_until must be timezone-aware')
    return value


def _validate_reason(reason):
    if not isinstance(reason, str) or len(reason) > 500:
        raise ValueError('Invalid legal-hold reason')
    return reason.strip()


@transaction.atomic
def set_retention_policy(actor, version_id, expected_revision, *,
                         retention_until=None, legal_hold=False, reason=''):
    """Set retention/legal-hold state with scope and revision checks.

    Managers may set an ordinary retention date.  Enabling or releasing a
    legal hold is a security action and therefore requires ``manage_acl``.
    Every transition emits a durable document outbox event in the same
    transaction; a stale revision cannot overwrite a newer decision.
    """
    if (not _positive_int(version_id) or not _positive_int(expected_revision)
            or type(legal_hold) is not bool):
        raise ValueError('Invalid governance update')
    retention_until = _validate_retention_until(retention_until)
    reason = _validate_reason(reason)
    candidate = DocumentVersion.objects.filter(pk=version_id).values('document__knowledge_base_id').first()
    if candidate is None:
        raise DocumentVersion.DoesNotExist
    # Scope mutations use the same library lock as grant/revoke operations.
    KnowledgeBase.objects.select_for_update().get(pk=candidate['document__knowledge_base_id'])
    version = (DocumentVersion.objects.select_for_update()
               .select_related('document__knowledge_base')
               .filter(pk=version_id).first())
    if version is None:
        raise DocumentVersion.DoesNotExist
    library_id = version.document.knowledge_base_id
    can_manage_acl = visible_to(actor, 'manage_acl').filter(pk=library_id).exists()
    # Security administrators own the higher-risk governance action but do
    # not inherit ordinary document read/write rights; allow them to manage
    # the retention record explicitly without widening document visibility.
    can_manage = (visible_to(actor, 'manage').filter(pk=library_id).exists()
                  or can_manage_acl)
    changing_hold = legal_hold != version.legal_hold
    hold_action = version.legal_hold or legal_hold
    if not can_manage or (hold_action and not can_manage_acl):
        raise PermissionDenied('Governance update is not permitted')
    if version.governance_revision != expected_revision:
        raise GovernanceConflict('Governance revision changed')
    if getattr(version, 'deletion_request', None) is not None and version.deletion_request.status == 'core_purged':
        raise GovernanceConflict('Source has already been purged')
    if legal_hold and not reason:
        raise ValueError('Legal hold reason is required')
    if version.legal_hold and not legal_hold and not reason:
        raise ValueError('Legal hold release reason is required')

    now = timezone.now()
    version.retention_until = retention_until
    version.legal_hold = legal_hold
    if legal_hold:
        version.legal_hold_reason = reason
        version.legal_hold_set_by = actor
        version.legal_hold_set_at = now
    else:
        version.legal_hold_reason = ''
        version.legal_hold_set_by = None
        version.legal_hold_set_at = None
    version.governance_revision += 1
    version.save(update_fields=[
        'retention_until', 'legal_hold', 'legal_hold_reason',
        'legal_hold_set_by', 'legal_hold_set_at', 'governance_revision',
    ])
    DocumentEvent.objects.create(
        event_key=f'governance:{version.pk}:{version.governance_revision}',
        event_type='document_governance',
        version=version,
        payload={
            'actor_id': actor.pk,
            'revision': version.governance_revision,
            'retention_until': retention_until.isoformat() if retention_until else None,
            'legal_hold': legal_hold,
            'reason': reason,
        },
    )
    return version


def acknowledge_governance_event(event):
    """Validate a historical notification without reapplying its old policy."""
    payload = event.payload
    if (not isinstance(payload, dict) or not _positive_int(payload.get('revision'))
            or type(payload.get('legal_hold')) is not bool):
        raise ValueError('Invalid governance event')
    revision = DocumentVersion.objects.filter(pk=event.version_id).values_list('governance_revision', flat=True).first()
    if revision is None or payload['revision'] > revision:
        raise ValueError('Governance event is ahead of source truth')
    # Retention does not alter read/publication permissions. Source truth was
    # committed with this outbox row; duplicate/older notifications have no
    # projection side effects and must never reinstate an earlier legal hold.


def ensure_version_deletable(version_id, *, at=None):
    """Return a locked version inside the caller's deletion transaction."""
    if not _positive_int(version_id):
        raise ValueError('Invalid document version')
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError('Deletion check requires an active transaction')
    moment = at or timezone.now()
    if not hasattr(moment, 'tzinfo') or not timezone.is_aware(moment):
        raise ValueError('at must be timezone-aware')
    version = DocumentVersion.objects.select_for_update().filter(pk=version_id).first()
    if version is None:
        raise DocumentVersion.DoesNotExist
    if version.legal_hold:
        raise RetentionBlocked('legal_hold')
    if version.retention_until is not None and version.retention_until > moment:
        raise RetentionBlocked('retention_period')
    return version
