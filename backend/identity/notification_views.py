"""Private, uncached approval inbox HTTP boundary."""
from functools import wraps

from django.db import DatabaseError
from django.http import JsonResponse
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from .notifications import mark_notification_read, visible_notifications


def _uncached_notifications(view):
    @wraps(view)
    def guarded(request, *args, **kwargs):
        try:
            response = view(request, *args, **kwargs)
        except DatabaseError:
            response = JsonResponse({'detail': 'Notification state unavailable'}, status=503)
        response['Cache-Control'] = 'no-store'
        return response
    return guarded


def _metadata(row):
    subject = {'group_create': '组创建申请', 'group_join': '入组申请', 'group_leave': '退组申请'}[row.approval_type]
    outcome = {'approved': '已批准', 'rejected': '已驳回'}[row.outcome]
    return {'id': row.pk, 'type': 'approval_result', 'summary': subject + outcome,
            'approval_type': row.approval_type, 'approval_id': row.approval_id,
            'approval_revision': row.approval_revision, 'outcome': row.outcome,
            'created_at': row.created_at.isoformat(),
            'read_at': row.read_at.isoformat() if row.read_at else None}


@_uncached_notifications
@api_view(['GET'])
@permission_classes([IsAuthenticated])
def notification_collection(request):
    try:
        params = request.query_params
        if params.keys() - {'unread', 'limit', 'offset'} or params.get('unread') not in (None, 'true', 'false'):
            raise ValueError
        unread = None if 'unread' not in params else params['unread'] == 'true'
        limit, offset = int(params.get('limit', '30')), int(params.get('offset', '0'))
        if not 1 <= limit <= 100 or not 0 <= offset <= 1000000:
            raise ValueError
        rows = list(visible_notifications(request.user, unread=unread)[offset:offset + limit + 1])
    except (TypeError, ValueError):
        return Response({'detail': 'Invalid notification filters'}, status=400)
    return Response({'results': [_metadata(row) for row in rows[:limit]],
                     'offset': offset, 'limit': limit, 'has_next': len(rows) > limit})


@_uncached_notifications
@api_view(['PUT'])
@permission_classes([IsAuthenticated])
def notification_detail(request, pk):
    try:
        data = request.data
        if not isinstance(data, dict) or set(data) != {'read'} or data['read'] is not True:
            raise ValueError
        row = mark_notification_read(request.user, pk)
    except (TypeError, ValueError):
        return Response({'detail': 'Invalid notification read state'}, status=400)
    except PermissionError:
        return Response({'detail': 'Not found'}, status=404)
    return Response(_metadata(row))
