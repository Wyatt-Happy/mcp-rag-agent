"""Private unassigned receipts, using the existing upload storage and quota ledger."""
import re
import uuid

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from identity.administration import current_administrator
from knowledge_bases.models import KnowledgeBase
from knowledge_bases.services import Conflict, visible_to
from operations.models import QuotaBucket, QuotaReservation
from operations.quota import QuotaExceeded, reserve_quota

from . import services, workspace
from .models import UploadClassification, UploadGroupShare, UploadSession, WorkspaceEvent


def enabled():
    return getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False) is True


def selected(actor, session_id=None):
    return enabled() or (session_id is not None and UploadSession.objects.filter(
        pk=session_id, user_id=actor.pk, intake_mode='automatic').exists())


def available():
    return (workspace._available()
            and not KnowledgeBase.objects.filter(recovery_authorization_pending=True).exists())


def require_actor(actor, *, lock=False):
    if not available():
        raise NotImplementedError('Private upload intake unavailable')
    if lock:
        return workspace._operator(actor)
    subject = workspace._subjects(actor).first()
    if subject is None:
        raise PermissionError('Upload identity unavailable')
    return subject


def require_session(actor, session_id, *, write=False, lock=False):
    require_actor(actor, lock=lock)
    if type(session_id) is not int or session_id < 1:
        raise LookupError('Upload not found')
    query = UploadSession.objects
    if lock:
        query = query.select_for_update()
    session = query.filter(pk=session_id, user_id=actor.pk).first()
    if session is None:
        raise LookupError('Upload not found')
    if write and session.intake_mode != UploadSession.IntakeMode.AUTOMATIC:
        raise Conflict('Upload mode mismatch')
    if write:
        from .model_dependencies import require_upload_models
        require_upload_models(session)
    return session


def has_targets(actor, *, lock=False):
    targets = (KnowledgeBase.objects.all() if current_administrator(actor) is not None
               else visible_to(actor, 'upload'))
    targets = targets.filter(recovery_authorization_pending=False, recovery_content_pending=False)
    if lock:
        targets = targets.select_for_update(of=('self',))
    return targets.order_by('pk').exists()


def _scope_keys(user_id):
    return ['system@lifetime', f'user:{user_id}@lifetime']


def _configured_buckets(user_id):
    buckets = list(QuotaBucket.objects.filter(metric=QuotaBucket.Metric.ORIGINAL_BYTES,
        scope_key__in=['system', f'user:{user_id}'], window_key='lifetime').order_by('pk'))
    expected = {('system', 'system'), ('user', f'user:{user_id}')}
    if (len(buckets) != 2 or {(row.scope_kind, row.scope_key) for row in buckets} != expected
            or any(not row.enabled for row in buckets)):
        raise QuotaExceeded('quota_unavailable')
    return buckets


def bound_reservation(session, *, lock=False):
    """Validate saved owners and bucket identities; never switch accounting windows."""
    query = QuotaReservation.objects
    if lock:
        query = query.select_for_update()
    reservation = query.filter(idempotency_key=f'upload-intake:{session.upload_id.hex}').first()
    metadata = reservation.metadata if reservation is not None else None
    if (reservation is None or reservation.metric != QuotaBucket.Metric.ORIGINAL_BYTES
            or type(reservation.amount) is not int or reservation.amount != session.total_size
            or type(reservation.actual_amount) is not int or reservation.actual_amount != 0
            or reservation.state not in {QuotaReservation.State.RESERVED, QuotaReservation.State.RELEASED}
            or not isinstance(metadata, dict)
            or set(metadata) != {'upload_session_id', 'user_id', 'scope_keys'}
            or type(metadata['upload_session_id']) is not int or metadata['upload_session_id'] != session.pk
            or type(metadata['user_id']) is not int or metadata['user_id'] != session.user_id
            or metadata['scope_keys'] != _scope_keys(session.user_id)):
        raise QuotaExceeded('quota_unavailable')
    ids = reservation.bucket_ids
    if (not isinstance(ids, list) or len(ids) != 2
            or any(type(value) is not int or value < 1 for value in ids) or len(set(ids)) != 2):
        raise QuotaExceeded('quota_unavailable')
    query = QuotaBucket.objects
    if lock:
        query = query.select_for_update()
    buckets = list(query.filter(pk__in=ids).order_by('pk'))
    if (len(buckets) != 2
            or {(row.scope_kind, row.scope_key) for row in buckets}
               != {('system', 'system'), ('user', f'user:{session.user_id}')}
            or any(not row.enabled or row.metric != QuotaBucket.Metric.ORIGINAL_BYTES
                   or row.window_key != 'lifetime' for row in buckets)):
        raise QuotaExceeded('quota_unavailable')
    return reservation


def require_reservation(session):
    reservation = bound_reservation(session, lock=True)
    if reservation.state != QuotaReservation.State.RESERVED:
        raise QuotaExceeded('quota_unavailable')
    return reservation


def audit_session(session, actor, action):
    WorkspaceEvent.objects.create(actor=actor, action=f'upload_intake_{action}',
        target_type='upload_session', target_id=session.pk, revision=session.routing_revision,
        details={'status': session.status, 'total_size': session.total_size,
                 'received_size': session.received_size, 'error_code': session.error_code})


def request_metadata(data, header_token=None, *, file=None):
    allowed = {'name', 'total_size', 'content_type', 'client_token', 'source_fingerprint',
               'share_to_group_id', 'share_to_system_confirmed'}
    if file is not None:
        allowed.add('file')
    if (not hasattr(data, 'keys') or set(data) - allowed
            or hasattr(data, 'getlist') and any(len(data.getlist(key)) != 1 for key in data)):
        raise services.UploadRejected('Invalid upload metadata')
    values = {key: data.get(key) for key in allowed if key in data and key != 'file'}
    if file is not None:
        target = values.get('share_to_group_id')
        if isinstance(target, str) and re.fullmatch(r'[1-9][0-9]{0,18}', target):
            values['share_to_group_id'] = int(target)
        if values.get('share_to_system_confirmed') in {'true', 'false'}:
            values['share_to_system_confirmed'] = values['share_to_system_confirmed'] == 'true'
    if ('share_to_system_confirmed' in values and 'share_to_group_id' not in values
            or 'share_to_group_id' in values and values['share_to_group_id'] is None):
        raise services.UploadRejected('Invalid group sharing target')
    if file is not None:
        values.setdefault('name', file.name)
        values.setdefault('total_size', file.size)
        values.setdefault('content_type', file.content_type or '')
        if values['total_size'] != file.size or values['name'] != file.name:
            raise services.UploadRejected('Invalid upload metadata')
    if header_token is not None:
        if 'client_token' in values and values['client_token'] != header_token:
            raise services.UploadRejected('Idempotency token mismatch')
        values['client_token'] = header_token
    if 'name' not in values or 'total_size' not in values:
        raise services.UploadRejected('Invalid upload metadata')
    return values


@transaction.atomic
def start(actor, name, total_size, *, content_type='', client_token=None, source_fingerprint='',
          share_to_group_id=None, share_to_system_confirmed=False):
    require_actor(actor, lock=True)
    if (type(total_size) is not int or not 0 < total_size <= settings.MCP_RAG_MAX_UPLOAD_BYTES
            or not services._valid_name(name) or not isinstance(content_type, str)
            or len(content_type) > 128 or not services._valid_token(client_token)
            or not isinstance(source_fingerprint, str)
            or source_fingerprint and not re.fullmatch(r'sha256-parts-v1:[0-9a-f]{64}', source_fingerprint)):
        raise services.UploadRejected('Invalid upload metadata')
    from .upload_group_sharing import validate_target
    if (share_to_group_id is not None and (type(share_to_group_id) is not int
            or not 0 < share_to_group_id < 2**63)
            or type(share_to_system_confirmed) is not bool
            or share_to_group_id is None and share_to_system_confirmed):
        raise services.UploadRejected('Invalid group sharing target')
    if client_token:
        session = UploadSession.objects.select_for_update().filter(
            user_id=actor.pk, intake_mode='automatic', client_token=client_token).first()
        if session is not None:
            if (session.name, session.total_size, session.content_type, session.source_fingerprint) != (
                    name, total_size, content_type, source_fingerprint):
                raise Conflict('Idempotency token metadata changed')
            intention = UploadGroupShare.objects.filter(upload_session=session).first()
            if ((intention.group_id, intention.system_confirmed) if intention else (None, False)) != (
                    share_to_group_id, share_to_system_confirmed):
                raise Conflict('Idempotency token group sharing target changed')
            if not has_targets(actor, lock=True):
                raise PermissionError('Upload not permitted')
            bound_reservation(session, lock=True)
            return session
    group = validate_target(actor, share_to_group_id, share_to_system_confirmed)
    if not has_targets(actor, lock=True):
        raise PermissionError('Upload not permitted')
    from operations.resource_pressure import require_resource_capacity
    require_resource_capacity('upload')
    expected_ids = {row.pk for row in _configured_buckets(actor.pk)}
    upload_id = uuid.uuid4()
    session = UploadSession.objects.create(user=actor, upload_id=upload_id,
        intake_mode='automatic', routing_status='pending', knowledge_base=None,
        name=name, total_size=total_size, content_type=content_type, client_token=client_token,
        source_fingerprint=source_fingerprint, staging_key=f'staging/automatic/{upload_id.hex}')
    if group is not None:
        UploadGroupShare.objects.create(upload_session=session, group=group,
                                       system_confirmed=share_to_system_confirmed)
    reserve_quota(metric=QuotaBucket.Metric.ORIGINAL_BYTES, amount=total_size,
        bucket_keys=_scope_keys(actor.pk), idempotency_key=f'upload-intake:{upload_id.hex}',
        metadata={'upload_session_id': session.pk, 'user_id': actor.pk, 'scope_keys': _scope_keys(actor.pk)})
    if set(require_reservation(session).bucket_ids) != expected_ids:
        raise QuotaExceeded('quota_unavailable')
    audit_session(session, actor, 'started')
    return session


def policy(actor):
    from operations.resource_pressure import ResourcePressureError, require_resource_capacity
    require_actor(actor)
    reason = None
    if not has_targets(actor):
        reason = 'no_upload_target'
    else:
        try:
            require_resource_capacity('upload')
        except ResourcePressureError:
            reason = 'resource_unavailable'
        if reason is None:
            try:
                if any(row.reserved + row.consumed >= row.limit for row in _configured_buckets(actor.pk)):
                    raise QuotaExceeded('quota_exceeded')
            except QuotaExceeded:
                reason = 'capacity_unavailable'
    return {'upload_scope': 'automatic', 'can_upload': reason is None,
            'max_file_bytes': settings.MCP_RAG_MAX_UPLOAD_BYTES,
            'allowed_extensions': sorted(services.UPLOAD_SUFFIXES), 'reason_code': reason}


def mark_received(session, actor):
    require_actor(actor)
    session.sha256 = services.sha256(session.staging_key)
    session.status = UploadSession.Status.RECEIVED
    session.routing_status = ('pending' if has_targets(actor) else 'needs_admin_review')
    session.routing_revision += 1
    session.received_at = timezone.now()
    session.save(update_fields=['sha256', 'status', 'routing_status', 'routing_revision', 'received_at',
        'security_status', 'updated_at'])
    from .intake_classification import _subject
    from .intake_classification_tasks import notify_upload_classification
    subject = _subject(actor)
    UploadClassification.objects.create(upload_session=session,
        owner_identity_revision=subject['identity_revision'], owner_managed_revision=subject['managed_revision'])
    audit_session(session, actor, 'received')
    session_id, revision = session.pk, session.routing_revision
    transaction.on_commit(lambda: notify_upload_classification(session_id, revision), robust=True)


def cancel_session(session, actor, *, expired=False):
    if session.status not in {UploadSession.Status.UPLOADING, UploadSession.Status.RECEIVED}:
        return session
    session.status = UploadSession.Status.CANCELLED
    session.routing_status = 'cancelled'
    session.routing_revision += 1
    session.error_code = 'upload_expired' if expired else session.error_code
    session.staging_cleanup_pending = True
    session.save(update_fields=['status', 'routing_status', 'routing_revision', 'error_code',
                               'staging_cleanup_pending', 'updated_at'])
    from .upload_group_sharing import cancel_pending_for_session
    cancel_pending_for_session(session)
    audit_session(session, actor, 'expired' if expired else 'cancelled')
    transaction.on_commit(lambda: services.cleanup_upload_staging(session.pk), robust=True)
    return session


def snapshot(session):
    from .model_dependencies import require_upload_models
    error_code = session.error_code
    try:
        require_upload_models(session)
    except Conflict:
        error_code = 'model_changed'
    return {'id': session.pk, 'upload_id': str(session.upload_id), 'owner_id': session.user_id,
        'name': session.name, 'content_type': session.content_type, 'total_size': session.total_size,
        'received_size': session.received_size, 'source_fingerprint': session.source_fingerprint,
        'status': session.status, 'error_code': error_code, 'routing_status': session.routing_status,
        'routing_revision': session.routing_revision,
        'received_at': session.received_at.isoformat() if session.received_at else None,
        'knowledge_base_id': session.knowledge_base_id, 'completed_version_id': session.completed_version_id,
        'staging_cleanup_pending': session.staging_cleanup_pending, 'cleanup_error': session.cleanup_error}
