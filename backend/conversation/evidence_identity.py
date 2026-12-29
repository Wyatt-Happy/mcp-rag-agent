"""Comparable evidence identity. A match never grants access or replaces run guards."""
from datetime import datetime, timezone
from types import SimpleNamespace

from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError, transaction
from django.db.models import Exists, OuterRef
from django.db.models.functions import Now

from documents.models import (FileAssignment, GroupDocumentControl, GroupFile,
                              GroupMembership, QuestionExclusion, StandardGovernanceRevision)
from documents.standard_governance import _query_moment, _standard_context
from documents.workspace import reuse_qa_query, visible_file_versions
from identity.models import AdministratorBinding, IdentityState, ManagedLocalIdentity
from ingestion.models import ContentChunk, ParseSecurityCheck
from ingestion.publication import artifact_execution_accepted
from knowledge_bases.authorization_query import _active_expiry
from knowledge_bases.models import AccessGrant, OrganizationMembership, ProjectMembership
from model_gateway.configuration import assert_configuration_current, configuration_snapshot
from retrieval.embedding_pipeline import validate_generation_configuration
from retrieval.models import IndexedChunk, IndexGeneration
from retrieval.services import (_applicable_project_ids, _effective_for_context,
                                _index_proof, _parent_chain, _source_fingerprint, _source_parent_rows)

from .automatic_scope import automatic_scope_available, run_library_ids, run_version_ids
from .models import ConversationRun
from .project_workspaces import definition_versions
from .replay import _digest, _source_record


def _require(condition):
    if not condition:
        raise PermissionError('Evidence identity unavailable')


def _scalar(value):
    return value.astimezone(timezone.utc).isoformat() if isinstance(value, datetime) else value


def _rows(query, *fields):
    # Canonical database order. Include missing rows as empty sets, so a new
    # control, assignment or exclusion also invalidates the previous proof.
    if 'expires_at' in fields:
        # Expiry of any grant matters even when a second path remains valid.
        query = query.annotate(live_at_read=_active_expiry())
        fields += ('live_at_read',)
    return [{key: _scalar(value) for key, value in row.items()}
            for row in query.order_by('pk').values('pk', *fields)]


def _scope(user, run):
    _require(isinstance(run, ConversationRun) and type(run.pk) is int and run.pk > 0)
    current = ConversationRun.objects.select_related('conversation').defer(
        'answer', 'citations', 'question', 'model_configuration', 'text_configuration_snapshot').get(
        pk=run.pk, conversation_id=run.conversation_id, conversation__owner=user,
        conversation__deleted_at=None, conversation__conversation_project=None,
        content_retired_at=None, scope_mode='auto', task_kind='qa',
        status__in=['running', 'completed'])
    for field in ('status', 'scope_mode', 'scope_snapshot', 'creation_binding', 'applicability_context',
                  'concurrency_generation', 'task_kind', 'temporal_mode'):
        _require(_digest(getattr(current, field)) == _digest(getattr(run, field)))
    _require(current.query_as_of == run.query_as_of and current.temporal_mode == 'current'
             and not current.applicability_context and automatic_scope_available(user, current))
    _query_moment(current.query_as_of)
    binding = current.creation_binding
    _require(binding['identity_revision'] == user._identity_revision
             and binding['mfa_revision'] == user._mfa_revision)
    selected = current.scope_snapshot.get('selection', {})
    _require(not selected.get('project_id'))
    definitions = [selected[k] for k in ('base_definition', 'request_definition') if k in selected]
    groups = {d['group_id'] for d in definitions if d['mode'] == 'group'}
    _require(len(groups) <= 1)
    conversation = current.conversation
    _require(conversation.revision == selected.get('conversation_revision', conversation.revision))
    # First group selection may be all ∩ group. Later turns use group ∩ all.
    scopes = sorted({_digest(d) for d in definitions if d['mode'] != 'all'})
    _require(conversation.scope_definition['mode'] == 'all'
             or _digest(conversation.scope_definition) in scopes)
    libraries = run_library_ids(current, require_selected=True)
    frozen = run_version_ids(current)
    visible = visible_file_versions(user, purpose='qa').filter(
        document__knowledge_base_id__in=libraries)
    for definition in definitions:
        visible = definition_versions(user, definition, visible)
    if frozen is not None:
        visible = visible.filter(pk__in=frozen)
    identity = [user.pk, conversation.pk, conversation.revision, conversation.scope_definition,
                current.scope_snapshot['version'], current.scope_snapshot['candidates'], scopes,
                libraries, frozen, current.temporal_mode, _scalar(current.query_as_of),
                current.applicability_context]
    # As in standard_sources_current, ordinary files must have no current
    # standard number and no prior governance. All governed evidence stays
    # on full generation with the existing standard applicability checks.
    ordinary = visible.filter(standard_number='', document__standard_number='').filter(
        ~Exists(StandardGovernanceRevision.objects.filter(version_id=OuterRef('pk'))))
    return current, ordinary, groups, identity


def _grants(user, versions, groups):
    """Bind all relevant grant paths, even when a second path keeps QA visible."""
    documents = {v.document_id for v in versions}
    libraries = {v.document.knowledge_base_id for v in versions}
    projects = {v.document.knowledge_base.project_id for v in versions}
    organizations = {v.document.knowledge_base.project.organization_id for v in versions}
    ids = [v.pk for v in versions]
    state = IdentityState.objects.only('pk', 'revision').get(user=user, revision=user._identity_revision)
    managed = ManagedLocalIdentity.objects.only(
        'pk', 'revision', 'responsible_id', 'expires_at', 'review_due_at').get(
            user=user, active=True, revision=user._mfa_revision)
    admin = _rows(AdministratorBinding.objects.filter(user=user), 'revision', 'identity_revision', 'created_at')
    files = GroupFile.objects.filter(version_id__in=ids)
    if groups:
        files = files.filter(group_id__in=groups)
    elif not admin:
        files = files.filter(group_id__in=GroupMembership.objects.filter(user=user).values('group_id'))
    else:
        files = files.none()
    shares = _rows(files, 'revision', 'group_id', 'group__revision', 'group__active',
                   'group__sharing_clearance', 'version_id', 'origin', 'active', 'hidden',
                   'expires_at', 'added_by_id', 'created_at')
    group_ids = {item['group_id'] for item in shares}
    if groups:
        _require(group_ids == groups and {item['version_id'] for item in shares} == set(ids))
    members = _rows(GroupMembership.objects.filter(group_id__in=group_ids, user=user),
                    'revision', 'group_id', 'active', 'clearance', 'expires_at')
    _require(admin or group_ids == {item['group_id'] for item in members})
    controls = _rows(GroupDocumentControl.objects.filter(group_id__in=group_ids, document_id__in=documents),
                     'revision', 'group_id', 'document_id', 'admin_disabled')
    assignments = _rows(FileAssignment.objects.filter(user=user, version_id__in=ids),
                        'revision', 'version_id', 'active', 'clearance', 'expires_at', 'assigned_by_id')
    exclusions = _rows(QuestionExclusion.objects.filter(user=user, document_id__in=documents),
                       'revision', 'document_id', 'excluded', 'removed')
    restrictions = [_rows(model.objects.filter(user=user, **{field + '__in': keys}),
                          field, 'role', 'clearance', 'denied', 'expires_at')
                    for model, field, keys in ((AccessGrant, 'knowledge_base_id', libraries),
                                               (ProjectMembership, 'project_id', projects),
                                               (OrganizationMembership, 'organization_id', organizations))]
    security = _rows(ParseSecurityCheck.objects.filter(version_id__in=ids),
                     'version_id', 'status', 'source_sha256', 'checked_at')
    return [[state.pk, state.revision, managed.pk, managed.revision, managed.responsible_id,
             _scalar(managed.expires_at), _scalar(managed.review_due_at)],
            admin, shares, members, controls, assignments, exclusions, restrictions, security]


def _origin(version):
    document = version.document
    kb = document.knowledge_base
    project = kb.project
    upload = version.source_upload
    _require(upload is not None and upload.routing_revision > 0
             and project.pk in (_applicable_project_ids(version) or ()))
    return [version.pk, version.sha256, version.size, version.object_key, version.source_clearance,
            version.governance_revision, _scalar(version.retention_until),
            upload.pk, str(upload.upload_id), upload.routing_revision, upload.user_id,
            upload.security_status, document.pk, document.workspace_revision, document.sharing_allowed,
            kb.pk, kb.policy_version, project.pk, project.policy_version, project.organization_id,
            project.organization.policy_version]


def _parser(row):
    artifact = row.parse_artifact
    _require(artifact_execution_accepted(artifact))
    task = artifact.task
    _require(task.version_id == row.version_id and task.generation > 0 and task.config_revision > 0
             and artifact.source_sha256 == row.version.sha256 and row.parser_version
             and row.parser_version != 'unknown'
             and row.parser_version == artifact.parser_version)
    return [artifact.pk, artifact.source_sha256, artifact.parser_version, artifact.render_version,
            artifact.quality_status, artifact.reviewed_by_id, _scalar(artifact.reviewed_at),
            task.pk, task.version_id, task.generation, task.status, task.parser, task.config_version,
            task.config_revision, task.config_digest, _digest(task.config_snapshot)]


def _rerank():
    # Fusion stamps the actual global model name, not the build-time
    # IndexGeneration.reranker_version. No client or model call is needed.
    binding = configuration_snapshot('rerank')
    assert_configuration_current(binding, 'rerank')
    if binding.get('disabled'):
        return None, _digest(binding)
    _require(type(binding.get('profile_id')) is int and binding['profile_id'] > 0
             and type(binding.get('binding_revision')) is int and binding['binding_revision'] > 0
             and binding.get('purpose') == 'rerank'
             and isinstance(binding.get('model'), str) and binding['model'].strip()
             and binding['model'][:64] not in {'not-used', 'unregistered'})
    return SimpleNamespace(version=binding['model'][:64]), _digest(binding)


def _parents(original, row, parents):
    """A restored history row may have no UI window. Never trust supplied context."""
    chain = _parent_chain(row, parent_rows=parents)
    _require(not (chain[-1] if chain else row).parent_id)
    attached = getattr(original, 'parent_chunks', ())
    _require(len(attached) <= len(chain))
    parts = []
    for supplied, current in zip(attached, chain):
        _require(isinstance(supplied, ContentChunk) and supplied.is_current)
        fields = ('pk', 'chunk_id', 'version_id', 'parse_artifact_id', 'parser_version',
                  'parent_id', 'text', 'context_header', 'locator', 'source_spans', 'content_kind',
                  'section_path', 'table_data')
        _require(_digest([getattr(supplied, key) for key in fields]) ==
                 _digest([getattr(current, key) for key in fields]))
        if current.context_header.strip():
            parts.append(current.context_header.strip())
        parts.append(current.text)
    _require(getattr(original, 'parent_text', '') == '\n\n'.join(parts))


def _proofs(originals, fresh, as_of):
    parents = _source_parent_rows(fresh.values())
    proofs = {}
    for pk, row in fresh.items():
        original = originals[pk]
        _require(original.is_current and row.content_kind != 'parent' and row.text.strip()
                 and original.chunk_id == row.chunk_id
                 and row.standard_context['status'] == 'normal'
                 and _effective_for_context(row.version, as_of, row.standard_context)
                 and _digest(getattr(original, 'standard_context', row.standard_context))
                 == _digest(row.standard_context))
        _parents(original, row, parents)
        proof = getattr(original, 'replay_index', None)
        # Reconstruct and compare every proof field from its own DB row below.
        # No index lookup by chunk alone and no fallback to the current writer.
        _require(type(proof) is dict and type(proof.get('generation_id')) is int
                 and 0 < proof['generation_id'] < 2**63 and type(proof.get('generation')) is int
                 and 0 < proof['generation'] < 2**63)
        fingerprint = _source_fingerprint(row, parent_rows=parents)
        record = _source_record(row, source_fingerprint=fingerprint)
        original_hash = _source_fingerprint(original, parent_rows=parents)
        _require(_digest(_source_record(original, source_fingerprint=original_hash)) == _digest(record))
        proofs[pk] = (proof, fingerprint, record)
    return proofs


def _identity(user, run, chunks):
    run, visible, groups, scope = _scope(user, run)
    items = tuple(chunks)
    _require(items and all(isinstance(row, ContentChunk) and type(row.pk) is int and row.pk > 0
                           and row.parse_artifact_id for row in items))
    originals = {row.pk: row for row in items}
    _require(len(originals) == len(items))
    rows = ContentChunk.objects.filter(
        pk__in=originals, is_current=True, version_id__in=visible.values('pk'),
        parse_artifact__isnull=False, version__deletion_request__isnull=True,
        version__status='searchable').exclude(version__retention_until__lte=Now()).select_related(
            'version__document__knowledge_base__project__organization', 'version__source_upload',
            'parse_artifact__task').defer(
                'version__source_upload__process_overrides', 'version__source_upload__model_dependencies',
                'version__source_upload__security_findings', 'version__document__knowledge_base__processing_config',
                'parse_artifact__quality_flags', 'parse_artifact__processing_record', 'parse_artifact__review_notes',
                'parse_artifact__task__requested_overrides', 'parse_artifact__task__resource_limits',
                'parse_artifact__task__sandbox_record').order_by('pk')
    fresh = {row.pk: row for row in rows}
    _require(fresh.keys() == originals.keys())
    for row in fresh.values():
        row.standard_context = _standard_context('normal')
        _require(str(row.version_id) not in run.standard_source_contexts)
    versions = {row.version_id: row.version for row in fresh.values()}
    grants = _grants(user, list(versions.values()), groups)
    proofs = _proofs(originals, fresh, run.query_as_of)
    ids = {proof['generation_id'] for proof, _, _ in proofs.values()}
    entries = {(entry.generation_id, entry.chunk_id): entry for entry in
               IndexedChunk.objects.filter(chunk_id__in=fresh, generation_id__in=ids,
                   generation__status=IndexGeneration.Status.ACTIVE).select_related(
                       'generation').defer('embedding', 'metadata', 'context_text', 'context_source_ids')}
    reranker, rerank_digest = _rerank()
    generations, sources = {}, []
    for pk, row in fresh.items():
        proof, fingerprint, record = proofs[pk]
        entry = entries[proof['generation_id'], pk]
        generation = entry.generation
        _require(generation.knowledge_base_id == row.version.document.knowledge_base_id)
        if generation.pk not in generations:
            validate_generation_configuration(generation)
            _require(not generation.embedding_configuration or generation.embedding_dimension > 0)
            generations[generation.pk] = [generation.index_backend, generation.embedding_version,
                generation.embedding_dimension, generation.context_template_version, generation.reranker_version]
        _require(entry.context_metadata.get('source_fingerprint') == fingerprint
                 and proof == _index_proof(entry, hybrid=True, reranker=reranker))
        sources.append([record, row.chunk_id, row.standard_context,
                        _parser(row), entry.pk, proof, generations[generation.pk]])
    return _digest(['workspace-evidence/v1', scope, grants, [_origin(v) for v in versions.values()],
                    rerank_digest, sources])


def evidence_identity(user, run, chunks) -> str:
    """Re-read one trusted, selected document set; never recover a missing proof.

    The caller binds this digest to the first run's seal and compares the same
    set at subsequent dispatch/delivery gates inside its authorization transaction.
    """
    try:
        with transaction.atomic(), reuse_qa_query(user):
            return _identity(user, run, chunks)
    except (ObjectDoesNotExist, DatabaseError, LookupError, ValueError, TypeError,
            AttributeError, OverflowError, RuntimeError) as error:
        raise PermissionError('Evidence identity unavailable') from error
