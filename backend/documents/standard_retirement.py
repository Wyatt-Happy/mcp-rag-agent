"""Deletion-bound reconstruction inputs; never approvals or erasure receipts."""
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from identity.mfa import managed_session_allowed
from identity.models import IdentityState, ManagedLocalIdentity
from knowledge_bases.models import KnowledgeBase, Project
from knowledge_bases.services import visible_projects, visible_to
from .governance import GovernanceConflict, ensure_version_deletable
from .models import (
    Document, DocumentDeletion, DocumentVersion, ProjectStandardAdoption,
    StandardGovernanceRevision, StandardProofProjection,
)
from .standard_governance import _adoption_scope, _code, _digest, _row_metadata, _standard
from .standard_projection import STANDARD_SNAPSHOT_FIELDS, _snapshot_schema
from .standard_proof import STANDARD_PROOF_ENCODING, standard_proof_text, verify_standard_proof_text
from .standard_cleanup_approval import lock_cleanup_scope, verify_cleanup_approval
from .standard_retention import _proof_projects, current_standard_proof_retention
from .verification import ObjectVerificationError, verify_private_object


STANDARD_RETIREMENT_ORIGIN = 'retirement_reconstructed'
STANDARD_RETIREMENT_KINDS = frozenset({
    'cleanup_source_snapshot', 'cleanup_proposed_standard',
    'cleanup_approved_snapshot', 'cleanup_adoption_scope',
})


def _lock_retirement_scope(actor, deletion_id, expected_revision, *, verify_bytes=True, schema='public'):
    if (not isinstance(actor, get_user_model()) or settings.MCP_RAG_RECOVERY_LOCK
            or any(type(value) is not int or not 0 < value < 2**63 for value in (
                actor.pk, getattr(actor, '_identity_revision', None), getattr(actor, '_mfa_revision', None)))):
        raise PermissionDenied('Standard cleanup input is not permitted')
    candidate = DocumentDeletion.objects.select_related(
        'version__document__knowledge_base__project').filter(pk=deletion_id).first()
    if candidate is None or candidate.requested_by_id != actor.pk:
        raise PermissionDenied('Standard cleanup input is not permitted')
    fixed_deadline = lock_cleanup_scope(actor, candidate, expected_revision, schema=schema)
    responsible_id = ManagedLocalIdentity.objects.filter(user_id=actor.pk).values_list('responsible_id', flat=True).first()
    user_query = get_user_model().objects.filter(pk__in={actor.pk, responsible_id} - {None}).order_by('pk')
    identity_query = IdentityState.objects.filter(user_id=actor.pk)
    factor_query = ManagedLocalIdentity.objects.filter(user_id=actor.pk)
    if fixed_deadline is None:
        user_query = user_query.select_for_update(no_key=True)
        identity_query = identity_query.select_for_update()
        factor_query = factor_query.select_for_update()
    users = {row.pk: row for row in user_query}
    identity = identity_query.first()
    factor = factor_query.first()
    if (actor.pk not in users or not users[actor.pk].is_active or identity is None or factor is None
            or identity.revision != candidate.identity_revision or identity.revision != actor._identity_revision
            or factor.revision != candidate.mfa_revision or factor.revision != actor._mfa_revision
            or factor.responsible_id != responsible_id
            or not managed_session_allowed(actor.pk, actor._mfa_revision)):
        raise PermissionDenied('Standard cleanup approval identity changed')
    source_project_id = candidate.version.document.knowledge_base.project_id
    project_ids = _proof_projects(candidate.version) | {source_project_id}
    project_query = Project.objects.filter(pk__in=project_ids).order_by('pk')
    if fixed_deadline is None:
        project_query = project_query.select_for_update()
    projects = list(project_query)
    if len(projects) != len(project_ids):
        raise GovernanceConflict('Standard cleanup project scope changed')
    library_query = KnowledgeBase.objects.filter(pk=candidate.version.document.knowledge_base_id)
    document_query = Document.objects.filter(pk=candidate.version.document_id)
    version_query = DocumentVersion.objects.select_related(
        'document__knowledge_base__project').filter(pk=candidate.version_id)
    operation_query = DocumentDeletion.objects.filter(pk=deletion_id)
    if fixed_deadline is None:
        library_query = library_query.select_for_update()
        document_query = document_query.select_for_update()
        version_query = version_query.select_for_update(of=('self',))
        operation_query = operation_query.select_for_update()
    library = library_query.get()
    document = document_query.get()
    version = version_query.get()
    operation = operation_query.get()
    if (operation.version_id != version.pk or version.document_id != document.pk
            or document.knowledge_base_id != library.pk or library.project_id != source_project_id
            or _proof_projects(version) | {source_project_id} != project_ids):
        raise GovernanceConflict('Standard cleanup source scope changed')
    if operation.requested_by_id != actor.pk or operation.identity_revision != identity.revision:
        raise PermissionDenied('Standard cleanup approval identity changed')
    approval = verify_cleanup_approval(operation, actor)
    if verify_bytes and approval.continue_retirement_id is not None:
        raise GovernanceConflict('Retired standard proof inputs cannot be reconstructed')
    if operation.requested_revision != expected_revision:
        raise GovernanceConflict('Standard cleanup deletion revision changed')
    if (operation.status not in {'pending', 'blocked'} or version.status != 'withdrawn'
            or operation.policy_version != library.policy_version
            or operation.source_key != version.object_key or operation.source_sha256 != version.sha256
            or operation.source_size != version.size or not operation.reason.strip()):
        raise GovernanceConflict('Standard cleanup deletion approval changed')
    if (not visible_to(actor, 'manage').filter(pk=library.pk).exists()
            or set(visible_projects(actor, 'manage').filter(pk__in=project_ids - {source_project_id})
                   .values_list('pk', flat=True)) != project_ids - {source_project_id}):
        raise PermissionDenied('Standard cleanup input is not permitted')
    ensure_version_deletable(version.pk)
    if verify_bytes:
        _verify_retirement_source(version)
    retention = current_standard_proof_retention(version.pk)
    if set(retention['project_ids']) != _proof_projects(version):
        raise GovernanceConflict('Standard cleanup retention scope changed')
    if (not managed_session_allowed(actor.pk, actor._mfa_revision)
            or not visible_to(actor, 'manage').filter(pk=library.pk).exists()
            or set(visible_projects(actor, 'manage').filter(pk__in=project_ids - {source_project_id})
                .values_list('pk', flat=True)) != project_ids - {source_project_id}):
        raise PermissionDenied('Standard cleanup approval identity changed')
    if fixed_deadline is not None and fixed_deadline <= timezone.now():
        raise PermissionDenied('Standard cleanup scope context expired')
    return operation, version


def _verify_retirement_source(version):
    try:
        verify_private_object(version.object_key, version.sha256,
                              expected_size=version.size, max_bytes=settings.MCP_RAG_MAX_UPLOAD_BYTES)
    except ObjectVerificationError:
        raise GovernanceConflict('Standard cleanup source integrity changed') from None


def _historical_snapshot(snapshot, digest, version):
    _snapshot_schema(snapshot)
    standard_proof_text(snapshot, digest)
    library = version.document.knowledge_base
    # Historical policy/lifecycle metadata can change. Immutable source and
    # ownership bindings must still identify this exact version and parent chain.
    bindings = {
        'version': {name: _row_metadata(version)[name] for name in (
            'id', 'document_id', 'version', 'sha256', 'size', 'object_key', 'created_at')},
        'document': {name: _row_metadata(version.document)[name] for name in (
            'id', 'knowledge_base_id', 'created_by_id', 'created_at')},
        'library': {'id': library.pk, 'project_id': library.project_id},
        'project': {'id': library.project_id, 'organization_id': library.project.organization_id},
    }
    for name, fields in bindings.items():
        if _digest({field: snapshot[name][field] for field in fields}) != _digest(fields):
            raise GovernanceConflict('Historical standard source ownership changed')
    if (not isinstance(snapshot['version']['metadata'], dict)
            or type(snapshot['version']['legal_hold']) is not bool
            or type(snapshot['version']['governance_revision']) is not int
            or snapshot['version']['governance_revision'] < 1
            or not isinstance(snapshot['source_uploaders'], list)
            or any(type(value) is not int or value < 1 for value in snapshot['source_uploaders'])
            or snapshot['source_uploaders'] != sorted(set(snapshot['source_uploaders']))
            or not isinstance(snapshot['effective_standard_number'], str)):
        raise GovernanceConflict('Historical standard snapshot schema changed')


def _revision_inputs(record, version):
    if (record.retired_at is not None or record.version_id != version.pk or record.source_sha256 != version.sha256
            or record.status not in {'pending', 'approved', 'rejected', 'revoked'}
            or record.record_revision < 1):
        raise GovernanceConflict('Historical standard source changed')
    _historical_snapshot(record.source_snapshot, record.source_metadata_sha256, version)
    try:
        if _digest(_standard(record.proposed_standard)) != _digest(record.proposed_standard):
            raise ValueError('Noncanonical standard proposal')
    except ValueError:
        raise GovernanceConflict('Historical standard proposal schema changed') from None
    standard_proof_text(record.proposed_standard, record.proposed_standard_sha256)
    payloads = [
        ('cleanup_source_snapshot', record.source_snapshot, record.source_metadata_sha256),
        ('cleanup_proposed_standard', record.proposed_standard, record.proposed_standard_sha256),
    ]
    if record.approved_snapshot is None:
        if record.approved_metadata_sha256 or record.applied_revision is not None or record.status in {'approved', 'revoked'}:
            raise GovernanceConflict('Historical standard approval proof is missing')
    else:
        if (record.status not in {'approved', 'revoked'}
                or record.decided_by_id is None or record.decided_at is None
                or record.decided_by_id == record.requested_by_id or record.applied_revision is None):
            raise GovernanceConflict('Historical standard approval identity changed')
        _historical_snapshot(record.approved_snapshot, record.approved_metadata_sha256, version)
        payloads.append(('cleanup_approved_snapshot', record.approved_snapshot, record.approved_metadata_sha256))
    return payloads


def _adoption_inputs(record, version):
    if (record.retired_at is not None or record.standard_revision.retired_at is not None
            or record.source_sha256 != version.sha256
            or record.standard_revision.version_id != version.pk
            or record.standard_metadata_sha256 != record.standard_revision.approved_metadata_sha256
            or record.status not in {'pending', 'approved', 'rejected', 'revoked'}
            or not isinstance(record.project_snapshot, dict)
            or set(record.project_snapshot) != STANDARD_SNAPSHOT_FIELDS['project']
            or type(record.project_snapshot['id']) is not int or record.project_snapshot['id'] != record.project_id
            or type(record.project_snapshot['organization_id']) is not int
            or record.project_snapshot['organization_id'] != record.project.organization_id):
        raise GovernanceConflict('Historical adoption source ownership changed')
    try:
        _code(record.purpose_code)
        _code(record.region_code)
    except ValueError:
        raise GovernanceConflict('Historical adoption schema changed') from None
    if record.valid_to <= record.valid_from:
        raise GovernanceConflict('Historical adoption scope changed')
    # This original scope digest includes the historical project snapshot;
    # computing a fresh project-only digest cannot authenticate that snapshot.
    payload = _adoption_scope(record)
    standard_proof_text(payload, record.scope_sha256)
    return [('cleanup_adoption_scope', payload, record.scope_sha256)]


def _persist_retirement_input(actor, operation, record, kind, payload, digest):
    if kind not in STANDARD_RETIREMENT_KINDS:
        raise GovernanceConflict('Unknown standard cleanup input kind')
    canonical = standard_proof_text(payload, digest)
    target = ({'adoption_id': record.pk, 'standard_revision_id': None}
              if isinstance(record, ProjectStandardAdoption) else
              {'standard_revision_id': record.pk, 'adoption_id': None})
    binding = {**target, 'record_revision': record.record_revision, 'kind': kind,
               'deletion_id': operation.pk, 'deletion_revision': operation.requested_revision}
    # The version/deletion locks serialize reconstruction; immutable inputs
    # must remain readable with SELECT/INSERT privileges only.
    row = StandardProofProjection.objects.filter(**binding).first()
    if row is None:
        row = StandardProofProjection.objects.create(
            **binding, origin=STANDARD_RETIREMENT_ORIGIN, encoding=STANDARD_PROOF_ENCODING,
            schema_version=1, canonical_text=canonical, sha256=digest, generated_by=actor)
    else:
        if (row.origin != STANDARD_RETIREMENT_ORIGIN or row.retired_at is not None
                or row.schema_version != 1 or row.sha256 != digest or row.generated_by_id != actor.pk):
            raise GovernanceConflict('Standard cleanup input changed')
        verify_standard_proof_text(row.canonical_text, payload, digest, encoding=row.encoding)
    return row.pk


def reconstruct_standard_retirement_inputs(actor, deletion_id, expected_revision):
    """Stage verified history inside the caller's eventual cleanup transaction.

    This has no HTTP/worker entry point and does not delete or retire payloads.
    The enclosing cleanup must erase these extra copies before it commits.
    """
    if any(type(value) is not int or not 0 < value < 2**63 for value in (deletion_id, expected_revision)):
        raise ValueError('Invalid standard cleanup operation')
    if not transaction.get_connection().in_atomic_block:
        raise GovernanceConflict('Standard cleanup inputs require an enclosing transaction')
    with transaction.atomic():
        operation, version = _lock_retirement_scope(actor, deletion_id, expected_revision)
        revisions = list(StandardGovernanceRevision.objects.select_for_update().filter(version=version).order_by('pk'))
        adoptions = list(ProjectStandardAdoption.objects.select_for_update(of=('self',)).select_related(
            'standard_revision', 'project').filter(standard_revision__version=version).order_by('pk'))
        inputs = [(record, kind, payload, digest) for record in revisions
                  for kind, payload, digest in _revision_inputs(record, version)]
        inputs.extend((record, kind, payload, digest) for record in adoptions
                      for kind, payload, digest in _adoption_inputs(record, version))
        return [_persist_retirement_input(actor, operation, record, kind, payload, digest)
                for record, kind, payload, digest in inputs]
