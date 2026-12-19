"""Reliable, permission-aware intake backed by staged private objects."""
from __future__ import annotations

import uuid
import re
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from knowledge_bases.services import Conflict, visible_to
from knowledge_bases.models import KnowledgeBase

from .models import Document, DocumentEvent, DocumentVersion, UploadSession
from .storage import (
    StorageError,
    append_bytes,
    copy_object,
    delete,
    object_size,
    sha256,
    source_fingerprint as object_fingerprint,
    truncate,
    validate_object,
)


class UploadRejected(Exception):
    pass


UPLOAD_SUFFIXES = frozenset({'.pdf', '.docx', '.doc', '.xlsx', '.xls', '.txt', '.md'})


def _valid_name(name):
    return (isinstance(name, str) and 0 < len(name) <= 255 and bool(name.strip())
            and name not in {'.', '..'} and not any(char in name for char in '/\\')
            and not any(ord(char) < 32 for char in name)
            and Path(name).suffix.lower() in UPLOAD_SUFFIXES)


def _valid_token(value):
    return value is None or (
        isinstance(value, str) and 0 < len(value) <= 128
        and all(char.isalnum() or char in '-_.' for char in value)
    )


def _validated_process_overrides(value):
    from ingestion.process_config import resolve_process_config
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise UploadRejected('Invalid processing override')
    try:
        resolve_process_config({}, value)
    except ValueError as error:
        raise UploadRejected('Invalid processing override') from error
    return dict(value)


@transaction.atomic
def start_upload(user, knowledge_base_id, name, total_size, *, content_type='',
                 client_token=None, document_id=None, source_fingerprint='',
                 process_overrides=None, share_to_group_id=None,
                 share_to_system_confirmed=False):
    from . import automatic_intake
    if automatic_intake.enabled():
        if knowledge_base_id is not None or document_id is not None or process_overrides is not None:
            raise UploadRejected('Invalid automatic upload metadata')
        return automatic_intake.start(user, name, total_size, content_type=content_type,
            client_token=client_token, source_fingerprint=source_fingerprint,
            share_to_group_id=share_to_group_id, share_to_system_confirmed=share_to_system_confirmed)
    if share_to_group_id is not None or share_to_system_confirmed is not False:
        raise UploadRejected('Group sharing requires automatic upload intake')
    process_overrides = _validated_process_overrides(process_overrides)
    if (type(knowledge_base_id) is not int or knowledge_base_id < 1
            or type(total_size) is not int or not 0 < total_size <= settings.MCP_RAG_MAX_UPLOAD_BYTES
            or not _valid_name(name) or not isinstance(content_type, str)
            or len(content_type) > 128 or not _valid_token(client_token)
            or not isinstance(source_fingerprint, str)
            or source_fingerprint and not re.fullmatch(r'sha256-parts-v1:[0-9a-f]{64}', source_fingerprint)
            or (document_id is not None and (type(document_id) is not int or document_id < 1))):
        raise UploadRejected('Invalid upload metadata')
    # Serialize authorization with a concurrent grant/revoke transaction.  A
    # check made before locking the library could otherwise admit the upload
    # after a committed revocation.
    library = KnowledgeBase.objects.select_for_update().filter(pk=knowledge_base_id).first()
    if library is None or not visible_to(user, 'upload').filter(pk=knowledge_base_id).exists():
        raise UploadRejected('Upload not permitted')
    document = None
    if document_id is not None:
        document = Document.objects.select_for_update().filter(
            pk=document_id, knowledge_base_id=knowledge_base_id).first()
        if (not document or (document.created_by_id != getattr(user, 'pk', None)
                             and not visible_to(user, 'manage').filter(
                                 pk=knowledge_base_id).exists())):
            raise UploadRejected('Document not found')
        if document.workspace_deleted_at is not None:
            raise Conflict('Deleted document cannot receive a new version')
    if client_token:
        existing = UploadSession.objects.filter(
            user=user, knowledge_base_id=knowledge_base_id, intake_mode='scoped',
            client_token=client_token).first()
        if existing:
            expected = (name, total_size, content_type, document_id, source_fingerprint,
                        process_overrides)
            actual = (existing.name, existing.total_size, existing.content_type,
                      existing.document_id, existing.source_fingerprint,
                      existing.process_overrides)
            if actual != expected:
                raise UploadRejected('Idempotency token metadata changed')
            if existing.completed_version_id:
                completed_document = Document.objects.select_for_update().get(
                    pk=existing.completed_version.document_id)
                if completed_document.workspace_deleted_at is not None:
                    raise Conflict('Deleted document cannot replay a version')
            return existing
    from operations.resource_pressure import require_resource_capacity
    require_resource_capacity('upload')
    committed = (DocumentVersion.objects.filter(
        document__knowledge_base_id=knowledge_base_id).aggregate(
            total=Sum('size'))['total'] or 0)
    reserved = (UploadSession.objects.filter(
        knowledge_base_id=knowledge_base_id,
    ).filter(Q(status=UploadSession.Status.UPLOADING) | Q(staging_cleanup_pending=True)).aggregate(
            total=Sum('total_size'))['total'] or 0)
    if committed + reserved + total_size > settings.MCP_RAG_KB_UPLOAD_QUOTA_BYTES:
        raise UploadRejected('Knowledge base quota exceeded')
    upload_id = uuid.uuid4()
    values = {
        'upload_id': upload_id, 'document': document, 'name': name,
        'total_size': total_size, 'content_type': content_type,
        'source_fingerprint': source_fingerprint,
        'process_overrides': process_overrides,
        'staging_key': f'staging/{knowledge_base_id}/{upload_id.hex}',
    }
    if not client_token:
        return UploadSession.objects.create(
            user=user, knowledge_base_id=knowledge_base_id,
            client_token=None, **values)
    session, created = UploadSession.objects.get_or_create(
        user=user, knowledge_base_id=knowledge_base_id, intake_mode='scoped',
        client_token=client_token, defaults=values)
    if not created and (
            session.name, session.total_size, session.content_type,
            session.document_id, session.source_fingerprint,
            session.process_overrides) != (name, total_size, content_type,
                                          document_id, source_fingerprint, process_overrides):
        raise UploadRejected('Idempotency token metadata changed')
    return session


def append_upload(session_id, user, offset, chunk):
    from . import automatic_intake
    if automatic_intake.selected(user, session_id):
        automatic_intake.require_session(user, session_id, write=True)
    expire_upload(session_id, user)
    return _append_upload(session_id, user, offset, chunk)


@transaction.atomic
def _append_upload(session_id, user, offset, chunk):
    from operations.resource_pressure import require_resource_capacity
    if type(session_id) is not int or session_id < 1 or type(offset) is not int:
        raise UploadRejected('Invalid upload offset')
    candidate = UploadSession.objects.filter(pk=session_id, user=user).first()
    if candidate is None or not isinstance(chunk, bytes) or not chunk:
        raise UploadRejected('Invalid upload offset')
    # Keep the lock order (knowledge base, then upload session) used by
    # finalization.  Recheck authorization after the lock so a committed
    # revocation cannot race a chunk write.
    from . import automatic_intake
    automatic = candidate.intake_mode == UploadSession.IntakeMode.AUTOMATIC
    if automatic:
        if candidate.status != UploadSession.Status.UPLOADING:
            raise Conflict('Upload bytes are frozen')
        automatic_intake.require_actor(user, lock=True)
        if not automatic_intake.has_targets(user, lock=True):
            raise PermissionError('Upload not permitted')
    else:
        KnowledgeBase.objects.select_for_update().get(pk=candidate.knowledge_base_id)
    session = UploadSession.objects.select_for_update().filter(
        pk=session_id, user=user).first()
    if session is None:
        raise UploadRejected('Invalid upload offset')
    if session.status != UploadSession.Status.UPLOADING:
        if automatic:
            raise Conflict('Upload bytes are frozen')
        raise UploadRejected('Invalid upload offset')
    if automatic:
        automatic_intake.require_reservation(session)
    elif not visible_to(user, 'upload').filter(pk=session.knowledge_base_id).exists():
        raise UploadRejected('Upload not permitted')
    if offset < 0 or offset + len(chunk) > session.total_size:
        raise UploadRejected('Chunk exceeds declared size')
    require_resource_capacity('upload_write')
    before = object_size(session.staging_key)
    previous = session.received_size
    try:
        received = append_bytes(session.staging_key, offset, chunk)
        if received > session.total_size:
            raise StorageError('Object exceeds declared size')
        if not automatic or received != session.received_size:
            session.received_size = received
            session.save(update_fields=['received_size', 'updated_at'])
    except Exception as error:
        if before == session.received_size:
            truncate(session.staging_key, before)
        if isinstance(error, StorageError):
            raise UploadRejected(str(error)) from error
        raise
    if automatic and session.name.lower().endswith('.docx'):
        from .docx_prefix import after_append
        after_append(session, previous)
    return session


def _validate_received_session(session_id, user):
    from operations.resource_pressure import require_resource_capacity
    from . import automatic_intake
    expire_upload(session_id, user)
    with transaction.atomic():
        if automatic_intake.selected(user, session_id):
            automatic_intake.require_actor(user, lock=True)
        session = UploadSession.objects.select_for_update().filter(
            pk=session_id, user=user).first()
        if not session:
            raise UploadRejected('Upload not found')
        automatic = session.intake_mode == UploadSession.IntakeMode.AUTOMATIC
        if automatic:
            if (session.status == UploadSession.Status.FINISHED
                    and session.routing_status == UploadSession.RoutingStatus.ASSIGNED
                    and session.completed_version_id):
                return session, None
            if session.status not in {UploadSession.Status.UPLOADING, UploadSession.Status.RECEIVED}:
                raise Conflict('Upload cannot be finalized')
            automatic_intake.require_reservation(session)
            if session.status == UploadSession.Status.RECEIVED:
                return session, None
        elif not visible_to(user, 'upload').filter(pk=session.knowledge_base_id).exists():
            raise UploadRejected('Upload not permitted')
        if session.status == UploadSession.Status.FINISHED and session.completed_version_id:
            return session, None
        if session.status != UploadSession.Status.UPLOADING:
            raise UploadRejected('Upload cannot be finalized')
        if session.security_status in {UploadSession.SecurityStatus.REJECTED,
                                       UploadSession.SecurityStatus.UNAVAILABLE}:
            raise UploadRejected('Upload cannot be finalized')
        require_resource_capacity('upload_write')
        if (session.received_size != session.total_size
                or object_size(session.staging_key) != session.total_size):
            raise UploadRejected('Upload incomplete')
        try:
            validate_object(session.staging_key, session.name, session.content_type)
            if session.source_fingerprint and object_fingerprint(
                    session.staging_key, session.total_size) != session.source_fingerprint:
                raise StorageError('source_fingerprint_mismatch')
        except StorageError as error:
            session.status = UploadSession.Status.REJECTED
            session.error_code = str(error)[:64]
            session.staging_cleanup_pending = True
            fields = ['status', 'error_code', 'staging_cleanup_pending', 'updated_at']
            if automatic:
                session.routing_status = UploadSession.RoutingStatus.FAILED
                session.routing_revision += 1
                fields += ['routing_status', 'routing_revision']
            session.save(update_fields=fields)
            if automatic:
                automatic_intake.audit_session(session, user, 'rejected')
            transaction.on_commit(lambda: cleanup_upload_staging(session.pk), robust=True)
            return session, error
        if session.security_status == UploadSession.SecurityStatus.PENDING:
            session.security_status = UploadSession.SecurityStatus.NOT_PERFORMED
        if automatic:
            automatic_intake.mark_received(session, user)
        else:
            session.save(update_fields=['security_status', 'updated_at'])
        return session, None


def _commit_received_version(session, library, document, version_number, digest,
                             final_key, process_overrides=None):
    """Shared object/version/outbox step; callers own authorization and transaction."""
    if DocumentVersion.objects.filter(object_key=final_key).exists():
        raise Conflict('Immutable object already referenced')
    created = copy_object(session.staging_key, final_key)
    if not created:
        try:
            complete = object_size(final_key) == session.total_size and sha256(final_key) == digest
        except (OSError, StorageError):
            complete = False
        if not complete:
            # The key belongs to this upload only, and no version references it.
            delete(final_key)
            copy_object(session.staging_key, final_key)
    if object_size(final_key) != session.total_size or sha256(final_key) != digest:
        raise StorageError('Immutable object verification failed')
    version = DocumentVersion.objects.create(
        document=document, version=version_number, sha256=digest,
        size=session.total_size, object_key=final_key,
        status=DocumentVersion.Status.RECEIVED,
        source_upload=session, source_clearance=library.security_level)
    DocumentEvent.objects.create(
        event_key=f'document-version:{version.pk}:received',
        event_type='document.version.received', version=version,
        payload={'version_id': version.pk, 'knowledge_base_id': library.pk,
                 'sha256': digest, 'object_key': final_key,
                 **({'process_overrides': process_overrides} if process_overrides else {})})
    return version


def finish_upload(session_id, user, object_key=None, *, process_overrides=None):
    """Validate, commit an immutable object, and create one outbox event."""
    from operations.resource_pressure import require_resource_capacity
    if object_key is not None:
        raise UploadRejected('Caller supplied object keys are not accepted')
    from . import automatic_intake
    automatic = automatic_intake.selected(user, session_id)
    if automatic:
        automatic_intake.require_session(user, session_id, write=True)
        if process_overrides is not None:
            raise UploadRejected('Invalid automatic upload metadata')
    # Refuse an already deleted target before validation can expire a session,
    # change its receipt, or clean its staging object. Locks below recheck.
    candidate = UploadSession.objects.filter(pk=session_id, user=user).select_related(
        'document', 'completed_version__document').first()
    if candidate is not None and (
            candidate.document_id and candidate.document.workspace_deleted_at is not None
            or candidate.completed_version_id
            and candidate.completed_version.document.workspace_deleted_at is not None):
        raise Conflict('Deleted document cannot receive or replay a version')
    if process_overrides is not None:
        # Validate before writing the outbox payload.  This keeps credentials
        # and security/limit mutations out of durable event data; route_parse
        # validates again against the current library defaults.
        process_overrides = _validated_process_overrides(process_overrides)
    session, rejection = _validate_received_session(session_id, user)
    if rejection:
        raise UploadRejected(str(rejection)) from rejection
    if automatic:
        return session
    frozen_process_overrides = _validated_process_overrides(session.process_overrides)
    if process_overrides is not None and process_overrides != frozen_process_overrides:
        raise UploadRejected('Processing override does not match upload snapshot')
    # The initiate-time snapshot is authoritative even when finalize is
    # called by a legacy client that omits the optional field.
    process_overrides = frozen_process_overrides
    if session.completed_version_id:
        with transaction.atomic():
            KnowledgeBase.objects.select_for_update().get(pk=session.knowledge_base_id)
            session = UploadSession.objects.select_for_update(of=('self',)).select_related(
                'completed_version').get(pk=session_id, user=user)
            document = Document.objects.select_for_update().get(pk=session.completed_version.document_id)
            if document.workspace_deleted_at is not None:
                raise Conflict('Deleted document cannot replay a version')
            return session.completed_version
    digest = sha256(session.staging_key)
    final_key = f'objects/{session.knowledge_base_id}/{digest[:2]}/{session.upload_id.hex}'
    try:
        with transaction.atomic():
            library = KnowledgeBase.objects.select_for_update().get(pk=session.knowledge_base_id)
            session = UploadSession.objects.select_for_update(of=('self',)).select_related(
                'completed_version').get(pk=session_id, user=user)
            if not visible_to(user, 'upload').filter(pk=session.knowledge_base_id).exists():
                raise UploadRejected('Upload not permitted')
            document = None
            document_id = session.document_id or (
                session.completed_version.document_id if session.completed_version_id else None)
            if document_id is not None:
                document = Document.objects.select_for_update().get(
                    pk=document_id, knowledge_base_id=session.knowledge_base_id)
                if document.workspace_deleted_at is not None:
                    raise Conflict('Deleted document cannot receive or replay a version')
            if session.status == UploadSession.Status.FINISHED and session.completed_version_id:
                return session.completed_version
            if session.status != UploadSession.Status.UPLOADING:
                raise UploadRejected('Upload cannot be finalized')
            if _upload_expired(session):
                raise UploadRejected('Upload expired')
            require_resource_capacity('upload_write')
            if session.document_id:
                duplicate = DocumentVersion.objects.filter(
                    document=document, sha256=digest).first()
                if duplicate:
                    if hasattr(duplicate, 'deletion_request'):
                        raise UploadRejected('Deleted source cannot be reused')
                    session.status = UploadSession.Status.FINISHED
                    session.sha256 = digest
                    session.completed_version = duplicate
                    session.staging_cleanup_pending = True
                    session.save(update_fields=[
                        'status', 'sha256', 'completed_version', 'staging_cleanup_pending', 'updated_at'])
                    transaction.on_commit(lambda: cleanup_upload_staging(session.pk), robust=True)
                    return duplicate
                version_number = (DocumentVersion.objects.filter(
                    document=document).order_by('-version').values_list(
                        'version', flat=True).first() or 0) + 1
            else:
                document = Document.objects.create(
                    knowledge_base_id=session.knowledge_base_id,
                    name=session.name, created_by=user)
                version_number = 1
            version = _commit_received_version(session, library, document,
                version_number, digest, final_key, process_overrides)
            session.status = UploadSession.Status.FINISHED
            session.sha256 = digest
            session.completed_version = version
            session.staging_cleanup_pending = True
            session.save(update_fields=[
                'status', 'sha256', 'completed_version', 'staging_cleanup_pending', 'updated_at'])
            transaction.on_commit(lambda: cleanup_upload_staging(session.pk), robust=True)
            return version
    except Conflict:
        # The rejection precedes object writes. Preserve prior staging/history.
        raise
    except Exception:
        # Remove any unreferenced final object regardless of
        # how far the copy progressed; the staging object remains retryable.
        if not DocumentVersion.objects.filter(object_key=final_key).exists():
            try:
                delete(final_key)
            except (OSError, StorageError):
                pass
        expire_upload(session_id, user)
        raise


def receive_upload(user, knowledge_base_id, name, content, object_key=None,
                   *, document_id=None, content_type='', client_token=None,
                   process_overrides=None, source_fingerprint=''):
    if object_key is not None:
        raise UploadRejected('Caller supplied object keys are not accepted')
    if not isinstance(content, bytes) or not content:
        raise UploadRejected('Invalid upload')
    session = start_upload(
        user, knowledge_base_id, name, len(content), content_type=content_type,
        client_token=client_token, document_id=document_id,
        source_fingerprint=source_fingerprint, process_overrides=process_overrides)
    append_upload(session.pk, user, 0, content)
    return finish_upload(
        session.pk, user, process_overrides=process_overrides)


@transaction.atomic
def withdraw_version(user, version_id):
    candidate = DocumentVersion.objects.select_related('document').filter(pk=version_id).first()
    if candidate is None:
        raise UploadRejected('Withdraw not permitted')
    KnowledgeBase.objects.select_for_update().get(pk=candidate.document.knowledge_base_id)
    version = DocumentVersion.objects.select_for_update().select_related('document').filter(
        pk=version_id).first()
    if not version or not visible_to(user, 'manage').filter(
            pk=version.document.knowledge_base_id).exists():
        raise UploadRejected('Withdraw not permitted')
    if version.status == DocumentVersion.Status.WITHDRAWN:
        return version
    version.status = DocumentVersion.Status.WITHDRAWN
    version.save(update_fields=['status'])
    DocumentEvent.objects.get_or_create(
        event_key=f'document-version:{version.pk}:withdrawn',
        defaults={
            'event_type': 'document.version.withdrawn', 'version': version,
            'payload': {'version_id': version.pk,
                        'knowledge_base_id': version.document.knowledge_base_id},
        },
    )
    return version


@transaction.atomic
def cancel_upload(user, upload_id):
    from . import automatic_intake
    if automatic_intake.selected(user, upload_id):
        automatic_intake.require_session(user, upload_id, lock=True)
    session = UploadSession.objects.select_for_update().filter(
        pk=upload_id, user=user).first()
    if not session:
        raise UploadRejected('Upload not found')
    if session.intake_mode == UploadSession.IntakeMode.AUTOMATIC:
        if session.status in {UploadSession.Status.UPLOADING, UploadSession.Status.RECEIVED}:
            return automatic_intake.cancel_session(session, user)
        if session.staging_cleanup_pending:
            transaction.on_commit(lambda: cleanup_upload_staging(session.pk), robust=True)
        return session
    if session.status != UploadSession.Status.UPLOADING:
        if session.staging_cleanup_pending:
            transaction.on_commit(lambda: cleanup_upload_staging(session.pk), robust=True)
        return session
    session.status = UploadSession.Status.CANCELLED
    session.staging_cleanup_pending = True
    session.save(update_fields=['status', 'staging_cleanup_pending', 'updated_at'])
    transaction.on_commit(lambda: cleanup_upload_staging(session.pk), robust=True)
    return session


@transaction.atomic
def cleanup_upload_staging(session_id):
    session = UploadSession.objects.select_for_update().get(pk=session_id)
    if not session.staging_cleanup_pending or session.status in {
            UploadSession.Status.UPLOADING, UploadSession.Status.RECEIVED}:
        return False
    automatic = session.intake_mode == UploadSession.IntakeMode.AUTOMATIC
    if automatic:
        from . import automatic_intake
        if not automatic_intake.available():
            return False
        if session.staging_key != f'staging/automatic/{session.upload_id.hex}':
            session.cleanup_error = 'staging_binding_invalid'
            session.save(update_fields=['cleanup_error', 'updated_at'])
            return False
    try:
        delete(session.staging_key)
    except OSError:
        session.cleanup_error = 'staging_delete_failed'
        session.save(update_fields=['cleanup_error', 'updated_at'])
        return False
    if automatic:
        from operations.quota import QuotaError, release_quota
        try:
            automatic_intake.bound_reservation(session, lock=True)
            release_quota(f'upload-intake:{session.upload_id.hex}')
        except QuotaError:
            session.cleanup_error = 'quota_release_failed'
            session.save(update_fields=['cleanup_error', 'updated_at'])
            return False
    session.staging_cleanup_pending = False
    session.cleanup_error = ''
    session.save(update_fields=['staging_cleanup_pending', 'cleanup_error', 'updated_at'])
    return True


def _upload_expired(session):
    if (session.intake_mode == UploadSession.IntakeMode.AUTOMATIC
            and session.status == UploadSession.Status.RECEIVED):
        return (session.received_at is not None and session.received_at <= timezone.now() - timedelta(
            seconds=settings.MCP_RAG_UPLOAD_IDLE_TIMEOUT_SECONDS))
    return (session.status == UploadSession.Status.UPLOADING
            and session.updated_at <= timezone.now() - timedelta(
                seconds=settings.MCP_RAG_UPLOAD_IDLE_TIMEOUT_SECONDS))


@transaction.atomic
def expire_upload(session_id, user=None):
    if user is not None:
        from . import automatic_intake
        if automatic_intake.selected(user, session_id):
            automatic_intake.require_actor(user, lock=True)
    query = UploadSession.objects.select_for_update().filter(pk=session_id)
    if user is not None:
        query = query.filter(user=user)
    session = query.first()
    if session and _upload_expired(session):
        if session.intake_mode == UploadSession.IntakeMode.AUTOMATIC:
            from . import automatic_intake
            if not automatic_intake.available():
                return False
            automatic_intake.cancel_session(session, user or session.user, expired=True)
            return True
        session.status = UploadSession.Status.CANCELLED
        session.error_code = 'upload_expired'
        session.staging_cleanup_pending = True
        session.save(update_fields=['status', 'error_code', 'staging_cleanup_pending', 'updated_at'])
        transaction.on_commit(lambda: cleanup_upload_staging(session.pk), robust=True)
        return True
    return False


def upload_session_status(user, session_id):
    from . import automatic_intake
    if automatic_intake.selected(user, session_id):
        session = automatic_intake.require_session(user, session_id)
        expire_upload(session.pk, user)
        session.refresh_from_db()
        return session
    session = UploadSession.objects.filter(pk=session_id, user=user).first()
    if not session or not visible_to(user, 'upload').filter(pk=session.knowledge_base_id).exists():
        raise UploadRejected('Upload not found')
    expire_upload(session_id, user)
    session.refresh_from_db()
    if not visible_to(user, 'upload').filter(pk=session.knowledge_base_id).exists():
        raise UploadRejected('Upload not found')
    session.process_overrides = _validated_process_overrides(session.process_overrides)
    return session


@transaction.atomic
def claim_events(worker_id, limit=100):
    from operations.recovery_gate import recovery_locked
    if recovery_locked():
        return []
    if (not isinstance(worker_id, str) or not worker_id.strip()
            or len(worker_id) > 128 or type(limit) is not int or not 0 < limit <= 1000):
        raise ValueError('Invalid outbox claim')
    now = timezone.now()
    max_attempts = settings.MCP_RAG_MAX_OUTBOX_ATTEMPTS
    # An expired lease at the retry ceiling is retained as a failed, visible
    # dead letter.  It must not be claimed forever by a reused worker.
    DocumentEvent.objects.filter(
        status=DocumentEvent.Status.PROCESSING,
        locked_until__lte=now,
        attempts__gte=max_attempts,
    ).exclude(event_type='automatic_publication').update(
        status=DocumentEvent.Status.FAILED,
        locked_until=None,
        worker_id='',
        claim_token='',
        last_error='max_attempts_exceeded',
    )
    events = list(DocumentEvent.objects.select_for_update(of=('self',)).filter(
        Q(status=DocumentEvent.Status.PENDING)
        | Q(status=DocumentEvent.Status.FAILED, attempts__lt=max_attempts)
        | Q(status=DocumentEvent.Status.PROCESSING,
            locked_until__lte=now, attempts__lt=max_attempts)
    ).exclude(event_type='automatic_publication').filter(
        version__document__knowledge_base__recovery_content_pending=False).order_by('pk')[:limit])
    for event in events:
        event.status = DocumentEvent.Status.PROCESSING
        event.worker_id = worker_id
        event.claim_token = uuid.uuid4().hex
        event.locked_until = now + timedelta(minutes=5)
        event.attempts += 1
        event.save(update_fields=['status', 'worker_id', 'claim_token', 'locked_until', 'attempts'])
    return events


@transaction.atomic
def complete_event(event_id, worker_id, claim_token=None):
    event = DocumentEvent.objects.select_for_update().get(pk=event_id)
    if event.status == DocumentEvent.Status.COMPLETED:
        return event
    if (event.status != DocumentEvent.Status.PROCESSING
            or event.worker_id != worker_id
            or not isinstance(claim_token, str) or not claim_token
            or event.claim_token != claim_token):
        raise ValueError('Outbox event is not owned by worker')
    event.status = DocumentEvent.Status.COMPLETED
    event.completed_at = timezone.now()
    event.locked_until = None
    event.last_error = ''
    event.claim_token = ''
    event.save(update_fields=['status', 'completed_at', 'locked_until', 'last_error', 'claim_token'])
    return event


@transaction.atomic
def fail_event(event_id, worker_id, error, claim_token=None):
    if not isinstance(error, str) or not error:
        raise ValueError('Outbox error is required')
    event = DocumentEvent.objects.select_for_update().get(pk=event_id)
    if (event.status != DocumentEvent.Status.PROCESSING
            or event.worker_id != worker_id
            or not isinstance(claim_token, str) or not claim_token
            or event.claim_token != claim_token):
        raise ValueError('Outbox event is not owned by worker')
    event.status = DocumentEvent.Status.FAILED
    event.locked_until = None
    event.last_error = error[:500]
    event.claim_token = ''
    event.save(update_fields=['status', 'locked_until', 'last_error', 'claim_token'])
    return event
