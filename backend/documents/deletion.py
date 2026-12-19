"""Authorized withdrawal and retryable purge of source/parse/index assets.

core_purged deliberately excludes backup cycles and retained downstream copies.
Unsupported review/training and unknown memory assets block file removal.
"""
import hashlib
import json
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import DatabaseError, connection, transaction
from django.utils import timezone
from identity.administration import current_administrator
from identity.mfa import managed_session_allowed
from identity.models import IdentityState, ManagedLocalIdentity
from knowledge_bases.models import KnowledgeBase, Project
from knowledge_bases.services import visible_projects, visible_to
from .governance import GovernanceConflict, RetentionBlocked, ensure_version_deletable
from .deletion_approval_binding import (
    current_deletion_approval, deletion_approval_context, deletion_notification_approval,
    record_deletion_approval, recorded_deletion_approval,
)
from .models import (
    Document, DocumentDeletion, DocumentDeletionApproval, DocumentDeletionObjectIntent,
    DocumentDeletionObjectReceipt, DocumentDeletionWorkerTask, DocumentEvent, DocumentVersion,
    StandardProofRetirement,
)
from .storage import delete, object_path, object_size, sha256 as object_sha256
from .standard_retention import _proof_projects, current_standard_proof_retention
from .verification import ObjectVerificationError, verify_private_object


def _retire_graph(version_id, actor):
    if settings.MCP_RAG_KNOWLEDGE_GRAPH_ENABLED:
        from knowledge_graph.deletion import retire_version_graph
        retire_version_graph(version_id, actor)


def _graph_pending(version_id):
    if not settings.MCP_RAG_KNOWLEDGE_GRAPH_ENABLED:
        return False
    from knowledge_graph.deletion import version_assets_pending
    return version_assets_pending(version_id)


def _ensure_deletion_permissions(actor, library, project_ids):
    if (not visible_to(actor, 'manage').filter(pk=library.pk).exists()
            or set(visible_projects(actor, 'manage').filter(pk__in=project_ids - {library.project_id})
                   .values_list('pk', flat=True)) != project_ids - {library.project_id}
            or not managed_session_allowed(actor.pk, actor._mfa_revision)):
        raise PermissionDenied('Deletion action is not permitted')


def _lock_restricted_deletion_scope(version_id, expected_revision):
    from operations.database_roles import DatabaseRoleError
    from .deletion_approval_inspection import inspect_deletion_approval_scope
    with connection.cursor() as cursor:
        cursor.execute("""SELECT current_user,current_database(),r.rolname,o.rolname
            FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            JOIN pg_catalog.pg_roles r ON r.oid=p.proowner
            JOIN pg_catalog.pg_class c ON c.relnamespace=n.oid AND c.relname='documents_documentdeletionapproval'
            JOIN pg_catalog.pg_roles o ON o.oid=c.relowner
            WHERE n.nspname='public' AND p.proname='mra_deletion_approval_lock_scope'
                AND p.proargtypes='20 20'::oidvector""")
        bindings = cursor.fetchall()
    if len(bindings) != 1:
        raise PermissionDenied('Complete deletion scope is unavailable')
    runtime, database, cleanup, owner = bindings[0]
    try:
        inspection = inspect_deletion_approval_scope(runtime_role=runtime, cleanup_role=cleanup,
            owner_role=owner, database_name=database)
    except DatabaseRoleError:
        raise PermissionDenied('Complete deletion scope is unavailable') from None
    if not inspection['passed']:
        raise PermissionDenied('Complete deletion scope is unavailable')
    try:
        with transaction.atomic(), connection.cursor() as cursor:
            cursor.execute('SELECT public.mra_deletion_approval_lock_scope(%s,%s)', [version_id, expected_revision])
            if cursor.fetchone()[0] != version_id:
                raise GovernanceConflict('Deletion source scope changed')
    except DatabaseError as error:
        diagnostic = getattr(getattr(error.__cause__, 'diag', None), 'message_primary', '')
        if diagnostic in {'deletion_scope_source_changed', 'deletion_approval_revision_changed'}:
            raise GovernanceConflict('Deletion source scope changed') from None
        raise PermissionDenied('Complete deletion scope is unavailable') from None


def _lock_deletion_scope(actor, version_id, expected_revision):
    if (getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False) is True
            and current_administrator(actor) is None):
        raise PermissionDenied('Workspace original deletion requires the administrator')
    if (not isinstance(actor, get_user_model()) or settings.MCP_RAG_RECOVERY_LOCK
            or any(type(value) is not int or not 0 < value < 2**63 for value in (
                actor.pk, getattr(actor, '_identity_revision', None), getattr(actor, '_mfa_revision', None)))):
        raise PermissionDenied('Deletion requires authenticated identity and MFA')
    responsible_id = ManagedLocalIdentity.objects.filter(user_id=actor.pk).values_list('responsible_id', flat=True).first()
    users = {user.pk: user for user in get_user_model().objects.select_for_update(no_key=True).filter(
        pk__in={actor.pk, responsible_id} - {None}).order_by('pk')}
    identity = IdentityState.objects.select_for_update().filter(user_id=actor.pk).first()
    factor = ManagedLocalIdentity.objects.select_for_update().filter(user_id=actor.pk).first()
    if (actor.pk not in users or not users[actor.pk].is_active or identity is None or factor is None
            or identity.revision != actor._identity_revision or factor.revision != actor._mfa_revision
            or factor.responsible_id != responsible_id
            or not managed_session_allowed(actor.pk, actor._mfa_revision)):
        raise PermissionDenied('Deletion approval identity changed')
    if connection.vendor == 'postgresql':
        with connection.cursor() as cursor:
            cursor.execute('SELECT bool_or(pg_catalog.row_security_active(name::regclass)) '
                'FROM pg_catalog.unnest(%s::text[]) AS names(name)', [[
                    'documents_standardgovernancerevision', 'documents_projectstandardadoption',
                    'documents_standardproofretention', 'documents_standardproofretentionevent',
                    'documents_documentdeletionapproval', 'documents_standardproofretirement']])
            if cursor.fetchone()[0]:
                _lock_restricted_deletion_scope(version_id, expected_revision)
    candidate = DocumentVersion.objects.select_related('document__knowledge_base').filter(pk=version_id).first()
    if candidate is None:
        raise PermissionDenied('Deletion action is not permitted')
    source_project_id = candidate.document.knowledge_base.project_id
    project_ids = _proof_projects(candidate) | {source_project_id}
    projects = list(Project.objects.select_for_update().filter(pk__in=project_ids).order_by('pk'))
    if len(projects) != len(project_ids):
        raise PermissionDenied('Deletion action is not permitted')
    library = KnowledgeBase.objects.select_for_update().get(pk=candidate.document.knowledge_base_id)
    document = Document.objects.select_for_update().get(pk=candidate.document_id)
    version = DocumentVersion.objects.select_for_update(of=('self',)).select_related(
        'document__knowledge_base').get(pk=version_id)
    if (version.document_id != document.pk or document.knowledge_base_id != library.pk
            or library.project_id != source_project_id
            or _proof_projects(version) | {source_project_id} != project_ids):
        raise GovernanceConflict('Deletion source scope changed')
    _ensure_deletion_permissions(actor, library, project_ids)
    return users[actor.pk], library, version, project_ids


@transaction.atomic
def request_version_deletion(actor, version_id, expected_revision, reason):
    if (any(type(value) is not int or not 0 < value < 2**63 for value in (version_id, expected_revision))
            or not isinstance(reason, str) or not reason.strip() or len(reason) > 500):
        raise ValueError('Invalid deletion request')
    with deletion_approval_context(actor, version_id, expected_revision):
        return _request_version_deletion(actor, version_id, expected_revision, reason.strip())


def _request_version_deletion(actor, version_id, expected_revision, reason):
    user, library, version, project_ids = _lock_deletion_scope(actor, version_id, expected_revision)
    current = DocumentDeletion.objects.select_for_update().filter(version=version).first()
    if current and (current.requested_by_id != actor.pk
                    or current.identity_revision != actor._identity_revision
                    or current.mfa_revision != actor._mfa_revision):
        raise PermissionDenied('Deletion approval requires explicit reapproval')
    if current and (current.source_key != version.object_key or current.source_sha256 != version.sha256
                    or current.source_size != version.size):
        raise GovernanceConflict('Immutable source changed')
    if current and current.policy_version != library.policy_version:
        raise PermissionDenied('Deletion approval scope changed')
    if current and version.status != DocumentVersion.Status.WITHDRAWN:
        raise GovernanceConflict('Deletion source state changed')
    ensure_version_deletable(version.pk)
    current_standard_proof_retention(version.pk)
    if not current or current.status != 'core_purged':
        try:
            verify_private_object(version.object_key, version.sha256,
                                  expected_size=version.size, max_bytes=settings.MCP_RAG_MAX_UPLOAD_BYTES)
        except ObjectVerificationError:
            raise GovernanceConflict('Deletion source integrity changed') from None
    _ensure_deletion_permissions(actor, library, project_ids)
    if current and current.status in {'pending', 'core_purged'}:
        current_deletion_approval(current, actor=actor)
        if expected_revision not in {current.requested_revision, version.governance_revision} or current.reason != reason:
            raise GovernanceConflict('Deletion request changed')
        return current
    if current:
        raise GovernanceConflict('Deletion requires explicit reapproval')
    if version.governance_revision != expected_revision:
        raise GovernanceConflict('Governance revision changed')
    current = DocumentDeletion.objects.create(version=version, **{
        'requested_by': user, 'identity_revision': actor._identity_revision,
        'mfa_revision': actor._mfa_revision, 'requested_revision': expected_revision,
        'policy_version': library.policy_version, 'source_key': version.object_key,
        'source_sha256': version.sha256, 'source_size': version.size, 'reason': reason,
        'status': 'pending', 'blocked_reason': '', 'remaining_asset_groups': [], 'requested_at': timezone.now(),
    })
    record_deletion_approval(current)
    version.status = DocumentVersion.Status.WITHDRAWN
    version.governance_revision += 1
    version.save(update_fields=['status', 'governance_revision'])
    from ingestion.deletion import cancel_version_work
    cancel_version_work(version.pk)
    from conversation.deletion import retire_version_memory
    retire_version_memory(version.pk)
    from agents.deletion import retire_version_results
    retire_version_results(version.pk)
    _retire_graph(version.pk, user)
    from reviews.deletion import retire_version_reviews
    retire_version_reviews(version.pk, user)
    from reviews.training_deletion import retire_version_training
    retire_version_training(version.pk, user)
    _ensure_deletion_permissions(actor, library, project_ids)
    DocumentEvent.objects.create(event_key=f'delete-core:{version.pk}:{expected_revision}',
                                 event_type='document.version.delete_core', version=version,
                                 payload={'version_id': version.pk, 'request_revision': expected_revision,
                                          'actor_id': actor.pk, 'policy_version': library.policy_version, 'reason': reason})
    return current


@transaction.atomic
def reapprove_version_deletion(actor, deletion_id, expected_revision, expected_deletion_revision, reason):
    if (any(type(value) is not int or not 0 < value < 2**63 for value in (
                deletion_id, expected_revision, expected_deletion_revision))
            or not isinstance(reason, str) or not reason.strip() or len(reason) > 500):
        raise ValueError('Invalid deletion reapproval')
    candidate = DocumentDeletion.objects.filter(pk=deletion_id).values('version_id').first()
    if candidate is None:
        raise PermissionDenied('Deletion action is not permitted')
    with deletion_approval_context(actor, candidate['version_id'], expected_revision):
        user, library, version, project_ids = _lock_deletion_scope(actor, candidate['version_id'], expected_revision)
        operation = DocumentDeletion.objects.select_for_update().filter(pk=deletion_id, version=version).first()
        if operation is None:
            raise GovernanceConflict('Deletion source scope changed')
        if (operation.status not in {'pending', 'blocked'} or version.status != 'withdrawn'
                or operation.source_key != version.object_key or operation.source_sha256 != version.sha256
                or operation.source_size != version.size):
            raise GovernanceConflict('Deletion source state changed')
        previous = recorded_deletion_approval(operation)
        reason = reason.strip()
        ensure_version_deletable(version.pk)
        current_standard_proof_retention(version.pk)
        # A source this deletion already removed is proven by its own receipt.
        if not _source_receipted(operation, version.object_key, version.sha256, version.size):
            try:
                verify_private_object(version.object_key, version.sha256,
                                      expected_size=version.size, max_bytes=settings.MCP_RAG_MAX_UPLOAD_BYTES)
            except ObjectVerificationError:
                raise GovernanceConflict('Deletion source integrity changed') from None
        _ensure_deletion_permissions(actor, library, project_ids)
        if (previous.origin == 'authenticated' and operation.requested_revision == expected_revision
                and previous.previous_revision == expected_deletion_revision):
            current_deletion_approval(operation, actor=actor)
            if (operation.status != 'pending' or operation.reason != reason
                    or operation.policy_version != library.policy_version):
                raise GovernanceConflict('Deletion reapproval changed')
            return operation
        if (operation.requested_revision != expected_deletion_revision
                or version.governance_revision != expected_revision
                or expected_revision <= expected_deletion_revision):
            raise GovernanceConflict('Deletion reapproval revision changed')
        # The shared Version/Deletion locks stabilize this append-only receipt set.
        receipts = list(StandardProofRetirement.objects.filter(deletion_id=operation.pk).only(
            'id', 'deletion_id', 'version_id', 'deletion_revision', 'result').order_by('pk'))
        if (len(receipts) > 1 or receipts and (receipts[0].version_id != version.pk
                or receipts[0].deletion_revision >= expected_revision or receipts[0].result != 'retired')):
            raise GovernanceConflict('Deletion retirement binding changed')
        operation.requested_by = user
        operation.identity_revision = actor._identity_revision
        operation.mfa_revision = actor._mfa_revision
        operation.policy_version = library.policy_version
        operation.requested_revision = expected_revision
        operation.reason = reason
        operation.status = 'pending'
        operation.blocked_reason = ''
        operation.remaining_asset_groups = []
        operation.save(update_fields=['requested_by', 'identity_revision', 'mfa_revision', 'policy_version',
            'requested_revision', 'reason', 'status', 'blocked_reason', 'remaining_asset_groups'])
        record_deletion_approval(operation, previous_revision=expected_deletion_revision,
                                continue_retirement=receipts[0] if receipts else None)
        version.governance_revision += 1
        version.save(update_fields=['governance_revision'])
        _ensure_deletion_permissions(actor, library, project_ids)
        payload = {'version_id': version.pk, 'request_revision': expected_revision,
                   'actor_id': actor.pk, 'policy_version': library.policy_version}
        if not receipts:
            payload['reason'] = reason
        DocumentEvent.objects.create(event_key=f'delete-core:{version.pk}:{expected_revision}',
            event_type='document.version.delete_core', version=version, payload=payload)
        return operation


def _remaining_assets(version):
    from .models import StandardGovernanceRevision
    from ingestion.deletion import external_assets_pending
    from reviews.deletion import version_assets_pending as review_pending
    from conversation.deletion import library_assets_pending as memory_pending
    from agents.deletion import library_assets_pending as agent_pending
    return [name for name, pending in (
        ('external_processing', external_assets_pending(version.pk)),
        # Every revision retains sensitive payload. Protected parent links
        # also cover its adoption records and projections, in every state.
        ('standard_proofs', StandardGovernanceRevision.objects.filter(version_id=version.pk).exists()),
        ('knowledge_graph', _graph_pending(version.pk)), ('reviews_training', review_pending(version.pk)),
        ('conversation', memory_pending(version.document.knowledge_base_id)),
        ('agents', agent_pending(version.document.knowledge_base_id))) if pending]


DELETION_SCOPE = 'documents.delete_core'


def _deletion_machine():
    from identity.services import ServiceAccountDenied, authorize_service_account
    if settings.MCP_RAG_DELETION_SERVICE_ACCOUNT_ID is None:
        raise DeletionBlocked('deletion_worker_unconfigured')
    try:
        return authorize_service_account(settings.MCP_RAG_DELETION_SERVICE_ACCOUNT_ID,
            credential_revision=settings.MCP_RAG_DELETION_SERVICE_CREDENTIAL_REVISION, scope=DELETION_SCOPE)
    except ServiceAccountDenied:
        raise DeletionBlocked('deletion_worker_unauthorized') from None


def _source_receipted(deletion, key, digest, size):
    """This deletion already removed exactly these bytes (a durable receipt)."""
    return DocumentDeletionObjectReceipt.objects.filter(
        intent__deletion=deletion, object_key=key, sha256=digest, size=size).exists()


def _object_state(key):
    if not object_path(key).exists():
        return None
    return object_size(key), object_sha256(key)


def _prepare_intent(event, worker_id, record, approval, version, account):
    """Inventory every object to remove; objects already receipted are done."""
    from retrieval.deletion import milvus_version_purge_plan

    inventory = []
    source = _object_state(record.source_key)
    if source is None:
        if not _source_receipted(record, record.source_key, record.source_sha256, record.source_size):
            raise DeletionBlocked('source_integrity_changed')
    elif source != (record.source_size, record.source_sha256):
        raise DeletionBlocked('source_integrity_changed')
    else:
        inventory.append({'key': record.source_key, 'sha256': record.source_sha256, 'size': record.source_size})
    for upload in version.completed_uploads.all().order_by('pk'):
        staged = _object_state(upload.staging_key) if upload.staging_key else None
        if staged is not None and staged[0] > 0 and upload.staging_key != record.source_key:
            inventory.append({'key': upload.staging_key, 'sha256': staged[1], 'size': staged[0]})
    snapshot = {'deletion_id': record.pk, 'approval_id': approval.pk, 'version_id': version.pk,
                'request_revision': record.requested_revision, 'inventory': inventory,
                'milvus_generations': milvus_version_purge_plan(version)}
    # Earlier unfinished passes for this deletion are superseded by this one.
    DocumentDeletionWorkerTask.objects.filter(deletion=record).exclude(
        status__in=['completed', 'stale_completed']).update(status='blocked')
    task = DocumentDeletionWorkerTask.objects.create(
        deletion=record, approval=approval, version=version, event=event, service_account=account,
        worker_id=str(worker_id)[:128], claim_token=event.claim_token, request_revision=record.requested_revision,
        machine_revision=account.revision, credential_revision=account.credential_revision,
        deployment_id=settings.MCP_RAG_DEPLOYMENT_ID or 'local', scope=DELETION_SCOPE, snapshot=snapshot,
        snapshot_sha256=hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest(),
        expires_at=timezone.now() + timedelta(hours=1), status='prepared')
    return DocumentDeletionObjectIntent.objects.create(task=task, deletion=record, approval=approval,
                                                       version=version, inventory=inventory)


def _apply_milvus_intent(intent):
    from retrieval.deletion import purge_milvus_version
    from retrieval.milvus_backend import MilvusIndexError

    task = intent.task
    snapshot = task.snapshot
    if (not isinstance(snapshot, dict)
            or hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest() != task.snapshot_sha256
            or snapshot.get('deletion_id') != intent.deletion_id
            or snapshot.get('approval_id') != intent.approval_id
            or snapshot.get('version_id') != intent.version_id):
        raise DeletionBlocked('index_cleanup_intent_invalid', ['retrieval_index'])
    plan = snapshot.get('milvus_generations', [])
    if plan == []:
        return

    def recheck():
        now = timezone.now()
        if (settings.MCP_RAG_RECOVERY_LOCK or task.expires_at <= now
                or task.deployment_id != (settings.MCP_RAG_DEPLOYMENT_ID or 'local')
                or not DocumentDeletionWorkerTask.objects.filter(pk=task.pk, status='prepared',
                    event__status='processing', event__claim_token=task.claim_token,
                    event__worker_id=task.worker_id, event__locked_until__gt=now).exists()):
            raise DeletionBlocked('index_cleanup_worker_changed', ['retrieval_index'])
        account = _deletion_machine()
        if (account.pk, account.revision, account.credential_revision) != (
                task.service_account_id, task.machine_revision, task.credential_revision):
            raise DeletionBlocked('index_cleanup_worker_changed', ['retrieval_index'])
        record = DocumentDeletion.objects.select_related(
            'requested_by', 'version__document__knowledge_base').get(pk=intent.deletion_id)
        version = record.version
        actor = record.requested_by
        library = version.document.knowledge_base
        if (record.status != 'pending' or record.requested_revision != task.request_revision
                or current_deletion_approval(record).pk != intent.approval_id
                or record.version_id != intent.version_id or version.status != 'withdrawn'
                or (version.object_key, version.sha256, version.size) != (
                    record.source_key, record.source_sha256, record.source_size)
                or record.policy_version != library.policy_version or not actor.is_active
                or not IdentityState.objects.filter(user=actor, revision=record.identity_revision).exists()
                or not ManagedLocalIdentity.objects.filter(user=actor, revision=record.mfa_revision).exists()):
            raise DeletionBlocked('index_cleanup_approval_changed', ['retrieval_index'])
        actor._mfa_revision = record.mfa_revision
        _ensure_deletion_permissions(actor, library, _proof_projects(version) | {library.project_id})
        ensure_version_deletable(version.pk)
        current_standard_proof_retention(version.pk)

    try:
        purge_milvus_version(intent.version, plan, recheck=recheck)
        recheck()
    except (MilvusIndexError, TimeoutError):
        raise DeletionBlocked('index_cleanup_unavailable', ['retrieval_index']) from None
    except PermissionDenied:
        raise DeletionBlocked('index_cleanup_approval_changed', ['retrieval_index']) from None


def _apply_intent(intent):
    _apply_milvus_intent(intent)
    for item in intent.inventory:
        if intent.receipts.filter(object_key=item['key']).exists():
            continue
        state = _object_state(item['key'])
        if state is not None:
            if state != (item['size'], item['sha256']):
                raise DeletionBlocked('source_integrity_changed')
            delete(item['key'])
        # Missing now means removed after this committed intent (crash/retry).
        DocumentDeletionObjectReceipt.objects.create(
            intent=intent, receipt_key=f"{intent.pk}:{item['key']}"[:128],
            object_key=item['key'], sha256=item['sha256'], size=item['size'])
    DocumentDeletionObjectIntent.objects.filter(pk=intent.pk).update(state='storage_complete')


def _finish_intent(intent, approved_revision):
    from ingestion.deletion import purge_version_evidence
    from retrieval.deletion import purge_version_projection
    record = DocumentDeletion.objects.select_for_update().get(pk=intent.deletion_id)
    version = DocumentVersion.objects.select_for_update(of=('self',)).get(pk=intent.version_id)
    intent = DocumentDeletionObjectIntent.objects.select_for_update().get(pk=intent.pk)
    if record.requested_revision != approved_revision or record.status == 'core_purged':
        return
    if (intent.state != 'storage_complete' or {item['key'] for item in intent.inventory}
            - set(intent.receipts.values_list('object_key', flat=True))):
        raise DeletionBlocked('storage_receipt_missing')
    for upload in version.completed_uploads.all():
        upload.staging_cleanup_pending = False
        upload.cleanup_error = ''
        upload.save(update_fields=['staging_cleanup_pending', 'cleanup_error'])
    purge_version_projection(version.pk)
    purge_version_evidence(version.pk)
    version.metadata = {}
    version.save(update_fields=['metadata'])
    record.status = 'core_purged'
    record.core_purged_at = timezone.now()
    record.blocked_reason = ''
    record.remaining_asset_groups = []
    record.save(update_fields=['status', 'core_purged_at', 'blocked_reason', 'remaining_asset_groups'])
    DocumentDeletionWorkerTask.objects.filter(pk=intent.task_id).update(
        status='completed', completed_at=timezone.now())


class DeletionBlocked(Exception):
    def __init__(self, reason, groups=None):
        self.reason = reason
        self.groups = groups or []
        super().__init__(reason)


def execute_core_deletion(event, worker_id):
    approved_revision = None
    try:
        with transaction.atomic():
            if settings.MCP_RAG_RECOVERY_LOCK:
                raise DeletionBlocked('recovery_locked')
            # This legacy worker has no authenticated fixed scope for filtered rows.
            if connection.vendor == 'postgresql':
                with connection.cursor() as cursor:
                    cursor.execute('SELECT bool_or(pg_catalog.row_security_active(name::regclass)) '
                        'FROM pg_catalog.unnest(%s::text[]) AS names(name)', [[
                            'documents_standardgovernancerevision', 'documents_projectstandardadoption',
                            'documents_standardproofretention', 'documents_standardproofretentionevent',
                            'documents_documentdeletionapproval', 'documents_standardproofretirement']])
                    if cursor.fetchone()[0]:
                        raise DeletionBlocked('approval_scope_unavailable')
            # Read the claim and deletion identity before locking.  The worker
            # must share the request/reapproval prefix (user -> identity/MFA ->
            # projects -> library -> document -> version -> deletion -> event)
            # so it cannot hold a child row while waiting for the actor.
            owned = DocumentEvent.objects.filter(pk=event.pk).first()
            if (owned is None or owned.status != 'processing' or owned.worker_id != worker_id
                    or owned.claim_token != event.claim_token):
                raise ValueError('Deletion event is not owned by worker')
            record = DocumentDeletion.objects.select_related('version__document').filter(
                version_id=owned.version_id).first()
            if record is None:
                raise DeletionBlocked('deletion_record_unavailable')
            responsible_id = ManagedLocalIdentity.objects.filter(user_id=record.requested_by_id).values_list(
                'responsible_id', flat=True).first()
            users = {user.pk: user for user in get_user_model().objects.select_for_update(no_key=True).filter(
                pk__in={record.requested_by_id, responsible_id} - {None}).order_by('pk')}
            actor = users.get(record.requested_by_id)
            identity = IdentityState.objects.select_for_update().filter(user_id=record.requested_by_id).first()
            factor = ManagedLocalIdentity.objects.select_for_update().filter(user_id=record.requested_by_id).first()
            if (actor is None or identity is None or factor is None or not actor.is_active
                    or identity.revision != record.identity_revision
                    or factor.revision != record.mfa_revision
                    or factor.responsible_id != responsible_id
                    or not managed_session_allowed(actor.pk, record.mfa_revision)):
                raise DeletionBlocked('approval_identity_or_scope_changed')
            source_version = record.version
            source_project_id = source_version.document.knowledge_base.project_id
            project_ids = _proof_projects(source_version) | {source_project_id}
            projects = list(Project.objects.select_for_update().filter(
                pk__in=project_ids).order_by('pk'))
            if len(projects) != len(project_ids):
                raise DeletionBlocked('approval_scope_changed')
            library = KnowledgeBase.objects.select_for_update().get(
                pk=source_version.document.knowledge_base_id)
            document = Document.objects.select_for_update().get(pk=source_version.document_id)
            version = DocumentVersion.objects.select_for_update(of=('self',)).select_related(
                'document').get(pk=source_version.pk)
            fresh_project_ids = _proof_projects(version) | {library.project_id}
            if (fresh_project_ids != project_ids or document.knowledge_base_id != library.pk
                    or version.document_id != document.pk):
                raise DeletionBlocked('approval_scope_changed')
            record = DocumentDeletion.objects.select_for_update().get(pk=record.pk)
            owned = DocumentEvent.objects.select_for_update().get(pk=owned.pk)
            if (owned.status != 'processing' or owned.worker_id != worker_id
                    or owned.claim_token != event.claim_token or owned.version_id != version.pk):
                raise ValueError('Deletion event is not owned by worker')
            notified_revision = owned.payload.get('request_revision') if isinstance(owned.payload, dict) else None
            if type(notified_revision) is not int or not 0 < notified_revision < 2**63:
                raise DeletionBlocked('invalid_deletion_notification')
            history = DocumentDeletionApproval.objects.filter(deletion_id=record.pk,
                requested_revision=notified_revision).only('continue_retirement_id').first()
            if (history is not None and history.continue_retirement_id is None
                    and 'reason' not in owned.payload):
                # This legacy entry cannot prove the original retired manifest.
                raise DeletionBlocked('retired_notification_requires_authenticated_worker')
            receipt = (StandardProofRetirement.objects.filter(pk=history.continue_retirement_id,
                deletion_id=record.pk, version_id=record.version_id).first()
                if history is not None and history.continue_retirement_id is not None else None)
            try:
                notified = deletion_notification_approval(owned, record, retirement=receipt)
            except (GovernanceConflict, PermissionDenied, ValueError):
                raise DeletionBlocked('invalid_deletion_notification') from None
            if notified.origin != 'authenticated' or notified.mfa_revision is None:
                raise DeletionBlocked('approval_requires_reapproval')
            if notified_revision < record.requested_revision:
                return # A newer explicitly approved retry supersedes this notification.
            approved_revision = record.requested_revision
            try:
                approved = current_deletion_approval(record)
            except (PermissionDenied, ValueError):
                raise DeletionBlocked('approval_requires_reapproval') from None
            if approved.pk != notified.pk:
                raise DeletionBlocked('invalid_deletion_notification')
            if record.status == 'core_purged':
                return
            if (record.requested_by_id != actor.pk or record.version_id != version.pk
                    or identity.revision != record.identity_revision or factor.revision != record.mfa_revision
                    or not managed_session_allowed(actor.pk, record.mfa_revision)
                    or library.policy_version != record.policy_version
                    or not visible_to(actor, 'manage').filter(pk=library.pk).exists()
                    or set(visible_projects(actor, 'manage').filter(pk__in=project_ids - {library.project_id})
                           .values_list('pk', flat=True)) != project_ids - {library.project_id}):
                raise DeletionBlocked('approval_identity_or_scope_changed')
            ensure_version_deletable(version.pk)
            current_standard_proof_retention(version.pk)
            if (version.status != 'withdrawn' or version.object_key != record.source_key
                    or version.sha256 != record.source_sha256 or version.size != record.source_size):
                raise DeletionBlocked('source_identity_changed')
            # An outbox claim is not a machine credential: the deletion machine
            # authenticates here, after the human approval has been re-proven.
            account = _deletion_machine()
            from ingestion.deletion import parser_still_running
            from conversation.deletion import retire_version_memory
            from agents.deletion import retire_version_results
            from reviews.deletion import retire_version_reviews
            from reviews.training_deletion import retire_version_training
            retire_version_memory(version.pk)
            retire_version_results(version.pk)
            _retire_graph(version.pk, actor)
            retire_version_reviews(version.pk, actor)
            retire_version_training(version.pk, actor)
            groups = _remaining_assets(version)
            if groups:
                raise DeletionBlocked('derived_assets_pending', groups)
            if parser_still_running(version.pk):
                raise DeletionBlocked('parser_still_running')
            if DocumentVersion.objects.filter(object_key=record.source_key).exclude(pk=version.pk).exists():
                raise DeletionBlocked('shared_source_reference')
            intent = _prepare_intent(owned, worker_id, record, approved, version, account)
        # The intent is committed before any storage I/O, so a crash or a later
        # database failure leaves durable proof of what this deletion removed.
        _apply_intent(intent)
        with transaction.atomic():
            _finish_intent(intent, approved_revision)
    except Exception as error:
        reason = error.reason if isinstance(error, DeletionBlocked) else str(error) if isinstance(error, RetentionBlocked) else 'core_purge_failed'
        groups = error.groups if isinstance(error, DeletionBlocked) else []
        # Record a safe diagnostic after rolling back DB evidence changes.
        # No exception/filename/raw text is reflected to the caller.
        if approved_revision is not None:
            DocumentDeletion.objects.filter(version_id=event.version_id, requested_revision=approved_revision).exclude(
                status='core_purged').update(status='blocked', blocked_reason=reason, remaining_asset_groups=groups)
        raise DeletionBlocked(reason, groups) from None
