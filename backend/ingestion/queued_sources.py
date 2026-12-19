"""Bounded logical cancellation of proven ordinary, never-started parse work."""
from time import monotonic

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from documents.models import Document, DocumentDeletion, DocumentEvent, DocumentVersion, UploadSession
from identity.models import BreakGlassAccount, BreakGlassEvent, IdentityState, ManagedLocalIdentity
from knowledge_bases.models import (
    AccessGrant, ActionGrant, KnowledgeBase, Organization, OrganizationMembership,
    Project, ProjectActionGrant, ProjectMembership,
)
from knowledge_bases.services import visible_to
from operations.recovery_gate import recovery_locked
from reviews.models import EvidenceFeedback

from .models import ContentChunk, MineruJob, ParseArtifact, ParseTask
from .safety import sandbox_record
from .services import _ordinary_parse_lifecycle_retained


class QueuedSourceUnavailable(ValueError):
    """An ordinary mutation cannot establish complete source/authorization truth."""


def _ordinary_source_visibility():
    if (getattr(settings, 'MCP_RAG_DOCUMENT_RLS_ENABLED', False)
            or getattr(settings, 'MCP_RAG_NATIVE_TEXT_EXECUTION_DATABASE_BINDING', None) is not None):
        raise QueuedSourceUnavailable('ordinary_source_visibility_unverified')
    from operations.recovery_index_inventory import _Incomplete, _inventory_visibility
    models = (get_user_model(), IdentityState, ManagedLocalIdentity, BreakGlassAccount,
        BreakGlassEvent, AccessGrant, ActionGrant, ProjectActionGrant, OrganizationMembership,
        ProjectMembership, Organization, Project, KnowledgeBase, Document, DocumentVersion,
        DocumentDeletion, DocumentEvent, UploadSession, ParseTask, ParseArtifact,
        ContentChunk, MineruJob, EvidenceFeedback)
    try:
        _inventory_visibility(monotonic() + 5, models=models,
            unavailable_reason='ordinary_source_visibility_unverified')
    except _Incomplete:
        raise QueuedSourceUnavailable('ordinary_source_visibility_unverified') from None
    # Extra native association columns must not disappear behind an older ORM.
    models = (ParseTask, DocumentVersion, DocumentEvent, UploadSession)
    expected = {(model._meta.db_table, field.column)
                for model in models for field in model._meta.local_fields}
    with connection.cursor() as cursor:
        cursor.execute("""SELECT c.relname,a.attname FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_catalog.pg_attribute a ON a.attrelid=c.oid
            WHERE n.nspname='public' AND c.relname=ANY(%s)
                AND a.attnum>0 AND NOT a.attisdropped""",
            [[model._meta.db_table for model in models]])
        actual = set(cursor.fetchall())
    if actual != expected or any(name.startswith('initial_parse_')
            or name.startswith('completion_source_') for table, name in actual):
        raise QueuedSourceUnavailable('ordinary_source_visibility_unverified')


def _initial_queued_state(task):
    if (task.status != ParseTask.Status.QUEUED or type(task.attempt) is not int or task.attempt != 0
            or type(task.generation) is not int or task.generation != 1
            or task.started_at is not None or task.completed_at is not None
            or task.sandbox_status != ParseTask.SandboxStatus.QUEUED
            or _ordinary_parse_lifecycle_retained(task)):
        return 'skipped'
    record = task.sandbox_record
    expected = sandbox_record(task.parser)
    if (type(record) is not dict or set(record) - {*expected, 'quota', 'resource_pause'}
            or any(record.get(name) != value for name, value in expected.items())):
        return 'unavailable'
    return None


def _source_permission_outcome(actor, library, task):
    state = IdentityState.objects.filter(user_id=actor.pk).first()
    if (state is None or type(state.revision) is not int
            or state.revision < task.source_identity_revision):
        return 'unavailable'
    if not actor.is_active or state.revision != task.source_identity_revision:
        return 'cancelled'
    # Missing/expired MFA or an emergency identity is not an ordinary ACL denial.
    from identity.mfa import guard_managed_identity
    if not guard_managed_identity(KnowledgeBase.objects.filter(pk=library.pk), actor).exists():
        return 'unavailable'
    if any(visible_to(actor, action).filter(pk=library.pk).exists() for action in ('upload', 'read')):
        return 'skipped'
    # With no original scope record, absence is ambiguous, even with full SELECT.
    if not (AccessGrant.objects.filter(user_id=actor.pk, knowledge_base_id=library.pk).exists()
            or ProjectMembership.objects.filter(user_id=actor.pk, project_id=library.project_id).exists()
            or OrganizationMembership.objects.filter(
                user_id=actor.pk, organization_id=library.project.organization_id).exists()):
        return 'unavailable'
    return 'cancelled'


@transaction.atomic
def _coordinate_queued_source(task_id):
    # The snapshot locates locks only. Never infer a source from upload/creator.
    snapshot = ParseTask.objects.filter(pk=task_id).values(
        'source_actor_id', 'version_id', 'version__document__knowledge_base_id').first()
    if snapshot is None:
        return 'skipped'
    actor_id = snapshot['source_actor_id']
    if type(actor_id) is not int or actor_id < 1:
        return 'unavailable'
    actor = get_user_model().objects.select_for_update().filter(pk=actor_id).first()
    library = KnowledgeBase.objects.select_for_update().filter(
        pk=snapshot['version__document__knowledge_base_id']).first()
    task = ParseTask.objects.select_for_update().filter(pk=task_id).first()
    if task is None:
        return 'skipped'
    version = DocumentVersion.objects.select_for_update().filter(pk=task.version_id).first()
    if recovery_locked():
        return 'recovery_in_progress'
    _ordinary_source_visibility()
    if (actor is None or library is None or version is None
            or task.source_actor_id != actor_id or task.version_id != snapshot['version_id']
            or version.document.knowledge_base_id != library.pk
            or type(task.source_identity_revision) is not int or task.source_identity_revision < 1
            or library.recovery_content_pending):
        return 'unavailable'
    outcome = _initial_queued_state(task)
    if outcome is not None:
        return outcome
    if (version.status not in {DocumentVersion.Status.RECEIVED, DocumentVersion.Status.PROCESSING}
            or DocumentDeletion.objects.filter(version_id=version.pk).exists()
            or ParseArtifact.objects.filter(task_id=task.pk).exists()
            or ContentChunk.objects.filter(version_id=version.pk).exists()
            or MineruJob.objects.filter(task_id=task.pk).exists()
            or EvidenceFeedback.objects.filter(reprocess_task_id=task.pk).exists()
            or ParseTask.objects.filter(version_id=version.pk).exclude(pk=task.pk).exists()):
        return 'skipped'
    outcome = _source_permission_outcome(actor, library, task)
    if outcome != 'cancelled':
        return outcome
    _ordinary_source_visibility()
    if recovery_locked():
        return 'recovery_in_progress'
    task.status = ParseTask.Status.CANCELLED
    task.error_code = 'source_actor_not_authorized'
    task.completed_at = timezone.now()  # Logical decision, never a process-stop proof.
    task.save(update_fields=['status', 'error_code', 'completed_at', 'updated_at'])
    return 'cancelled'


def reconcile_queued_sources(*, limit=100, after_task_id=0):
    """Scan at most limit queued PKs; preserve all allocations and other tables."""
    if (type(limit) is not int or not 1 <= limit <= 1000
            or type(after_task_id) is not int or not 0 <= after_task_id < 2**63):
        raise ValueError('Invalid queued source reconciliation bounds')
    result = {'scanned': 0, 'cancelled': 0, 'skipped': 0, 'unavailable': 0,
        'last_scanned_id': after_task_id, 'exhausted': False,
        'resource_coordination_required_ids': []}
    if recovery_locked():
        return {**result, 'pause_reason': 'recovery_in_progress'}
    try:
        _ordinary_source_visibility()
        ids = list(ParseTask.objects.filter(status=ParseTask.Status.QUEUED, pk__gt=after_task_id)
            .order_by('pk').values_list('pk', flat=True)[:limit])
    except DatabaseError:
        raise QueuedSourceUnavailable('ordinary_source_visibility_unverified') from None
    result['exhausted'] = len(ids) < limit
    for task_id in ids:
        if recovery_locked():
            result.update(exhausted=False, pause_reason='recovery_in_progress')
            break
        try:
            outcome = _coordinate_queued_source(task_id)
        except QueuedSourceUnavailable:
            result.update(exhausted=False, pause_reason='ordinary_source_visibility_unverified')
            break
        except DatabaseError:
            outcome = 'unavailable'
        if outcome == 'recovery_in_progress':
            result.update(exhausted=False, pause_reason=outcome)
            break
        result['scanned'] += 1
        result[outcome] += 1
        result['last_scanned_id'] = task_id
        if outcome == 'cancelled':
            # These IDs require separate resource coordination; no claim that a
            # reservation exists or that unknown use can be released/confirmed.
            result['resource_coordination_required_ids'].append(task_id)
    return result
