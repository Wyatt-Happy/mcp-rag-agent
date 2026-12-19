"""Empty system group preparation, called only inside first installation."""
from django.db import transaction

from identity.administration import current_administrator
from .models import WorkspaceGroup
from .workspace import _audit


def prepare_installation_group(subject):
    if (not transaction.get_connection().in_atomic_block
            or current_administrator(subject) is None):
        raise PermissionError('Installation administrator required')
    groups = list(WorkspaceGroup.objects.select_for_update().filter(is_system=True))
    if len(groups) > 1:
        raise ValueError('System group configuration is inconsistent')
    if groups:
        return groups[0], False
    group = WorkspaceGroup.objects.create(
        name='工作区', creator=None, is_system=True, active=True,
        sharing_clearance=0, revision=1)
    _audit(subject, 'installation_group', group=group, target_type='workspace_group',
           target_id=group.pk, revision=group.revision, reason='First installation prepared an empty system group')
    return group, True
