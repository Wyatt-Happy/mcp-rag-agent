"""Durable upload sharing, consumed by the existing bounded ingestion worker."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import DatabaseError, transaction
from django.db.models import Q
from django.utils import timezone

from knowledge_bases.authorization_query import _active_expiry
from knowledge_bases.models import KnowledgeBase
from knowledge_bases.services import Conflict
from operations.resource_pressure import ResourcePressureError

from . import workspace
from .models import (Document, DocumentVersion, GroupDocumentControl, GroupFile,
                     GroupMembership, UploadGroupShare, UploadSession, WorkspaceGroup)


def contribution_group(actor, group_id, *, lock=False):
    """Current ordinary contribution target; never uses administrator expansion."""
    query = WorkspaceGroup.objects
    if lock:
        query = query.select_for_update()
    group = query.filter(pk=group_id, active=True).first()
    if group is None or group.is_system or not (group.creator_id == actor.pk
            or GroupMembership.objects.filter(group=group, user=actor, active=True).filter(
                _active_expiry()).exists()):
        raise PermissionError('Group contribution unavailable')
    return group


def validate_target(actor, group_id, system_confirmed):
    """Called inside the original owner transaction before quota/KB locks."""
    if (group_id is not None and (type(group_id) is not int or not 0 < group_id < 2**63)
            or type(system_confirmed) is not bool
            or group_id is None and system_confirmed):
        raise ValueError('Invalid group sharing target')
    if group_id is None:
        return None
    group = contribution_group(actor, group_id, lock=True)
    if group.is_system != system_confirmed:
        raise ValueError('System group confirmation does not match target')
    return group


def group_share_projection(session):
    row = UploadGroupShare.objects.filter(upload_session_id=session.pk).first()
    return None if row is None else {
        'group_id': row.group_id, 'status': row.status, 'reason_code': row.reason_code}


def _finish(row, status, reason):
    row.status, row.reason_code, row.next_attempt_at = status, reason, None
    row.save(update_fields=['status', 'reason_code', 'next_attempt_at', 'updated_at'])


def cancel_pending_for_session(session):
    """Original upload cancellation already holds its owner/session locks."""
    return UploadGroupShare.objects.filter(upload_session=session, status='pending').update(
        status='cancelled', reason_code='upload_cancelled', next_attempt_at=None,
        updated_at=timezone.now())


def cancel_pending_for_document(document, owner):
    """Private deletion holds owner and Document; do not reverse-lock sessions."""
    return UploadGroupShare.objects.filter(status='pending', upload_session__user=owner,
        upload_session__completed_version__document=document).update(status='cancelled',
            reason_code='original_deleted', next_attempt_at=None, updated_at=timezone.now())


@transaction.atomic
def cancel_group_share(actor, session_id):
    from . import automatic_intake
    session = automatic_intake.require_session(actor, session_id, write=True, lock=True)
    row = UploadGroupShare.objects.select_for_update().filter(upload_session=session).first()
    if row is None:
        raise LookupError('Group sharing intention not found')
    if row.status == 'shared':
        raise Conflict('Committed group asset cannot be cancelled')
    if row.status == 'pending':
        _finish(row, 'cancelled', 'user_cancelled')
    return session


def _wait(row, reason):
    # Moving each scanned row forward prevents unpublished uploads starving later rows.
    row.reason_code = reason
    row.next_attempt_at = timezone.now() + timedelta(seconds=30)
    row.save(update_fields=['reason_code', 'next_attempt_at', 'updated_at'])


@transaction.atomic
def _consume(session_id):
    from . import automatic_intake
    owner_id = UploadSession.objects.values_list('user_id', flat=True).get(pk=session_id)
    owner = get_user_model().objects.select_for_update().get(pk=owner_id)
    session = UploadSession.objects.select_for_update().get(pk=session_id, user=owner)
    row = UploadGroupShare.objects.select_for_update().get(upload_session=session)
    from .model_dependencies import require_upload_models
    try:
        require_upload_models(session)
    except Conflict:
        if row.status == 'pending':
            _finish(row, 'rejected', 'upload_failed')
        return row.status
    if row.status != 'pending' or row.next_attempt_at and row.next_attempt_at > timezone.now():
        return row.status
    if not automatic_intake.available():
        raise NotImplementedError('Upload group sharing unavailable')
    try:
        workspace._operator(owner)
        group = contribution_group(owner, row.group_id, lock=True)
    except PermissionError:
        _finish(row, 'rejected', 'eligibility_changed')
        return row.status
    if group.is_system != row.system_confirmed:
        _finish(row, 'rejected', 'eligibility_changed')
        return row.status
    if session.status == 'cancelled':
        _finish(row, 'cancelled', 'upload_cancelled')
        return row.status
    if session.status == 'rejected' or session.routing_status == 'failed':
        _finish(row, 'rejected', 'upload_failed')
        return row.status
    if session.intake_mode != 'automatic':
        _finish(row, 'rejected', 'source_changed')
        return row.status
    if session.status in {'uploading', 'received'} and session.completed_version_id is None:
        _wait(row, 'waiting_upload')
        return row.status
    candidate = DocumentVersion.objects.filter(pk=session.completed_version_id).values(
        'document_id', 'document__knowledge_base_id').first()
    if candidate is None:
        _finish(row, 'rejected', 'source_changed')
        return row.status
    library = KnowledgeBase.objects.select_for_update().get(pk=candidate['document__knowledge_base_id'])
    document = Document.objects.select_for_update().get(pk=candidate['document_id'])
    version = DocumentVersion.objects.select_for_update(of=('self',)).get(pk=session.completed_version_id)
    if (session.status != 'finished' or session.routing_status != 'assigned'
            or session.knowledge_base_id != library.pk or document.knowledge_base_id != library.pk
            or session.document_id != document.pk or version.document_id != document.pk
            or document.created_by_id != owner.pk or version.source_upload_id != session.pk
            or session.sha256 != version.sha256
            or session.total_size != version.size or session.received_size != version.size
            or not workspace._known_uploads(DocumentVersion.objects.filter(pk=version.pk)).exists()):
        _finish(row, 'rejected', 'source_changed')
        return row.status
    if document.workspace_deleted_at is not None:
        _finish(row, 'rejected', 'original_deleted')
        return row.status
    from ingestion.models import ParseSecurityCheck
    unsafe = ParseSecurityCheck.objects.filter(version=version).exclude(
        status='passed', source_sha256=version.sha256).exists()
    if (document.globally_blocked or version.status == 'withdrawn' or unsafe
            or hasattr(version, 'deletion_request')
            or GroupDocumentControl.objects.filter(group=group, document=document,
                                                    admin_disabled=True).exists()
            or version.source_clearance < library.security_level
            or group.sharing_clearance < library.security_level
            or not (group.creator_id == owner.pk
                or GroupMembership.objects.filter(group=group, user=owner, active=True,
                    clearance__gte=library.security_level).filter(_active_expiry()).exists())):
        _finish(row, 'rejected', 'eligibility_changed')
        return row.status
    if (library.recovery_content_pending
            or not workspace._published(DocumentVersion.objects.filter(pk=version.pk)).exists()):
        _wait(row, 'waiting_publication')
        return row.status
    # A matching already-committed original is the only successful replay.
    existing = GroupFile.objects.select_for_update().filter(group=group, version=version, active=True).first()
    if existing is not None:
        if existing.expires_at is not None and existing.expires_at <= timezone.now():
            _finish(row, 'rejected', 'eligibility_changed')
            return row.status
        if existing.origin != 'owner_share' or existing.added_by_id != owner.pk:
            _finish(row, 'rejected', 'source_changed')
            return row.status
        if not document.sharing_allowed or not workspace.visible_file_versions(owner).filter(pk=version.pk).exists():
            _finish(row, 'rejected', 'eligibility_changed')
            return row.status
        _finish(row, 'shared', '')
        return row.status
    try:
        workspace.share_file(owner, group.pk, version.pk, expected_revision=group.revision,
            reason='Uploader confirmed group sharing with original upload', owner_only=True)
    except PermissionError:
        _finish(row, 'rejected', 'eligibility_changed')
        return row.status
    _finish(row, 'shared', '')
    return row.status


@transaction.atomic
def _dependency_failure(session_id):
    owner_id = UploadSession.objects.values_list('user_id', flat=True).get(pk=session_id)
    get_user_model().objects.select_for_update().get(pk=owner_id)
    UploadSession.objects.select_for_update().get(pk=session_id)
    row = UploadGroupShare.objects.select_for_update().get(upload_session_id=session_id)
    if row.status != 'pending':
        return row.status
    row.attempts += 1
    if row.attempts >= UploadGroupShare.MAX_ATTEMPTS:
        row.status, row.reason_code, row.next_attempt_at = 'rejected', 'retry_exhausted', None
    else:
        row.reason_code = 'dependency_unavailable'
        row.next_attempt_at = timezone.now() + timedelta(seconds=min(30 * 2**(row.attempts - 1), 600))
    row.save(update_fields=['status', 'reason_code', 'attempts', 'next_attempt_at', 'updated_at'])
    return row.status


def consume_upload_group_shares(*, limit=20):
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError('Invalid group-sharing scan bound')
    from . import automatic_intake
    if not automatic_intake.available():
        return {'status': 'paused', 'processed': 0, 'dependency_failed': 0}
    now = timezone.now()
    candidates = list(UploadGroupShare.objects.filter(status='pending').filter(
        Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now)).order_by(
            'next_attempt_at', 'pk').values_list('upload_session_id', flat=True)[:limit])
    processed = dependency_failed = 0
    for session_id in candidates:
        try:
            _consume(session_id)
        except (DatabaseError, OSError, NotImplementedError, ResourcePressureError, Conflict):
            # No raw exceptions enter persisted state or the public projection.
            dependency_failed += 1
            _dependency_failure(session_id)
        processed += 1
    return {'status': 'scanned', 'processed': processed, 'dependency_failed': dependency_failed}
