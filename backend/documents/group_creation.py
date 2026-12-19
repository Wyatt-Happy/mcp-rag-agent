"""Qualified direct creation; never records an administrator approval."""
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import F

from identity.group_creation import can_create_group
from identity.models import IdentityState
from knowledge_bases.services import Conflict
from .group_requests import _digest, _initial_versions, _text, _versions
from .models import DirectGroupCreation, Document, GroupFile, GroupMembership, WorkspaceGroup
from .workspace import _audit, _operator
from .workspace_directory import _admit


def _creation_result(row, *, replayed):
    return {'group_id': row.group_id, 'name': row.name, 'creator_id': row.creator_id,
            'sharing_clearance': 0, 'version_ids': row.version_ids,
            'created_at': row.created_at.isoformat(), 'replayed': replayed}


def create_group(actor, name, version_ids, *, idempotency_key, reason=''):
    name = name.strip() if isinstance(name, str) else name
    name, reason = _text(name, 200, required=True), _text(reason, 500)
    # Files can be shared after creation, so a group may start empty (user decision 2026-10-30).
    version_ids = _versions(version_ids, allow_empty=True)
    key = _text(idempotency_key, 128, required=True)
    digest = _digest({'name': name, 'version_ids': version_ids, 'reason': reason})
    _admit(actor)
    try:
        with transaction.atomic():
            subject = _operator(actor)
            state = IdentityState.objects.select_for_update().filter(user=subject).first()
            if state is None or not can_create_group(actor):
                raise PermissionError('Group creation qualification required')
            previous = DirectGroupCreation.objects.filter(creator=subject, request_key=key).first()
            if previous is not None:
                if previous.request_digest != digest:
                    raise Conflict('Creation key has different parameters')
                _admit(actor)
                return _creation_result(previous, replayed=True)
            versions = _initial_versions(actor, version_ids, clearance=0)
            group = WorkspaceGroup.objects.create(name=name, creator=subject, sharing_clearance=0)
            GroupMembership.objects.create(group=group, user=subject, clearance=0)
            GroupFile.objects.bulk_create([GroupFile(group=group, version=version, added_by=subject,
                origin='owner_share', reason=reason) for version in versions])
            Document.objects.filter(pk__in={version.document_id for version in versions}).update(
                workspace_revision=F('workspace_revision') + 1)
            receipt = DirectGroupCreation.objects.create(creator=subject, group=group, name=name,
                version_ids=version_ids, request_key=key, request_digest=digest, reason=reason)
            _audit(subject, 'create_group', group=group, target_type='workspace_group',
                   target_id=group.pk, revision=group.revision, reason=reason)
            _admit(actor)
            if not can_create_group(actor):
                raise PermissionError('Group creation qualification changed')
            _initial_versions(actor, version_ids, clearance=0)
            return _creation_result(receipt, replayed=False)
    except IntegrityError as error:
        raise Conflict('Group creation conflicted') from error
    except OperationalError as error:
        code = getattr(error.__cause__, 'sqlite_errorcode', None)
        if type(code) is int and code & 255 in {5, 6}:
            raise Conflict('Group creation conflicted') from error
        raise
