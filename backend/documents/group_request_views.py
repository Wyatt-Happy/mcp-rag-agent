"""Direct group creation and the receipt shown for a join/leave request.

The approval queue, decisions and cancellations were retired on 2026-10-29: joining with an
invitation code and leaving take effect at once; historical approval rows stay in the database.
"""
from functools import wraps

from django.db import DatabaseError
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST

from identity.group_creation_views import group_creation_body
from knowledge_bases.services import Conflict
from .group_creation import create_group
from .workspace_directory import _read_boundary, group_directory_get


def _uncached(view):
    @wraps(view)
    def guarded(request, *args, **kwargs):
        try:
            response = view(request, *args, **kwargs)
        except DatabaseError:
            response = JsonResponse({'detail': 'Group approval state unavailable'}, status=503)
        response['Cache-Control'] = 'no-store'
        return response
    return guarded


def _payload(data, required, optional=()):
    if not isinstance(data, dict) or not required <= data.keys() or data.keys() - required - set(optional):
        raise ValueError('Invalid group approval fields')
    return data


def _membership_metadata(row, actor):
    group = row.group
    return {
        'id': row.pk, 'approval_id': row.pk, 'type': 'group_' + row.kind,
        'status': row.status, 'revision': row.revision, 'group_id': row.group_id,
        'applicant_id': row.applicant_id, 'membership_clearance': row.membership_clearance,
        'notification_pending': row.notification_pending,
        'target_summary': {'group_id': row.group_id, 'group_name': group.name},
        'submitted_at': row.created_at.isoformat(),
        'decided_at': row.decided_at.isoformat() if row.decided_at else None,
        'decider_id': row.decided_by_id, 'reason': row.reason, 'decision_reason': row.decision_reason,
        'allowed_actions': [],
    }


@group_directory_get
@_read_boundary
@require_POST
@csrf_protect
def group_collection(request):
    try:
        data = group_creation_body(request, {'name', 'version_ids', 'idempotency_key'}, {'reason'})
        result = create_group(request.user, data['name'], data['version_ids'],
                              idempotency_key=data['idempotency_key'], reason=data.get('reason', ''))
    except Conflict:
        return JsonResponse({'detail': 'Group creation changed'}, status=409)
    return JsonResponse(result, status=201)
