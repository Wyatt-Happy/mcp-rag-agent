"""Private inbox projection; a notification never grants business access."""
from django.db import transaction
from django.db.models import Exists
from django.utils import timezone

from documents.workspace import _available, _operator, _subjects
from knowledge_bases.models import KnowledgeBase
from knowledge_bases.services import Conflict
from .models import WorkspaceNotification


def _write_approval_notification(*, user, approval_type, approval_id, approval_revision, outcome):
    if (approval_type not in ('group_create', 'group_join', 'group_leave')
            or outcome not in ('approved', 'rejected') or type(approval_id) is not int
            or not 0 < approval_id < 2**63 or type(approval_revision) is not int
            or not 2 <= approval_revision < 2**63):
        raise ValueError('Invalid approval notification source')
    if (not _available() or not _subjects(user).exists()
            or KnowledgeBase.objects.filter(recovery_authorization_pending=True).exists()):
        raise PermissionError('Notification recipient unavailable')
    row, created = WorkspaceNotification.objects.get_or_create(user=user, approval_type=approval_type,
        approval_id=approval_id, approval_revision=approval_revision, defaults={'outcome': outcome})
    if row.outcome != outcome:
        raise Conflict('Existing notification has a different immutable outcome')
    return row, created


def visible_notifications(actor, *, unread=None):
    if unread is not None and type(unread) is not bool:
        raise ValueError('Boolean unread filter required')
    if not _available():
        return WorkspaceNotification.objects.none()
    query = WorkspaceNotification.objects.filter(user_id__in=_subjects(actor).values('pk')).filter(
        ~Exists(KnowledgeBase.objects.filter(recovery_authorization_pending=True)))
    if unread is not None:
        query = query.filter(read_at__isnull=unread)
    return query.order_by('-created_at', '-pk')


@transaction.atomic
def mark_notification_read(actor, notification_id):
    if type(notification_id) is not int or not 0 < notification_id < 2**63:
        raise ValueError('Positive notification identifier required')
    subject = _operator(actor)
    row = WorkspaceNotification.objects.select_for_update().filter(pk=notification_id, user=subject).first()
    if row is None:
        raise PermissionError('Notification unavailable')
    if row.read_at is None:
        row.read_at = timezone.now()
        row.save(update_fields=['read_at'])
    return row
