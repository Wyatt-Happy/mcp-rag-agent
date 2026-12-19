"""Administrator group lifecycle changes with retained assets and membership."""
from django.db import transaction
from django.db.models import F
from identity.administration_views import require_workspace_administrator
from knowledge_bases.services import Conflict
from .group_requests import _text
from .group_membership_requests import _identifier
from .models import Document, GroupFile, WorkspaceGroup
from .workspace import _audit, _operator


def _group(group_id, revision):
    group = WorkspaceGroup.objects.select_for_update().filter(pk=group_id).first()
    if group is None or group.is_system:
        raise PermissionError('Ordinary group required')
    if group.revision != revision:
        raise Conflict('Group revision changed')
    return group


def _changed(group):
    group.revision += 1
    group.save(update_fields=['active', 'revision'])
    Document.objects.filter(pk__in=GroupFile.objects.filter(group=group).values(
        'version__document_id')).update(workspace_revision=F('workspace_revision') + 1)


@transaction.atomic
def set_group_active(actor, group_id, *, active, expected_revision, reason):
    require_workspace_administrator(actor)
    for value in (group_id, expected_revision):
        _identifier(value)
    if type(active) is not bool:
        raise ValueError('Boolean group state required')
    reason = _text(reason, 500, required=True)
    subject = _operator(actor)
    require_workspace_administrator(actor)
    group = _group(group_id, expected_revision)
    group.active = active
    _changed(group)
    _audit(subject, 'set_group_active', group=group, target_type='group', target_id=group.pk,
           revision=group.revision, reason=reason)
    return group
