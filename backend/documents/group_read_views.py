"""Ordinary group detail and member reads, without management side effects."""
from functools import wraps

from django.contrib.auth import get_user_model
from django.db.models import Exists, OuterRef, Q
from django.http import JsonResponse
from django.views.decorators.http import require_GET

from conversation.project_workspaces import _group_versions
from identity.administration import current_administrator
from knowledge_bases.authorization_query import _active_expiry
from .models import GroupMembership, WorkspaceGroup
from .group_member_removal import member_removal_actions
from .workspace import _subjects, visible_file_versions
from .workspace_directory import group_counts
from .workspace_directory import _admit, _parameters, _read_boundary
from identity.display import user_label


class GroupReadUnavailable(Exception):
    """Missing and invisible group targets have the same response."""


def _group_read_boundary(view):
    @wraps(view)
    def guarded(request, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except GroupReadUnavailable:
            return JsonResponse({'detail': 'Group not available'}, status=404)
    return _read_boundary(guarded)


def _readable_group(actor, group_id):
    membership = GroupMembership.objects.filter(
        group_id=OuterRef('pk'), user_id=actor.pk, active=True).filter(_active_expiry())
    group = WorkspaceGroup.objects.filter(pk=group_id, active=True).annotate(
        directory_member=Exists(membership)).filter(
        Q(creator_id=actor.pk) | Q(directory_member=True)).filter(is_system=False).first()
    if group is None:
        raise GroupReadUnavailable()
    return group


def _group_signature(group):
    return (group.pk, group.name, group.revision, group.is_system,
            group.creator_id, group.directory_member)


def _detail(actor, group):
    creator = group.creator_id == actor.pk
    administrator = current_administrator(actor) is not None
    actions = []
    if group.is_system:
        if administrator:
            actions.append('manage_files')
    else:
        if administrator or creator:
            actions.extend(('invite', 'manage_files'))
        if group.directory_member and not creator:
            actions.append('request_leave')
    versions = visible_file_versions(actor, purpose='qa')
    return {'id': group.pk, 'name': group.name, 'revision': group.revision,
            'is_system': group.is_system, 'is_creator': creator,
            'allowed_actions': actions,
            'qa_available': _group_versions(actor, group.pk, versions).exists(),
            **group_counts(actor, [group])[group.pk]}


def _member_page(group, *, limit, offset):
    users = get_user_model().objects.filter(is_active=True, identitystate__revision__gte=1)
    if not group.is_system:
        membership = GroupMembership.objects.filter(
            group_id=group.pk, user_id=OuterRef('pk'), active=True).filter(_active_expiry())
        users = users.annotate(group_member=Exists(membership)).filter(
            Q(pk=group.creator_id) | Q(group_member=True))
    rows = []
    eligible = 0
    # linear lifecycle scan; a cross-database set predicate is a
    # separate successor if roster scale makes this a measured bottleneck.
    for user in users.order_by('pk').iterator(chunk_size=100):
        # Fresh candidates carry none of the requesting Session's revisions.
        if not _subjects(user).exists():
            continue
        if eligible >= offset:
            rows.append({'user_id': user.pk,
                         'display_name': user_label(user),
                         'is_creator': user.pk == group.creator_id})
            if len(rows) > limit:
                break
        eligible += 1
    return rows


@_group_read_boundary
@require_GET
def group_detail(request, group_id):
    actor = request.user
    _admit(actor)
    if request.GET or request.body:
        raise ValueError('Invalid group detail parameters')
    group = _readable_group(actor, group_id)
    result = _detail(actor, group)
    response = JsonResponse(result)
    _admit(actor)
    current = _readable_group(actor, group_id)
    if (_group_signature(current) != _group_signature(group)
            or _detail(actor, current) != result):
        raise PermissionError('Group changed during read')
    if _group_signature(_readable_group(actor, group_id)) != _group_signature(group):
        raise PermissionError('Group changed during read')
    _admit(actor)
    return response


@_group_read_boundary
@require_GET
def group_memberships(request, group_id):
    actor = request.user
    _admit(actor)
    if set(request.GET) - {'limit', 'offset'}:
        raise ValueError('Invalid group member parameters')
    parameters = _parameters(request)
    limit, offset = parameters['limit'], parameters['offset']
    group = _readable_group(actor, group_id)
    rows = _member_page(group, limit=limit, offset=offset)
    for row in rows:
        row['allowed_actions'] = member_removal_actions(actor, group, row['user_id'])
    response = JsonResponse({'results': rows[:limit], 'limit': limit,
                             'offset': offset, 'has_next': len(rows) > limit})
    _admit(actor)
    current = _readable_group(actor, group_id)
    current_rows = _member_page(current, limit=limit, offset=offset)
    for row in current_rows:
        row['allowed_actions'] = member_removal_actions(actor, current, row['user_id'])
    if (_group_signature(current) != _group_signature(group) or current_rows != rows):
        raise PermissionError('Group members changed during read')
    if _group_signature(_readable_group(actor, group_id)) != _group_signature(group):
        raise PermissionError('Group changed during read')
    _admit(actor)
    return response
