"""Creator/admin member removal, optionally retaining fewer shares in this group."""
from django.db import transaction
from django.db.models import F

from identity.display import user_label
from knowledge_bases.authorization_query import _active_expiry
from knowledge_bases.services import Conflict
from .group_membership_requests import _identifier, _locked_group, _manager
from .models import Document, DocumentVersion, GroupFile, GroupMembership
from .workspace import _audit, _known_uploads, _operator, remove_group_file


def member_removal_actions(actor, group, user_id):
    from identity.administration import current_administrator
    return ['remove_member'] if (group.active and not group.is_system
        and user_id not in {actor.pk, group.creator_id}
        and (group.creator_id == actor.pk or current_administrator(actor) is not None)) else []


def _target(actor, group_id, user_id):
    for value in (group_id, user_id):
        _identifier(value)
    subject = _operator(actor)
    group = _locked_group(group_id)
    _manager(subject, group)
    if user_id in {subject.pk, group.creator_id}:
        raise PermissionError('The creator and requesting manager cannot be removed')
    member = GroupMembership.objects.select_for_update(of=('self',)).select_related('user').filter(
        group=group, user_id=user_id, active=True).filter(_active_expiry()).first()
    if member is None:
        raise Conflict('Group membership changed')
    return subject, group, member


def _original_shares(group, user_id):
    originals = _known_uploads(DocumentVersion.objects.filter(source_upload__user_id=user_id))
    return GroupFile.objects.filter(group=group, active=True,
        version_id__in=originals.values('pk')).filter(_active_expiry())


@transaction.atomic
def removal_preview(actor, group_id, user_id, *, limit=100, offset=0):
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or not 0 <= offset <= 1_000_000:
        raise ValueError('Invalid removal pagination')
    _, group, member = _target(actor, group_id, user_id)
    query = _original_shares(group, member.user_id)
    total = query.count()
    rows = list(query.select_related('version__document').order_by('pk')[offset:offset + limit])
    return {'group_id': group.pk, 'group_revision': group.revision,
        'member': {'user_id': member.user_id, 'display_name': user_label(member.user),
                   'revision': member.revision},
        'results': [{'id': row.pk, 'document_id': row.version.document_id,
            'version_id': row.version_id, 'name': row.version.document.name,
            'revision': row.revision} for row in rows],
        'limit': limit, 'offset': offset, 'total': total, 'has_next': offset + limit < total}


@transaction.atomic
def remove_member(actor, group_id, user_id, *, expected_group_revision,
                  expected_membership_revision, files):
    for revision in (expected_group_revision, expected_membership_revision):
        _identifier(revision)
    if not isinstance(files, list) or len(files) > 100:
        raise ValueError('At most 100 exact group files can be selected')
    selected = {}
    for item in files:
        if not isinstance(item, dict) or set(item) != {'id', 'expected_revision'}:
            raise ValueError('Exact group file and revision required')
        _identifier(item['id'])
        _identifier(item['expected_revision'])
        if item['id'] in selected:
            raise ValueError('Duplicate group file selection')
        selected[item['id']] = item['expected_revision']
    subject, group, member = _target(actor, group_id, user_id)
    if group.revision != expected_group_revision or member.revision != expected_membership_revision:
        raise Conflict('Group or membership changed')
    rows = list(_original_shares(group, member.user_id).select_for_update(of=('self',))
        .filter(pk__in=selected).order_by('pk'))
    if len(rows) != len(selected) or any(row.revision != selected[row.pk] for row in rows):
        raise Conflict('Selected group files changed')
    # Same group lock as upload/share commits; never acquire the uploader's User
    # lock after it. Lock affected documents in a stable order before any write.
    document_ids = GroupFile.objects.filter(group=group).values('version__document_id')
    list(Document.objects.select_for_update().filter(pk__in=document_ids).order_by('pk'))
    for row in rows:
        remove_group_file(subject, row.pk, expected_revision=row.revision,
            reason='Group manager selected this share while removing its original uploader')
    member.active = False
    member.revision += 1
    member.save(update_fields=['active', 'revision'])
    group.refresh_from_db(fields=['revision'])
    group.revision += 1
    group.save(update_fields=['revision'])
    Document.objects.filter(pk__in=document_ids).update(workspace_revision=F('workspace_revision') + 1)
    _audit(subject, 'remove_group_member', group=group, target_type='group_membership',
        target_id=member.pk, revision=member.revision,
        reason='Group manager removed member; selected shares removed: ' + str(len(rows)))
    return {'group_id': group.pk, 'group_revision': group.revision, 'user_id': member.user_id,
        'membership_revision': member.revision, 'removed_file_ids': [row.pk for row in rows],
        'removed_file_count': len(rows),
        'removed_files': [{'id': row.pk, 'revision': row.revision + 1} for row in rows]}
