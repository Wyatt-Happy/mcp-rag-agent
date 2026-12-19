"""Narrow authenticated HTTP adapter for atomic member/share removal."""
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .group_member_removal import removal_preview, remove_member
from .workspace_views import _boundary, _payload


@api_view(['GET', 'POST'])
@permission_classes([IsAuthenticated])
@_boundary
def member_removal(request, group_id, user_id):
    if request.method == 'GET':
        if request.data or request.query_params.keys() - {'limit', 'offset'} or any(
                len(request.query_params.getlist(key)) != 1 for key in request.query_params):
            raise ValueError('Invalid member removal query')
        return Response(removal_preview(request.user, group_id, user_id,
            limit=int(request.query_params.get('limit', '100')),
            offset=int(request.query_params.get('offset', '0'))))
    if request.query_params:
        raise ValueError('Member removal has no query fields')
    data = _payload(request.data,
        {'expected_group_revision', 'expected_membership_revision', 'files'})
    return Response(remove_member(request.user, group_id, user_id, **data))
