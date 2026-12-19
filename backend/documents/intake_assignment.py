"""Confirm a private upload using the original immutable-version/outbox chain."""
import logging
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import OperationalError, transaction
from django.db.models import Q, Sum
from django.utils import timezone

from identity.administration import current_administrator
from ingestion.intake_preview import _file_identity
from knowledge_bases.intake_routing import _valid_destination
from knowledge_bases.services import Conflict, _lock_project_scope, visible_to
from operations.disk_space import DiskSpaceError
from operations.quota import QuotaError, QuotaExceeded
from operations.resource_pressure import ResourcePressureError, require_resource_capacity

from . import automatic_intake, intake_classification, intake_preview, services, storage
from .intake_classification_tasks import _locked, _machine, _owner_current
from .models import Document, DocumentVersion, UploadClassification, UploadSession, WorkspaceEvent
from .verification import ObjectVerificationError, verify_private_object


def _administrator(actor):
    if current_administrator(actor) is None:
        raise PermissionError('Administrator required')
    if not automatic_intake.available():
        raise NotImplementedError('Private upload assignment unavailable')
    return automatic_intake.require_actor(actor)


def list_intake_reviews(actor, *, after_id=None):
    _administrator(actor)
    if after_id is not None and (type(after_id) is not int or not 0 < after_id < 2**63):
        raise ValueError('Invalid assignment cursor')
    query = UploadSession.objects.filter(intake_mode='automatic', status='received',
        routing_status='needs_admin_review').select_related('classification').order_by('pk')
    if after_id is not None:
        query = query.filter(pk__gt=after_id)
    rows = list(query[:21])
    items = []
    for session in rows[:20]:
        job = getattr(session, 'classification', None)
        result = job.result if job is not None and isinstance(job.result, dict) else {}
        ids = result.get('project_ids', [])
        source = result.get('source', {})
        if (result.get('outcome') != 'candidate' or type(ids) is not list or len(ids) > 3
                or any(type(value) is not int or value < 1 for value in ids)
                or len(set(ids)) != len(ids) or not isinstance(source, dict)
                or source.get('upload_session_id') != session.pk
                or source.get('upload_id') != session.upload_id.hex
                or source.get('source_sha256') != session.sha256
                or source.get('byte_size') != session.total_size):
            ids = []
        items.append({'id': session.pk, 'upload_id': str(session.upload_id),
            'owner_id': session.user_id, 'name': session.name, 'total_size': session.total_size,
            'received_at': session.received_at.isoformat() if session.received_at else None,
            'routing_revision': session.routing_revision,
            'reason_code': job.last_error if job is not None else 'legacy_identity_binding_missing',
            'project_ids': ids})
    _administrator(actor)
    return {'items': items, 'next_after_id': rows[19].pk if len(rows) > 20 else None}


def _projection(session):
    return {'id': session.pk, 'upload_id': str(session.upload_id), 'status': session.status,
        'routing_status': session.routing_status, 'routing_revision': session.routing_revision,
        'completed_version_id': session.completed_version_id}


def _received(owner, session_id, expected_revision):
    try:
        session = intake_preview._current_session(owner, session_id, expected_revision)
    except (PermissionError, ValueError, LookupError, QuotaError) as error:
        raise Conflict('Upload source changed') from error
    if session.routing_status != 'needs_admin_review':
        raise Conflict('Upload is not awaiting assignment')
    from .model_dependencies import require_upload_models
    require_upload_models(session)
    return session


def _replay(session, library):
    version = DocumentVersion.objects.select_related('document').filter(
        pk=session.completed_version_id).first()
    if (session.status != 'finished' or session.routing_status != 'assigned'
            or session.knowledge_base_id != library.pk or version is None
            or session.document_id != version.document_id
            or version.source_upload_id != session.pk
            or version.document.created_by_id != session.user_id
            or version.document.knowledge_base_id != library.pk
            or version.document.workspace_deleted_at is not None
            or version.sha256 != session.sha256 or version.size != session.total_size
            or version.object_key != f'objects/{library.pk}/{session.sha256[:2]}/{session.upload_id.hex}'):
        raise Conflict('Completed upload binding changed')
    return _projection(session)


def assign_upload_route(actor, session_id, *, project_id, knowledge_base_id,
                        expected_revision, expected_project_version,
                        expected_knowledge_base_version, reason):
    return _assign(actor, session_id, project_id=project_id, knowledge_base_id=knowledge_base_id,
                   expected_revision=expected_revision, expected_project_version=expected_project_version,
                   expected_knowledge_base_version=expected_knowledge_base_version, reason=reason)


def default_intake_target():
    """The installation workspace's project and default intake library, or None."""
    from knowledge_bases.installation_scope import InstallationError, installation_workspace
    try:
        receipt = installation_workspace()
    except (InstallationError, LookupError, ValueError):
        return None
    return receipt.project, receipt.knowledge_base


def _claim_default_assignment(session_id, revision, target, *, recovery):
    """Reserve one assignment attempt before doing I/O, without rerunning classification."""
    with _locked(session_id, settings.MCP_RAG_INTAKE_CLASSIFY_SERVICE_ACCOUNT_ID,
                 settings.MCP_RAG_INTAKE_CLASSIFY_SERVICE_CREDENTIAL_REVISION) as (owner, session, job, machine):
        now = timezone.now()
        if (session.status != 'received' or session.intake_mode != 'automatic'
                or session.routing_status != 'needs_admin_review' or session.routing_revision != revision
                or session.completed_version_id or job is None or job.claim_token
                or job.next_attempt_at is None or (recovery and job.next_attempt_at > now)):
            return None
        result = job.result if isinstance(job.result, dict) else {}
        history = job.attempt_history
        last = history[-1] if (isinstance(history, list) and history and isinstance(history[-1], dict)) else {}
        count = last.get('assignment_attempts', 0)
        if not recovery and count:
            return None  # A delayed callback cannot skip a newer worker's backoff.
        delays = (30, 120, 600)
        if (target is None or job.last_error != 'routing_uncalibrated'
                or job.machine_binding != machine or not _owner_current(owner, job)
                or last.get('finished_machine_binding') != machine or last.get('outcome') != 'candidate'
                or last.get('source_revision') != revision - 1 or last.get('attempt') != job.attempts
                or type(count) is not int or not 0 <= count <= len(delays)
                or result.get('policy_id') != intake_classification.POLICY_ID
                or result.get('outcome') != 'candidate' or result.get('reason_code') != 'single_candidate'
                or result.get('source') != {'upload_session_id': session.pk, 'upload_id': session.upload_id.hex,
                    'routing_revision': revision - 1, 'source_sha256': session.sha256, 'byte_size': session.total_size}
                or recovery and (result.get('project_ids') != [target[0].pk]
                    or result.get('catalog_sha256') != intake_classification._digest(intake_classification._catalog(owner)))):
            job.next_attempt_at = None
            job.save(update_fields=['next_attempt_at', 'updated_at'])
            return None
        # A crashed worker consumes its attempt. The next worker is fenced by the count
        # at the original assignment transaction, even if hashing took longer than the delay.
        last['assignment_attempts'] = count + 1
        job.next_attempt_at = now + timedelta(seconds=delays[count]) if count < len(delays) else None
        job.save(update_fields=['attempt_history', 'next_attempt_at', 'updated_at'])
        return owner, job


def auto_assign_upload(session_id, *, expected_revision=None, recovery=False):
    """Users upload successfully by default: what would wait for an administrator
    goes to the workspace default library, through the same guarded commit."""
    target = default_intake_target()
    job = None
    if expected_revision is not None:
        claim = _claim_default_assignment(session_id, expected_revision, target, recovery=recovery)
        if claim is None:
            return None
        owner, job = claim
    else:
        session = UploadSession.objects.filter(pk=session_id).first()
        if target is None or session is None or session.routing_status != 'needs_admin_review':
            return None
        owner, expected_revision = session.user, session.routing_revision
    project, library = target
    try:
        return _assign(owner, session_id, project_id=project.pk, knowledge_base_id=library.pk,
                       expected_revision=expected_revision, expected_project_version=project.policy_version,
                       expected_knowledge_base_version=library.policy_version,
                       reason='自动归入工作区默认资料库', automatic=True, assignment_claim=job)
    except Exception as error:
        cause = error.__cause__
        retry = isinstance(error, (TimeoutError, ConnectionError, DiskSpaceError, ResourcePressureError)) or (
            isinstance(error, OperationalError)
            and getattr(cause, 'sqlstate', getattr(cause, 'pgcode', None)) in {'40001', '40P01', '55P03'})
        if job is not None and not retry:
            UploadClassification.objects.filter(pk=job.pk, attempt_history=job.attempt_history).update(
                next_attempt_at=None, updated_at=timezone.now())
        logging.getLogger(__name__).warning('upload %s could not be assigned automatically', session_id)
        return None


def _assign(actor, session_id, *, project_id, knowledge_base_id, expected_revision,
            expected_project_version, expected_knowledge_base_version, reason, automatic=False, assignment_claim=None):
    # An automatic assignment acts as the uploader on their own upload; anything
    # else is the administrator's decision. Both share the guarded commit below.
    check = (lambda: automatic_intake.require_actor(actor)) if automatic else (lambda: _administrator(actor))
    check()
    if (any(type(value) is not int or not 0 < value < 2**63 for value in (
            session_id, project_id, knowledge_base_id, expected_revision,
            expected_project_version, expected_knowledge_base_version))
            or type(reason) is not str or not 1 <= len(reason.strip()) <= 500):
        raise ValueError('Invalid assignment fields')
    candidate = UploadSession.objects.filter(pk=session_id).first()
    if candidate is None:
        raise LookupError('Upload not found')
    if candidate.intake_mode != 'automatic' or candidate.routing_revision != expected_revision:
        raise Conflict('Upload binding changed')
    owner = get_user_model().objects.get(pk=candidate.user_id)
    binding = identity = None
    if candidate.completed_version_id is None:
        candidate = _received(owner, session_id, expected_revision)
        binding = intake_preview._session_binding(candidate)
        path = storage.object_path(candidate.staging_key)
        try:
            identity = _file_identity(path)
            verify_private_object(candidate.staging_key, candidate.sha256,
                max_bytes=settings.MCP_RAG_MAX_UPLOAD_BYTES, expected_size=candidate.total_size)
            if identity != _file_identity(path):
                raise Conflict('Upload source changed')
        except (ObjectVerificationError, ValueError, OSError) as error:
            raise Conflict('Upload source changed') from error

    final_key = None
    try:
        with transaction.atomic():
            # Match cancellation/preview: users -> session -> project/KB -> job -> quota.
            list(get_user_model().objects.select_for_update().filter(
                pk__in={actor.pk, owner.pk}).order_by('pk'))
            check()
            if automatic and actor.pk != owner.pk:
                raise PermissionError('Automatic assignment acts only for the uploader')
            owner = get_user_model().objects.get(pk=owner.pk)
            session = UploadSession.objects.select_for_update().get(pk=session_id)
            if (session.user_id != owner.pk or session.intake_mode != 'automatic'
                    or session.routing_revision != expected_revision):
                raise Conflict('Upload binding changed')
            if assignment_claim is not None:
                _machine(settings.MCP_RAG_INTAKE_CLASSIFY_SERVICE_ACCOUNT_ID,
                         settings.MCP_RAG_INTAKE_CLASSIFY_SERVICE_CREDENTIAL_REVISION,
                         lock=True, binding=assignment_claim.machine_binding)
            try:
                project, libraries = _lock_project_scope(project_id)
            except PermissionDenied as error:
                raise Conflict('Upload target changed') from error
            library = next((row for row in libraries if row.pk == knowledge_base_id), None)
            if (project.policy_version != expected_project_version
                    or project.default_intake_knowledge_base_id != knowledge_base_id
                    or not _valid_destination(project, library)
                    or library.policy_version != expected_knowledge_base_version):
                raise Conflict('Upload target changed')
            if session.completed_version_id is not None:
                return _replay(session, library)
            current = _received(owner, session_id, expected_revision)
            if intake_preview._session_binding(current) != binding:
                raise Conflict('Upload source changed')
            job = UploadClassification.objects.select_for_update().filter(upload_session=session).first()
            if job is None or not _owner_current(owner, job) or job.claim_token:
                raise Conflict('Upload owner or classification changed')
            if assignment_claim is not None and (job.pk != assignment_claim.pk
                    or job.attempt_history != assignment_claim.attempt_history or job.result != assignment_claim.result):
                raise Conflict('Upload assignment claim changed')
            if (current_administrator(owner) is None
                    and not visible_to(owner, 'upload').filter(pk=library.pk).exists()):
                raise Conflict('Upload target permission changed')
            try:
                automatic_intake.require_reservation(session)
            except QuotaError as error:
                raise Conflict('Upload reservation changed') from error
            try:
                if _file_identity(path) != identity:
                    raise Conflict('Upload source changed')
            except (ValueError, OSError) as error:
                raise Conflict('Upload source changed') from error
            require_resource_capacity('upload_write')
            committed = DocumentVersion.objects.filter(document__knowledge_base=library).aggregate(
                total=Sum('size'))['total'] or 0
            reserved = UploadSession.objects.filter(knowledge_base=library).filter(
                Q(status='uploading') | Q(staging_cleanup_pending=True)).aggregate(
                total=Sum('total_size'))['total'] or 0
            if committed + reserved + session.total_size > settings.MCP_RAG_KB_UPLOAD_QUOTA_BYTES:
                raise QuotaExceeded('quota_exceeded')
            document = Document.objects.create(knowledge_base=library, name=session.name, created_by=owner)
            final_key = f'objects/{library.pk}/{session.sha256[:2]}/{session.upload_id.hex}'
            version = services._commit_received_version(session, library, document, 1,
                session.sha256, final_key)
            try:
                if _file_identity(path) != identity:
                    raise Conflict('Upload source changed')
            except (ValueError, OSError) as error:
                raise Conflict('Upload source changed') from error
            session.knowledge_base, session.document = library, document
            session.completed_version = version
            session.status, session.routing_status = 'finished', 'assigned'
            session.routing_revision += 1
            session.staging_cleanup_pending = True
            session.save(update_fields=['knowledge_base', 'document', 'completed_version', 'status',
                'routing_status', 'routing_revision', 'staging_cleanup_pending', 'updated_at'])
            if job.next_attempt_at is not None:
                job.next_attempt_at = None
                job.save(update_fields=['next_attempt_at', 'updated_at'])
            WorkspaceEvent.objects.create(actor=actor, version=version,
                action='upload_intake_auto_assigned' if automatic else 'upload_intake_assigned',
                target_type='upload_session', target_id=session.pk, revision=session.routing_revision,
                result='allowed', details={'owner_id': owner.pk, 'project_id': project.pk,
                    'knowledge_base_id': library.pk, 'previous_revision': expected_revision,
                    'routing_revision': session.routing_revision,
                    'project_policy_version': project.policy_version,
                    'knowledge_base_policy_version': library.policy_version,
                    'source_sha256': session.sha256,
                    'classification_result_sha256': intake_classification._digest(job.result) if job.result else None,
                    'reason': reason.strip()})
            check()
            transaction.on_commit(lambda: services.cleanup_upload_staging(session_id), robust=True)
            return _projection(session)
    except Exception:
        # Only this upload's unreferenced target may be compensated. Staging stays retryable.
        if final_key is not None and not DocumentVersion.objects.filter(object_key=final_key).exists():
            try:
                storage.delete(final_key)
            except (OSError, storage.StorageError):
                UploadSession.objects.filter(pk=session_id).update(cleanup_error='assignment_object_cleanup_failed')
        raise
