"""Explicit administrative group directory and membership projections."""
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods
from django.views.decorators.csrf import csrf_protect
from knowledge_bases.services import Conflict
from conversation.views import _json_body

from identity.administration_views import require_workspace_administrator
from .models import GroupMembership
from .group_read_views import _member_page
from .group_member_removal import member_removal_actions
from .workspace import manageable_groups
from .workspace_directory import _parameters, _read_boundary
from identity.display import user_label


def _metadata(group):
    return {'id': group.pk, 'name': group.name, 'creator_id': group.creator_id,
            'creator_name': user_label(group.creator) if group.creator_id is not None else None,
            'is_system': group.is_system, 'active': group.active,
            'sharing_clearance': group.sharing_clearance, 'revision': group.revision}


def _page(query, limit, offset):
    rows = list(query.order_by('pk')[offset:offset + limit + 1])
    return {'results': [_metadata(row) for row in rows[:limit]], 'limit': limit,
            'offset': offset, 'has_next': len(rows) > limit}


@_read_boundary
@require_GET
def management_groups(request):
    require_workspace_administrator(request.user)
    parameters = _parameters(request)
    query = manageable_groups(request.user)
    if parameters['q']:
        query = query.filter(name__icontains=parameters['q'])
    result = _page(query, parameters['limit'], parameters['offset'])
    require_workspace_administrator(request.user)
    if _page(query, parameters['limit'], parameters['offset']) != result:
        raise PermissionError('Group directory changed during read')
    require_workspace_administrator(request.user)
    return JsonResponse(result)


@_read_boundary
@csrf_protect
@require_http_methods(['GET', 'PATCH'])
def management_group_detail(request, group_id):
    require_workspace_administrator(request.user)
    if request.method == 'PATCH':
        from .group_administration import set_group_active
        data = _write_body(request, {'active', 'expected_revision', 'reason'})
        try:
            group = set_group_active(request.user, group_id, **data)
        except Conflict:
            return JsonResponse({'detail': 'Group revision changed'}, status=409)
        return JsonResponse(_metadata(group))
    if request.GET or request.body:
        raise ValueError('Group detail accepts no parameters')
    query = manageable_groups(request.user).filter(pk=group_id)
    group = query.first()
    if group is None:
        return JsonResponse({'detail': 'Group unavailable'}, status=404)
    result = _metadata(group)
    require_workspace_administrator(request.user)
    current = query.first()
    if current is None or _metadata(current) != result:
        raise PermissionError('Group changed during read')
    require_workspace_administrator(request.user)
    return JsonResponse(result)


def _write_body(request, fields):
    data = _json_body(request)
    if request.GET or not isinstance(data, dict) or set(data) != fields:
        raise ValueError('Invalid group administration fields')
    return data


def _members(actor, group, limit, offset):
    if group.is_system:
        rows = _member_page(group, limit=limit, offset=offset)
        return {'results': [dict(row, active=True, clearance=None, expires_at=None,
                                 revision=None, implicit=True, allowed_actions=[]) for row in rows[:limit]],
                'limit': limit, 'offset': offset, 'has_next': len(rows) > limit}
    rows = list(GroupMembership.objects.filter(group=group).select_related('user')
                .order_by('user_id')[offset:offset + limit + 1])
    return {'results': [{'user_id': row.user_id,
                         'display_name': user_label(row.user),
                         'is_creator': row.user_id == group.creator_id,
                         'active': row.active, 'clearance': row.clearance,
                         'expires_at': row.expires_at.isoformat() if row.expires_at else None,
                         'revision': row.revision, 'implicit': False,
                         'allowed_actions': member_removal_actions(actor, group, row.user_id)
                            if row.active and (row.expires_at is None or row.expires_at > timezone.now()) else []}
                        for row in rows[:limit]],
            'limit': limit, 'offset': offset, 'has_next': len(rows) > limit}


@_read_boundary
@require_GET
def management_group_members(request, group_id):
    require_workspace_administrator(request.user)
    if set(request.GET) - {'limit', 'offset'}:
        raise ValueError('Invalid membership parameters')
    parameters = _parameters(request)
    query = manageable_groups(request.user).filter(pk=group_id)
    group = query.first()
    if group is None:
        return JsonResponse({'detail': 'Group unavailable'}, status=404)
    result = _members(request.user, group, parameters['limit'], parameters['offset'])
    require_workspace_administrator(request.user)
    current = query.first()
    if current is None or _metadata(current) != _metadata(group) or _members(
            request.user, current, parameters['limit'], parameters['offset']) != result:
        raise PermissionError('Group membership changed during read')
    require_workspace_administrator(request.user)
    return JsonResponse(result)
