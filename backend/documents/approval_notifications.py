"""Bounded inbox reconciliation; business decisions are never re-executed."""
from heapq import merge
from itertools import islice

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import DatabaseError, transaction
from django.db.models import Exists, F, OuterRef
from django.db.models.functions import Now

from identity.models import BreakGlassAccount, ManagedLocalIdentity
from identity.notifications import _write_approval_notification
from knowledge_bases.models import KnowledgeBase
from knowledge_bases.services import Conflict
from .models import GroupCreationRequest, GroupMembershipRequest
from .workspace import _available, _subjects


def _pending(model):
    # Exclude known unavailable recipients before the batch limit. The shared
    # identity predicate remains authoritative after locking the real user.
    unavailable = ManagedLocalIdentity.objects.filter(user_id=OuterRef('applicant_id')).exclude(
        active=True, responsible__is_active=True, expires_at__gt=Now(), review_due_at__gt=Now())
    emergency = BreakGlassAccount.objects.filter(subject_id=OuterRef('applicant_id'))
    query = model.objects.filter(notification_pending=True, status__in=['approved', 'rejected'],
        notification_revision=F('revision'), applicant__is_active=True,
        applicant__identitystate__revision__gte=1).filter(
        ~Exists(unavailable), ~Exists(emergency))
    if not settings.LOCAL_MODE:
        query = query.filter(Exists(ManagedLocalIdentity.objects.filter(user_id=OuterRef('applicant_id'))))
    return query


def _source_type(row):
    return 'group_create' if isinstance(row, GroupCreationRequest) else 'group_' + row.kind


def _candidate_key(row):
    return row.decided_at, _source_type(row), row.pk


def _deliver(candidate):
    with transaction.atomic():
        # Approval services and identity lifecycle writers lock User first.
        user = get_user_model().objects.select_for_update().filter(pk=candidate.applicant_id).first()
        if user is None or not _subjects(user).exists():
            return 'deferred', False
        query = type(candidate).objects.select_for_update().filter(
            pk=candidate.pk, applicant=user, notification_pending=True,
            status__in=['approved', 'rejected'], notification_revision=F('revision'),
            revision=candidate.notification_revision)
        approval_type = _source_type(candidate)
        if isinstance(candidate, GroupMembershipRequest):
            query = query.filter(kind=candidate.kind)
        source = query.first()
        if source is None:
            return 'deferred', False
        _, created = _write_approval_notification(user=user, approval_type=approval_type,
            approval_id=source.pk, approval_revision=source.notification_revision, outcome=source.status)
        source.notification_pending = False
        source.save(update_fields=['notification_pending'])
    return 'delivered', created


def consume_approval_notifications(*, limit=100):
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('Notification batch limit must be between 1 and 100')
    result = {'enabled': False, 'delivered': 0, 'created': 0, 'failed': 0, 'deferred': 0, 'items': []}
    if (not _available()
            or KnowledgeBase.objects.filter(recovery_authorization_pending=True).exists()):
        return result
    result['enabled'] = True
    creations = _pending(GroupCreationRequest).select_related('applicant').only(
        'pk', 'applicant_id', 'applicant__id', 'decided_at', 'notification_revision').order_by('decided_at', 'pk')
    memberships = _pending(GroupMembershipRequest).select_related('applicant').only(
        'pk', 'applicant_id', 'applicant__id', 'decided_at', 'notification_revision', 'kind').order_by(
        'decided_at', 'kind', 'pk')
    # Use the existing identity guard with literal user IDs so original emergency
    # registrations retain their JSON numeric comparison on every backend.
    eligible = (candidate for candidate in merge(
        creations.iterator(chunk_size=100), memberships.iterator(chunk_size=100), key=_candidate_key)
        if _subjects(candidate.applicant).exists())
    candidates = list(islice(eligible, limit))
    for candidate in candidates:
        try:
            status, created = _deliver(candidate)
        except PermissionError:
            status, created = 'deferred', False
        except (DatabaseError, Conflict, ValueError):
            status, created = 'failed', False
        result[status] += 1
        result['created'] += int(created)
        result['items'].append({'approval_type': _source_type(candidate), 'approval_id': candidate.pk,
            'approval_revision': candidate.notification_revision, 'result': status, 'created': created})
    return result
