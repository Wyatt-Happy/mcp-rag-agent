"""Bounded classification jobs; the database, not Celery, owns their state."""
import logging
import uuid
from contextlib import contextmanager
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from identity.models import ServiceAccount
from identity.services import (ServiceAccountDenied, authorize_service_account,
                               verify_service_account_audit_chain)
from knowledge_bases.services import Conflict
from operations.quota import QuotaError
from operations.resource_pressure import ResourcePressureError, require_resource_capacity

from . import automatic_intake, intake_classification, intake_preview, services
from .models import UploadClassification, UploadSession

CLASSIFICATION_LEASE = timedelta(seconds=60)


def _machine(account_id, credential_revision, *, lock=False, binding=None):
    if lock:
        ServiceAccount.objects.select_for_update().filter(pk=account_id).first()
    account = authorize_service_account(account_id, credential_revision=credential_revision,
                                        scope='documents.intake_classify')
    actual = {'account_id': account.pk, 'revision': account.revision,
              'credential_revision': account.credential_revision}
    if (not verify_service_account_audit_chain(account.pk)
            or binding is not None and actual != binding):
        raise ServiceAccountDenied('Classification service is not authorized')
    return actual


def _admission(account_id, credential_revision):
    if account_id is None or credential_revision is None or not automatic_intake.available():
        return {'status': 'disabled'}
    from ingestion.tasks import _broker_allowed
    if not _broker_allowed():
        return {'status': 'paused', 'reason_code': 'broker_unavailable'}
    try:
        _machine(account_id, credential_revision)
        require_resource_capacity('parse')
        require_resource_capacity('generate')
    except ServiceAccountDenied:
        return {'status': 'paused', 'reason_code': 'machine_unavailable'}
    except ResourcePressureError as error:
        return {'status': 'paused', 'reason_code': error.code}
    return None


def notify_upload_classification(session_id, expected_revision):
    """A lost notification never rolls back a committed receipt or owns work."""
    if _admission(settings.MCP_RAG_INTAKE_CLASSIFY_SERVICE_ACCOUNT_ID,
                  settings.MCP_RAG_INTAKE_CLASSIFY_SERVICE_CREDENTIAL_REVISION) is not None:
        return False
    from .tasks import classify_upload
    try:
        classify_upload.apply_async(args=(session_id, expected_revision), retry=False)
    except Exception:
        logging.getLogger(__name__).warning('upload_classification_notification_failed')
        return False
    return True


@contextmanager
def _locked(session_id, account_id, credential_revision):
    # All new paths use owner -> session -> machine -> classification -> quota.
    # No classification lock may precede the original owner/session path.
    with transaction.atomic():
        owner_id = UploadSession.objects.values_list('user_id', flat=True).get(pk=session_id)
        owner = get_user_model().objects.select_for_update().get(pk=owner_id)
        session = UploadSession.objects.select_for_update().get(pk=session_id, user=owner)
        if not automatic_intake.available():
            raise NotImplementedError('Private upload intake unavailable')
        machine = _machine(account_id, credential_revision, lock=True)
        job = UploadClassification.objects.select_for_update().filter(upload_session=session).first()
        yield owner, session, job, machine


def _owner_current(owner, job):
    try:
        automatic_intake.require_actor(owner)
        subject = intake_classification._subject(owner)
    except PermissionError:
        return False
    return (subject['identity_revision'] == job.owner_identity_revision
            and subject['managed_revision'] == job.owner_managed_revision
            and (job.owner_managed_revision is not None or settings.LOCAL_MODE))


def _response(session, status=None):
    return {'session_id': session.pk, 'status': status or session.routing_status,
            'routing_revision': session.routing_revision}


def _transition(session, job, machine, reason, *, result=None, retry=False):
    if reason in {'model_changed', 'stale_model'}:
        from .model_dependencies import interrupt_upload_locked
        interrupt_upload_locked(session)
        return _response(session)
    now = timezone.now()
    if retry and job.attempts >= 2:
        reason, retry = 'retry_exhausted', False
    session.routing_status = 'pending' if retry else 'needs_admin_review'
    session.routing_revision += 1
    session.save(update_fields=['routing_status', 'routing_revision', 'updated_at'])
    # Only a completed, unambiguous automatic classification gets a durable
    # default-assignment notice. Legacy and manual review rows have no notice.
    assignable = (reason == 'routing_uncalibrated' and result is not None
                  and result.get('outcome') == 'candidate' and result.get('reason_code') == 'single_candidate')
    if not retry:
        # No upload waits for an administrator: the workspace default library takes it.
        session_id, revision = session.pk, session.routing_revision

        def assign_default():
            from .intake_assignment import auto_assign_upload
            auto_assign_upload(session_id, expected_revision=revision if assignable else None)
        transaction.on_commit(assign_default, robust=True)
    if job.claim_token:
        history = [dict(item) for item in job.attempt_history]
        if (not history or history[-1]['attempt'] != job.attempts
                or history[-1]['source_revision'] != job.source_revision):
            raise Conflict('Classification attempt history changed')
        history[-1].update(finished_at=now.isoformat(), reason_code=reason,
            outcome=result['outcome'] if result is not None else 'invalidated',
            finished_machine_binding=machine)
        job.attempt_history = history
    job.last_error = reason
    if result is not None:
        job.result = result
    job.claim_token, job.locked_until, job.source_revision = '', None, None
    # Give the post-commit callback priority over a concurrent recovery scan.
    job.next_attempt_at = now + timedelta(seconds=30) if retry or assignable else None
    job.save()
    return _response(session)


def _legacy(session):
    if session.routing_status != 'needs_admin_review':
        session.routing_status = 'needs_admin_review'
        session.routing_revision += 1
        session.save(update_fields=['routing_status', 'routing_revision', 'updated_at'])
    # No historical identity, new task, error_code or human actor is invented.
    return {**_response(session), 'reason_code': 'legacy_identity_binding_missing'}


def _claim(session_id, expected_revision, account_id, credential_revision):
    with _locked(session_id, account_id, credential_revision) as (owner, session, job, machine):
        if (session.intake_mode != 'automatic' or session.status != 'received'
                or session.routing_revision != expected_revision):
            return _response(session, 'ignored'), None
        if job is None:
            return _legacy(session), None
        now = timezone.now()
        if session.routing_status != 'pending' or job.next_attempt_at is not None and job.next_attempt_at > now:
            return _response(session, 'ignored'), None
        if not _owner_current(owner, job):
            return _transition(session, job, machine, 'owner_identity_changed'), None
        if services._upload_expired(session):
            services.expire_upload(session.pk)
            session.refresh_from_db()
            return _response(session, 'ignored'), None
        if job.attempts >= 2:
            return _transition(session, job, machine, 'retry_exhausted'), None
        try:
            intake_preview._current_session(owner, session.pk, expected_revision)
            automatic_intake.require_reservation(session)
            source_identity = intake_classification._file_identity(
                intake_classification.storage.object_path(session.staging_key))
            if source_identity[2] != session.total_size:
                raise ValueError('intake_source_changed')
        except Conflict as error:
            return _transition(session, job, machine,
                'model_changed' if str(error) == 'model_changed' else 'stale_scope'), None
        except (PermissionError, QuotaError):
            return _transition(session, job, machine, 'stale_scope'), None
        except ValueError as error:
            if str(error) != 'intake_source_changed':
                raise
            return _transition(session, job, machine, 'stale_scope'), None
        if job.claim_token:
            raise Conflict('Classification lease changed')
        if len(job.attempt_history) != job.attempts:
            raise Conflict('Classification attempt history changed')
        job.attempts += 1
        session.routing_status = 'classifying'
        session.routing_revision += 1
        session.save(update_fields=['routing_status', 'routing_revision', 'updated_at'])
        job.source_revision = session.routing_revision
        job.claim_token = uuid.uuid4().hex
        job.locked_until = now + CLASSIFICATION_LEASE
        job.next_attempt_at = None
        job.machine_binding, job.result, job.last_error = machine, {}, ''
        job.attempt_history = [*job.attempt_history, {'attempt': job.attempts,
            'source_revision': job.source_revision, 'machine_binding': machine,
            'started_at': now.isoformat(), 'finished_at': None, 'outcome': None, 'reason_code': None}]
        job.save()
        binding = intake_preview._session_binding(session)
        return _response(session), (owner, job.claim_token, job.source_revision, machine, binding, source_identity)


def _guard(session_id, token, revision, machine, binding, source_identity):
    from .model_dependencies import require_upload_models

    def verify(session, job):
        require_upload_models(session)
        if (job is None or session.status != 'received' or session.routing_status != 'classifying'
                or session.routing_revision != revision or job.source_revision != revision
                or job.claim_token != token or job.machine_binding != machine
                or job.locked_until is None or job.locked_until <= timezone.now()):
            raise Conflict('Classification lease changed')
        if not _owner_current(session.user, job):
            raise PermissionError('Upload identity changed')
        if (services._upload_expired(session) or intake_preview._session_binding(session) != binding
                or intake_classification._file_identity(
                    intake_classification.storage.object_path(session.staging_key)) != source_identity):
            raise Conflict('intake_source_changed')

    if not automatic_intake.available():
        raise NotImplementedError('Private upload intake unavailable')
    _machine(machine['account_id'], machine['credential_revision'], binding=machine)
    session = UploadSession.objects.get(pk=session_id)
    job = UploadClassification.objects.filter(upload_session=session).first()
    verify(session, job)
    if job.locked_until - timezone.now() <= CLASSIFICATION_LEASE / 2:
        # Race recovery under the original lock order. Never extend a lost
        # claim or move the expiry of the upload itself.
        with _locked(session_id, machine['account_id'], machine['credential_revision']) as (
                _, session, job, current_machine):
            if current_machine != machine:
                raise ServiceAccountDenied('Classification service is not authorized')
            verify(session, job)
            automatic_intake.require_reservation(session)
            now = timezone.now()
            if job.locked_until <= now or services._upload_expired(session):
                raise Conflict('Classification lease changed')
            if job.locked_until - now <= CLASSIFICATION_LEASE / 2:
                job.locked_until = now + CLASSIFICATION_LEASE
                job.save(update_fields=['locked_until'])
    return True


def _finish(session_id, claim, *, result=None, invalidated=None, catalog=None, selection=None):
    _, token, revision, machine, binding, source_identity = claim
    with _locked(session_id, machine['account_id'], machine['credential_revision']) as (
            owner, session, job, current_machine):
        # Reject late work before interpreting an old result or invalidation.
        if (job is None or session.status != 'received' or session.routing_status != 'classifying'
                or session.routing_revision != revision or job.source_revision != revision
                or job.claim_token != token or job.locked_until is None or job.locked_until <= timezone.now()):
            return _response(session, 'ignored')
        if current_machine != machine or job.machine_binding != machine:
            return _response(session, 'ignored')
        if services._upload_expired(session):
            services.expire_upload(session.pk)
            session.refresh_from_db()
            return _response(session, 'ignored')
        if not _owner_current(owner, job):
            return _transition(session, job, current_machine, 'owner_identity_changed')
        if intake_preview._session_binding(session) != binding:
            return _transition(session, job, current_machine, 'stale_scope')
        try:
            if intake_classification._file_identity(
                    intake_classification.storage.object_path(session.staging_key)) != source_identity:
                return _transition(session, job, current_machine, 'stale_scope')
            intake_preview._current_session(owner, session.pk, revision)
            automatic_intake.require_reservation(session)
        except (PermissionError, Conflict, QuotaError):
            return _transition(session, job, current_machine, 'stale_scope')
        except ValueError as error:
            if str(error) != 'intake_source_changed':
                raise
            return _transition(session, job, current_machine, 'stale_scope')
        if invalidated is not None:
            return _transition(session, job, current_machine, invalidated)
        if intake_classification._catalog(owner) != catalog:
            return _transition(session, job, current_machine, 'stale_scope')
        if intake_classification._selection() != selection:
            return _transition(session, job, current_machine, 'model_changed')
        reason = 'routing_uncalibrated' if result['outcome'] == 'candidate' else result['reason_code']
        return _transition(session, job, current_machine, reason, result=result,
                           retry=result['outcome'] == 'retryable_error')


def process_upload_classification(session_id, *, expected_revision, service_account_id,
                                  service_credential_revision):
    """Claim once, call the original guarded b1 outside locks, conditionally save."""
    if any(type(value) is not int or value < 1 for value in (session_id, expected_revision)):
        raise ValueError('Invalid classification notification')
    paused = _admission(service_account_id, service_credential_revision)
    if paused is not None:
        return paused
    try:
        response, claim = _claim(session_id, expected_revision, service_account_id, service_credential_revision)
        if claim is None:
            return response
        owner, token, revision, machine, binding, source_identity = claim
        catalog = intake_classification._catalog(owner)
        selection = intake_classification._selection()
        try:
            result = intake_classification.propose_upload_route(owner, session_id, expected_revision=revision,
                guard=lambda: _guard(session_id, token, revision, machine, binding, source_identity))
        except (PermissionError, Conflict, QuotaError) as error:
            reason = 'model_changed' if str(error) in {'stale_model', 'model_changed'} else 'stale_scope'
            return _finish(session_id, claim, invalidated=reason)
        except ValueError as error:
            if str(error) != 'intake_source_changed':
                raise
            return _finish(session_id, claim, invalidated='stale_scope')
        return _finish(session_id, claim, result=result, catalog=catalog, selection=selection)
    except ServiceAccountDenied:
        # A revoked machine may close its stream but has no authority to write.
        return {'session_id': session_id, 'status': 'ignored'}
    except NotImplementedError:
        return {'session_id': session_id, 'status': 'paused'}


def reconcile_upload_classification(*, limit=20):
    """Recover bounded leases and rediscover committed receipts after lost notices."""
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError('Invalid classification scan bound')
    account_id = settings.MCP_RAG_INTAKE_CLASSIFY_SERVICE_ACCOUNT_ID
    credential_revision = settings.MCP_RAG_INTAKE_CLASSIFY_SERVICE_CREDENTIAL_REVISION
    paused = _admission(account_id, credential_revision)
    if paused is not None:
        return {**paused, 'notified': 0}
    now = timezone.now()
    candidates = list(UploadSession.objects.filter(intake_mode='automatic', status='received',
        routing_status__in=['pending', 'classifying', 'needs_admin_review']).filter(
            Q(routing_status__in=['pending', 'classifying'], classification__isnull=True)
            | Q(routing_status='needs_admin_review', classification__next_attempt_at__lte=now,
                classification__last_error='routing_uncalibrated', classification__result__outcome='candidate',
                classification__result__reason_code='single_candidate')
            | Q(routing_status='classifying', classification__locked_until__lte=now)
            | (Q(routing_status='pending') & (Q(classification__next_attempt_at__isnull=True)
                 | Q(classification__next_attempt_at__lte=now)))).order_by('pk').values_list(
                     'pk', 'routing_status', 'routing_revision')[:limit])
    notified = 0
    for session_id, status, revision in candidates:
        try:
            if status == 'needs_admin_review':
                from .intake_assignment import auto_assign_upload
                auto_assign_upload(session_id, expected_revision=revision, recovery=True)
                continue
            with _locked(session_id, account_id, credential_revision) as (owner, session, job, machine):
                if session.status != 'received' or session.routing_status not in {'pending', 'classifying'}:
                    continue
                if job is None:
                    _legacy(session)
                    continue
                if services._upload_expired(session):
                    services.expire_upload(session.pk)
                    continue
                if session.routing_status == 'classifying':
                    if job.locked_until is not None and job.locked_until <= timezone.now():
                        _transition(session, job, machine, 'lease_expired', retry=True)
                    continue
                if not _owner_current(owner, job):
                    _transition(session, job, machine, 'owner_identity_changed')
                    continue
                if job.next_attempt_at is not None and job.next_attempt_at > timezone.now():
                    continue
                revision = session.routing_revision
            if notify_upload_classification(session_id, revision):
                notified += 1
        except (ServiceAccountDenied, NotImplementedError):
            return {'status': 'paused', 'notified': notified}
    return {'status': 'scanned', 'notified': notified}
