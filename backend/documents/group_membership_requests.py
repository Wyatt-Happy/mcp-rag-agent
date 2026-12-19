"""Invitation codes, joining with a code and leaving; both take effect at once (2026-10-29)."""
import hashlib
import secrets
from datetime import datetime, timedelta

from django.db import transaction
from django.db.models import F
from django.db.models.functions import Now
from django.utils import timezone

from identity.administration import current_administrator
from knowledge_bases.authorization_query import _active_expiry
from knowledge_bases.services import Conflict
from .group_requests import _digest, _text
from .models import (Document, GroupFile, GroupInvitation, GroupMembership,
                     GroupMembershipRequest, WorkspaceGroup)
from .workspace import _audit, _operator


def _identifier(value):
    if type(value) is not int or not 0 < value < 2**63:
        raise ValueError('Positive workspace identifier required')


def _locked_group(group_id):
    group = WorkspaceGroup.objects.select_for_update().filter(pk=group_id, active=True).first()
    if group is None or group.is_system:
        raise PermissionError('Ordinary active group required')
    return group


def _manager(actor, group):
    administrator = current_administrator(actor)
    if administrator is None and group.creator_id != actor.pk:
        raise PermissionError('Current group creator or administrator required')
    return administrator


@transaction.atomic
def issue_group_invitation(actor, group_id, *, expected_revision, expires_at=None, max_uses=1):
    _identifier(group_id)
    _identifier(expected_revision)
    if type(max_uses) is not int or not 1 <= max_uses <= 100:
        raise ValueError('Invalid invitation use limit')
    now = timezone.now()
    if expires_at is None:
        expires_at = now + timedelta(hours=24)
    if (not isinstance(expires_at, datetime) or not timezone.is_aware(expires_at)
            or not now < expires_at <= now + timedelta(hours=24)):
        raise ValueError('Invitation must expire within 24 hours')
    subject = _operator(actor)
    group = _locked_group(group_id)
    _manager(actor, group)
    if group.revision != expected_revision:
        raise Conflict('Group revision changed')
    token = secrets.token_urlsafe(32)
    row = GroupInvitation.objects.create(group=group, issued_by=subject,
        token_digest=hashlib.sha256(token.encode('ascii')).hexdigest(), expires_at=expires_at,
        max_uses=max_uses)
    group.revision += 1
    group.save(update_fields=['revision'])
    _audit(subject, 'issue_group_invitation', group=group, target_type='group_invitation',
           target_id=row.pk, revision=row.revision)
    return row, token


@transaction.atomic
def revoke_group_invitation(actor, group_id, invitation_id, *, expected_revision, reason=''):
    for value in (group_id, invitation_id, expected_revision):
        _identifier(value)
    reason = _text(reason, 500)
    subject = _operator(actor)
    group = _locked_group(group_id)
    _manager(actor, group)
    row = GroupInvitation.objects.select_for_update().filter(pk=invitation_id, group=group).first()
    if row is None:
        raise PermissionError('Invitation unavailable')
    if row.revision != expected_revision:
        raise Conflict('Invitation revision changed')
    if row.revoked:
        return row
    row.revoked = True
    row.revision += 1
    row.save(update_fields=['revoked', 'revision'])
    group.revision += 1
    group.save(update_fields=['revision'])
    _audit(subject, 'revoke_group_invitation', group=group, target_type='group_invitation',
           target_id=row.pk, revision=row.revision, reason=reason)
    return row


@transaction.atomic
def request_group_membership(actor, group_id, *, kind, idempotency_key,
                             invitation_token=None, reason=''):
    _identifier(group_id)
    if kind not in ('join', 'leave') or kind == 'leave' and invitation_token is not None:
        raise ValueError('Invalid membership request type')
    if kind == 'join' and invitation_token is None:
        # Nobody reviews requests any more: joining needs the creator's invitation code.
        raise PermissionError('Invitation code required')
    key, reason = _text(idempotency_key, 128, required=True), _text(reason, 500)
    token_digest = None
    if invitation_token is not None:
        if not isinstance(invitation_token, str) or not 32 <= len(invitation_token) <= 128:
            raise ValueError('Invalid invitation token')
        token_digest = hashlib.sha256(invitation_token.encode('utf-8')).hexdigest()
    digest = _digest({'group_id': group_id, 'kind': kind, 'reason': reason, 'token_digest': token_digest})
    subject = _operator(actor)
    row = GroupMembershipRequest.objects.select_for_update().filter(
        applicant=subject, kind=kind, request_key=key).first()
    if row is not None:
        if row.request_digest != digest:
            raise Conflict('Request key belongs to different membership parameters')
        return row
    group = _locked_group(group_id)
    if group.creator_id == subject.pk:
        raise PermissionError('Group creator must arrange administrator transfer or closure first')
    members = GroupMembership.objects.filter(group=group, user=subject)
    member = members.select_for_update().first()
    active = members.filter(active=True).filter(_active_expiry()).exists()
    if kind == 'join' and active:
        raise Conflict('Already an active group member')
    if kind == 'leave' and not active:
        raise PermissionError('Active group membership required')
    if GroupMembershipRequest.objects.filter(applicant=subject, group=group, kind=kind, status='pending').exists():
        raise Conflict('A membership request is already pending')
    invitation = None
    if token_digest is not None:
        invitation = GroupInvitation.objects.select_for_update().filter(
            group=group, token_digest=token_digest, revoked=False,
            expires_at__gt=Now(), uses__lt=F('max_uses')).first()
        if invitation is None:
            raise PermissionError('Invitation unavailable')
        # Uses are a counter, not an edit to the revocation policy revision.
        invitation.uses += 1
        invitation.save(update_fields=['uses'])
    row = GroupMembershipRequest.objects.create(group=group, kind=kind, applicant=subject,
        invitation=invitation, membership_revision=member.revision if member is not None else 0,
        request_key=key, request_digest=digest, reason=reason)
    _audit(subject, 'request_group_membership', group=group, target_type='group_membership_request',
           target_id=row.pk, revision=row.revision, reason=reason)
    if invitation is not None:
        _admit_invited(row, group, subject, member, invitation)
    elif kind == 'leave':
        _leave_now(row, group, subject, member)
    return row


def _leave_now(row, group, applicant, member):
    """Leaving needs nobody's approval (user decision 2026-10-29): the member leaves at once."""
    member.active = False
    member.revision += 1
    member.save(update_fields=['active', 'revision'])
    group.revision += 1
    group.save(update_fields=['revision'])
    Document.objects.filter(pk__in=GroupFile.objects.filter(group=group).values(
        'version__document_id')).update(workspace_revision=F('workspace_revision') + 1)
    row.status, row.decided_by, row.decided_at, row.decision_reason = 'approved', applicant, timezone.now(), '本人退出'
    row.decision_key = f'leave:{row.pk}'
    row.decision_digest = _digest({'request_id': row.pk, 'kind': 'leave', 'decision': 'approve'})
    row.revision += 1
    row.notification_pending, row.notification_revision = True, row.revision
    row.save(update_fields=['status', 'decided_by', 'decided_at', 'decision_reason', 'decision_key',
                            'decision_digest', 'revision', 'notification_pending', 'notification_revision'])
    _audit(applicant, 'decide_group_membership', group=group, target_type='group_membership_request',
           target_id=row.pk, revision=row.revision, reason='本人退出')


def _admit_invited(row, group, applicant, member, invitation):
    """An invitation code is the creator's decision (user decision 2026-10-29): the holder
    joins at once with the group's sharing ceiling, recorded as decided by the issuer."""
    clearance = group.sharing_clearance
    if member is None:
        GroupMembership.objects.create(group=group, user=applicant, clearance=clearance)
    else:
        member.active, member.clearance, member.expires_at = True, clearance, None
        member.revision += 1
        member.save(update_fields=['active', 'clearance', 'expires_at', 'revision'])
    group.revision += 1
    group.save(update_fields=['revision'])
    Document.objects.filter(pk__in=GroupFile.objects.filter(group=group).values(
        'version__document_id')).update(workspace_revision=F('workspace_revision') + 1)
    row.status, row.membership_clearance = 'approved', clearance
    row.decided_by, row.decided_at, row.decision_reason = invitation.issued_by, timezone.now(), '邀请码加入'
    row.decision_key = f'invitation:{invitation.pk}:{row.pk}'
    row.decision_digest = _digest({'request_id': row.pk, 'invitation_id': invitation.pk, 'decision': 'approve',
                                   'membership_clearance': clearance})
    row.revision += 1
    row.notification_pending, row.notification_revision = True, row.revision
    row.save(update_fields=['status', 'membership_clearance', 'decided_by', 'decided_at', 'decision_reason',
                            'decision_key', 'decision_digest', 'revision', 'notification_pending',
                            'notification_revision'])
    _audit(invitation.issued_by, 'decide_group_membership', group=group, target_type='group_membership_request',
           target_id=row.pk, revision=row.revision, reason='邀请码加入')
