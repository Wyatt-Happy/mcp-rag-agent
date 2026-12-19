"""Read-only pre-extraction of an owner's currently received private upload."""
from pathlib import Path

from django.db import transaction

from ingestion.intake_preview import preextract_source
from ingestion.source_fragments import IntakeSource
from knowledge_bases.services import Conflict

from . import automatic_intake, services, storage
from .models import UploadSession


def _current_session(actor, session_id, expected_revision, *, lock=False):
    session = automatic_intake.require_session(actor, session_id, write=True, lock=lock)
    if (session.routing_revision != expected_revision
            or session.status != UploadSession.Status.RECEIVED
            or session.security_status not in {UploadSession.SecurityStatus.PASSED,
                                               UploadSession.SecurityStatus.NOT_PERFORMED}
            or session.received_size != session.total_size or not session.sha256
            or session.received_at is None
            or (session.security_status == UploadSession.SecurityStatus.PASSED
                and session.security_checked_at is None)
            or session.knowledge_base_id is not None or session.document_id is not None
            or session.completed_version_id is not None or session.staging_cleanup_pending
            or services._upload_expired(session)):
        raise Conflict('Upload is not available for pre-extraction')
    if not automatic_intake.has_targets(actor, lock=lock):
        raise PermissionError('Upload target unavailable')
    reservation = automatic_intake.bound_reservation(session, lock=lock)
    if reservation.state != 'reserved':
        raise PermissionError('Upload reservation unavailable')
    if session.staging_key != f'staging/automatic/{session.upload_id.hex}':
        raise ValueError('intake_source_changed')
    return session


def _session_binding(session):
    return (session.pk, session.user_id, session.upload_id, session.routing_revision,
            session.sha256, session.total_size, session.received_size, session.received_at,
            session.name, session.staging_key, session.routing_status,
            session.security_status, session.security_checked_at, session.security_scanner, session.security_signature,
            session.security_findings, session.security_error, session.source_fingerprint)


def preextract_upload(actor, session_id, *, expected_revision, guard=None):
    if (type(session_id) is not int or session_id < 1
            or type(expected_revision) is not int or expected_revision < 1):
        raise ValueError('Invalid intake preview binding')
    with transaction.atomic():
        session = _current_session(actor, session_id, expected_revision, lock=True)
        binding = _session_binding(session)
        source = IntakeSource(session.pk, session.upload_id.hex, session.routing_revision,
                              session.sha256, session.total_size)
    parser = {'.txt': 'text', '.md': 'text', '.docx': 'docx', '.xlsx': 'xlsx', '.xls': 'xls',
              '.pdf': 'pdf'}.get(Path(session.name).suffix.lower(), 'unsupported')

    def allowed():
        current = _current_session(actor, session_id, expected_revision)
        if _session_binding(current) != binding:
            raise ValueError('intake_source_changed')
        if guard is not None and (not callable(guard) or guard() is not True):
            raise PermissionError('Upload pre-extraction no longer permitted')
        return True

    from operations.resource_pressure import require_resource_capacity
    require_resource_capacity('parse')
    allowed()
    result = preextract_source(storage.object_path(session.staging_key), source,
                               parser=parser, allowed=allowed)
    allowed()
    return result
