"""Actual upload model-use bindings; immutable originals are never rewound."""
from django.db import transaction
from django.utils import timezone

from knowledge_bases.services import Conflict


def require_upload_models(session, *, lock=False, allow_published=True):
    from model_gateway.configuration import snapshot_is_current
    if session.model_interrupted_at is not None:
        raise Conflict('model_changed')
    if allow_published and session.completed_version_id and session.completed_version.status == 'searchable':
        return True
    if (not isinstance(session.model_dependencies, dict)
            or any(not snapshot_is_current(snapshot, purpose, lock=lock)
                for purpose, snapshot in session.model_dependencies.items())):
        raise Conflict('model_changed')
    return True


@transaction.atomic
def bind_upload_model_dependency(session_id, purpose, snapshot):
    from model_gateway.configuration import assert_configuration_current
    from .models import UploadSession
    assert_configuration_current(snapshot, purpose, lock=True)
    session = UploadSession.objects.select_for_update().get(pk=session_id)
    require_upload_models(session)
    if session.status not in {'received', 'finished'}:
        raise Conflict('Upload model binding unavailable')
    dependencies = dict(session.model_dependencies)
    dependencies[purpose] = dict(snapshot)
    session.model_dependencies = dependencies
    session.save(update_fields=['model_dependencies', 'updated_at'])
    return dependencies


def interrupt_upload_locked(session):
    """Caller owns session lock; preserve files, bytes, attempts and assignment."""
    from .models import UploadClassification, UploadGroupShare
    if session.model_interrupted_at is not None:
        return False
    # A committed searchable original and its shared asset survive a switch.
    if session.completed_version_id and session.completed_version.status == 'searchable':
        return False
    now = timezone.now()
    session.model_interrupted_at, session.error_code = now, 'model_changed'
    fields = ['model_interrupted_at', 'error_code', 'updated_at']
    if session.intake_mode == 'automatic' and session.completed_version_id is None:
        session.status, session.routing_status = 'rejected', 'failed'
        session.routing_revision += 1
        fields += ['status', 'routing_status', 'routing_revision']
    session.save(update_fields=fields)
    job = UploadClassification.objects.select_for_update().filter(upload_session=session).first()
    if job is not None:
        history = [dict(item) for item in job.attempt_history]
        if history and history[-1].get('finished_at') is None:
            history[-1].update(finished_at=now.isoformat(), reason_code='model_changed', outcome='invalidated')
        job.attempt_history = history
        job.last_error = 'model_changed'
        job.claim_token, job.locked_until, job.source_revision, job.next_attempt_at = '', None, None, None
        job.save()
    UploadGroupShare.objects.filter(upload_session=session, status='pending').update(
        status='rejected', reason_code='upload_failed', next_attempt_at=None, updated_at=now)
    return True
