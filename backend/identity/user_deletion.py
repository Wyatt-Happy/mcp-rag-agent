"""Transactional application deletion; source assets and stable identities remain."""
import hashlib
import json

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import F, Q

from agents.models import AgentRun
from agents.services import AgentConflict
from conversation.models import ConversationRun
from documents.models import (Document, FileAssignment, GroupFile, GroupInvitation,
                              GroupMembership, WorkspaceGroup)
from documents.workspace import _audit, _available
from knowledge_bases.services import Conflict
from .administration import current_administrator
from .models import IdentityChange, IdentityState, UserDeletion
from .services import change_identity


class DeletionUnavailable(RuntimeError):
    """Required local cancellation could not be completed."""


def _result(row, *, replayed):
    return {'user_id': row.user_id, 'status': 'deleted',
            'identity_revision': row.identity_revision, 'deleted_at': row.deleted_at.isoformat(),
            'replayed': replayed}


def _active_runs(user):
    return (ConversationRun.objects.filter(conversation__owner=user,
                status__in=['queued', 'running', 'awaiting_input']).exists()
            or AgentRun.objects.filter(user=user, status__in=['pending', 'running', 'paused']).exists())


@transaction.atomic
def delete_user(actor, user_id, *, expected_revision, reason, idempotency_key):
    if not _available() or current_administrator(actor) is None:
        raise PermissionError('Current administrator required')
    if (type(user_id) is not int or not 0 < user_id < 2**63
            or type(expected_revision) is not int or not 0 < expected_revision < 2**63
            or not isinstance(reason, str) or not 0 < len(reason.strip()) <= 500
            or not isinstance(idempotency_key, str) or not 0 < len(idempotency_key.strip()) <= 128):
        raise ValueError('Invalid user deletion fields')
    if actor.pk == user_id:
        raise PermissionError('The current administrator cannot delete themselves')
    reason, idempotency_key = reason.strip(), idempotency_key.strip()
    key_digest = hashlib.sha256(idempotency_key.encode('utf-8')).hexdigest()
    request_digest = hashlib.sha256(json.dumps({'user_id': user_id, 'reason': reason,
        'expected_revision': expected_revision}, sort_keys=True, ensure_ascii=False,
        separators=(',', ':')).encode('utf-8')).hexdigest()
    # Consult the persistent key before looking up a new target, including an
    # unknown ID. Recheck under the actor lock to serialize competing requests.
    previous = UserDeletion.objects.filter(actor_id=actor.pk, key_digest=key_digest).first()
    if previous is not None and previous.request_digest != request_digest:
        raise Conflict('User deletion key has different parameters')
    users = {row.pk: row for row in get_user_model().objects.select_for_update().filter(
        pk__in={actor.pk, user_id}).order_by('pk')}
    operator = current_administrator(actor)
    if not _available() or operator is None:
        raise PermissionError('Current administrator required')
    previous = UserDeletion.objects.filter(actor=operator, key_digest=key_digest).first()
    if previous is not None:
        if previous.request_digest != request_digest:
            raise Conflict('User deletion key has different parameters')
        return _result(previous, replayed=True)
    subject = users.get(user_id)
    if subject is None:
        raise get_user_model().DoesNotExist
    if UserDeletion.objects.filter(user=subject).exists():
        raise Conflict('User was already application deleted')
    state = IdentityState.objects.select_for_update().filter(user=subject).first()
    if state is None or state.revision != expected_revision:
        raise Conflict('Identity revision changed')

    # User locks precede group locks, which precede the original library/run
    # cancellation locks. Re-read relationships only after acquiring the groups.
    group_ids = set(WorkspaceGroup.objects.filter(
        Q(creator=subject)
        | Q(pk__in=GroupMembership.objects.filter(user=subject, active=True).values('group_id'))
        | Q(pk__in=GroupInvitation.objects.filter(issued_by=subject, revoked=False).values('group_id'))
    ).values_list('pk', flat=True))
    locked_groups = set(WorkspaceGroup.objects.select_for_update().filter(
        pk__in=group_ids).order_by('pk').values_list('pk', flat=True))
    members = list(GroupMembership.objects.select_for_update().filter(
        user=subject, active=True).order_by('pk'))
    invitations = list(GroupInvitation.objects.select_for_update().filter(
        issued_by=subject, revoked=False).order_by('pk'))
    current_groups = ({row.group_id for row in members} | {row.group_id for row in invitations}
                      | set(WorkspaceGroup.objects.filter(creator=subject).values_list('pk', flat=True)))
    if not current_groups <= locked_groups:
        raise Conflict('User relationship scope changed')
    assignments = list(FileAssignment.objects.select_for_update(of=('self',)).filter(
        user=subject, active=True).order_by('pk').values('pk', 'version__document_id'))
    document_ids = (set(GroupFile.objects.filter(group_id__in=current_groups).values_list(
        'version__document_id', flat=True)) | {row['version__document_id'] for row in assignments})

    if subject.is_active:
        try:
            state = change_identity(actor, subject.pk, active=False,
                                    expected_revision=expected_revision, reason=reason)
        except (PermissionError, ValueError, AgentConflict) as error:
            raise DeletionUnavailable('Required identity cancellation failed') from error
    else:
        # Original cancellation refuses inactive identities. Do not reactivate
        # one or bypass its guards to conceal residual work.
        if _active_runs(subject):
            raise DeletionUnavailable('Inactive identity has unhandled active work')
        state.revision += 1
        state.save(update_fields=['revision'])
        IdentityChange.objects.create(actor=operator, subject=subject, revision=state.revision,
                                      active=False, reason=reason)
    if _active_runs(subject):
        raise DeletionUnavailable('Identity cancellation left active work')
    GroupMembership.objects.filter(pk__in=[row.pk for row in members]).update(
        active=False, revision=F('revision') + 1)
    FileAssignment.objects.filter(pk__in=[row['pk'] for row in assignments]).update(
        active=False, revision=F('revision') + 1)
    GroupInvitation.objects.filter(pk__in=[row.pk for row in invitations]).update(
        revoked=True, revision=F('revision') + 1)
    WorkspaceGroup.objects.filter(pk__in=current_groups).update(revision=F('revision') + 1)
    Document.objects.filter(pk__in=document_ids).update(workspace_revision=F('workspace_revision') + 1)
    _audit(operator, 'delete_user', target_type='user', target_id=subject.pk,
           revision=state.revision, reason=reason)
    row = UserDeletion.objects.create(user=subject, actor=operator, reason=reason,
        identity_revision=state.revision, key_digest=key_digest, request_digest=request_digest)
    return _result(row, replayed=False)
