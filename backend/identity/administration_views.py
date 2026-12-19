"""Explicit administrator user directory, including application tombstones."""
from django.contrib.auth import get_user_model
from django.db.models import Exists, OuterRef, Q
from django.http import JsonResponse
from django.views.decorators.http import require_GET

from documents.workspace_directory import _admit, _parameters, _read_boundary
from documents.workspace import _audit
from .administration import current_administrator
from .group_creation import can_create_group
from .models import AdministratorBinding, UserDeletion
from .display import user_label


def require_workspace_administrator(actor):
    _admit(actor)
    administrator = current_administrator(actor)
    if administrator is None:
        raise PermissionError('Current administrator required')
    return administrator


def _user_page(query, limit, offset):
    users = list(query.order_by('pk')[offset:offset + limit + 1])
    return {'results': [
        {'id': user.pk, 'username': user.username,
         'display_name': user_label(user),
         'active': user.is_active, 'deleted': user.management_deleted,
         'revision': getattr(getattr(user, 'identitystate', None), 'revision', None),
         'role': 'admin' if user.management_administrator else 'user',
         'can_create_group': can_create_group(user)}
        for user in users[:limit]],
        'limit': limit, 'offset': offset, 'has_next': len(users) > limit}


@_read_boundary
@require_GET
def management_users(request):
    administrator = require_workspace_administrator(request.user)
    parameters = _parameters(request)
    _audit(administrator, 'manage_users', target_type='users')
    query = get_user_model().objects.select_related('identitystate').annotate(
        management_deleted=Exists(UserDeletion.objects.filter(user_id=OuterRef('pk'))),
        management_administrator=Exists(AdministratorBinding.objects.filter(pk=1, user_id=OuterRef('pk'))))
    if parameters['q']:
        term = parameters['q']
        query = query.filter(Q(username__icontains=term) | Q(first_name__icontains=term)
                             | Q(last_name__icontains=term))
    result = _user_page(query, parameters['limit'], parameters['offset'])
    require_workspace_administrator(request.user)
    if _user_page(query, parameters['limit'], parameters['offset']) != result:
        raise PermissionError('User directory changed during read')
    require_workspace_administrator(request.user)
    return JsonResponse(result)
