"""One manifest and frozen source horizons per offline recovery execution."""
from uuid import UUID

from django.conf import settings
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from knowledge_bases.models import AccessChange, KnowledgeBase
from knowledge_bases.recovery import quarantine_recovered_library, recovery_operator
from knowledge_bases.services import Conflict
from .models import RecoveryExecution
from .recovery import RecoveryManifest


def _offline():
    if not settings.MCP_RAG_RECOVERY_LOCK:
        raise PermissionDenied('Offline recovery lock is required')


def _plan(execution):
    return {'execution_id': str(execution.pk), 'library_id': execution.knowledge_base_id,
        'manifest_sha256': execution.manifest_sha256, 'scope': execution.scope_sha256,
        'access_start': execution.access_start, 'access_target': execution.access_target,
        'event_start': execution.event_start, 'event_target': execution.event_target}


def execution_plan(execution):
    from .recovery_replay import _digest
    manifest = RecoveryManifest.from_dict(execution.manifest)
    if _digest(manifest.to_dict()) != execution.manifest_sha256 or _digest(_plan(execution)) != execution.plan_sha256:
        raise ValueError('Recovery execution manifest or plan changed')
    return {**_plan(execution), 'plan_sha256': execution.plan_sha256}


def execution_observation(execution):
    """Freeze scan-sensitive state without changing the durable plan digest."""
    return (execution_plan(execution), execution.state, execution.access_cursor, execution.event_cursor)


def locked_execution(library, execution_id, *, allow_abandoned=False):
    from .recovery_replay import _scope
    if not transaction.get_connection().in_atomic_block:
        raise RuntimeError('Recovery execution requires a transaction')
    try:
        identifier = UUID(str(execution_id))
    except (ValueError, TypeError, AttributeError) as error:
        raise ValueError('Invalid recovery execution ID') from error
    execution = RecoveryExecution.objects.select_for_update().filter(pk=identifier, knowledge_base=library).first()
    if execution is None or execution.state == 'abandoned' and not allow_abandoned:
        raise Conflict('Recovery execution is unavailable')
    if not (library.recovery_authorization_pending and library.recovery_content_pending):
        raise PermissionDenied('Recovery fences must remain active')
    if execution.scope_sha256 != _scope(library):
        raise Conflict('Recovery execution scope changed')
    execution_plan(execution)
    return execution


@transaction.atomic
def begin_recovery_execution(actor, library_id, manifest, *, access_start, access_target,
                             event_start, event_target, expected_policy_version, reason):
    from .recovery_replay import _digest, _scope
    _offline()
    if (any(type(value) is not int or not 0 <= value <= 2**63 - 1 for value in
            (library_id, access_start, access_target, event_start, event_target, expected_policy_version))
            or not library_id or not expected_policy_version or access_start > access_target or event_start > event_target
            or not isinstance(reason, str) or not reason.strip() or len(reason) > 500):
        raise ValueError('Invalid recovery execution scope')
    manifest = RecoveryManifest.from_dict(manifest).to_dict()
    actor = recovery_operator(actor)
    library = KnowledgeBase.objects.select_for_update().select_related('project__organization').get(pk=library_id)
    if library.policy_version != expected_policy_version:
        raise Conflict('Recovery policy changed')
    if RecoveryExecution.objects.filter(knowledge_base=library).exclude(state='abandoned').exists():
        raise Conflict('An active recovery execution already exists')
    library = quarantine_recovered_library(actor, library.pk, authorization_unknown=True,
                                           content_unknown=True, reason=reason)
    execution = RecoveryExecution(knowledge_base=library, created_by=actor,
        manifest=manifest, manifest_sha256=_digest(manifest), scope_sha256=_scope(library),
        access_start=access_start, access_cursor=access_start, access_target=access_target,
        event_start=event_start, event_cursor=event_start, event_target=event_target, reason=reason.strip())
    execution.plan_sha256 = _digest(_plan(execution))
    execution.save(force_insert=True)
    library.policy_version += 1
    library.save(update_fields=['policy_version'])
    AccessChange.objects.create(knowledge_base=library, actor=actor, subject_id=actor.pk,
        policy_version=library.policy_version, action='recovery_begin', details={
            'execution_id': str(execution.pk), 'plan_sha256': execution.plan_sha256,
            'manifest_sha256': execution.manifest_sha256, 'reason': reason.strip()})
    return execution


@transaction.atomic
def recovery_execution_status(actor, library_id, execution_id):
    _offline()
    recovery_operator(actor)
    library = KnowledgeBase.objects.select_for_update().get(pk=library_id)
    execution = locked_execution(library, execution_id, allow_abandoned=True)
    return {'plan': execution_plan(execution), 'state': execution.state,
        'access_cursor': execution.access_cursor, 'event_cursor': execution.event_cursor,
        'policy_version': library.policy_version, 'traffic_permitted': False,
        'remaining': ['other_authorization_deltas', 'content_review_and_deletion',
                      'index_graph_rebuild', 'full_recovery_approval']}


@transaction.atomic
def abandon_recovery_execution(actor, library_id, execution_id, *, expected_policy_version, reason):
    _offline()
    if (type(expected_policy_version) is not int or expected_policy_version < 1
            or not isinstance(reason, str) or not reason.strip() or len(reason) > 500):
        raise ValueError('Invalid recovery abandonment')
    actor = recovery_operator(actor)
    library = KnowledgeBase.objects.select_for_update().get(pk=library_id)
    execution = locked_execution(library, execution_id)
    if library.policy_version != expected_policy_version:
        raise Conflict('Recovery policy changed')
    execution.state = 'abandoned'
    execution.abandoned_at = timezone.now()
    execution.save(update_fields=['state', 'abandoned_at'])
    library.policy_version += 1
    library.save(update_fields=['policy_version'])
    AccessChange.objects.create(knowledge_base=library, actor=actor, subject_id=actor.pk,
        policy_version=library.policy_version, action='recovery_abandon', details={
            'execution_id': str(execution.pk), 'plan_sha256': execution.plan_sha256, 'reason': reason.strip()})
    return execution
