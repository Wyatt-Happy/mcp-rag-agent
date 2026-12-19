"""Offline inspection of restored database projections; never releases traffic."""
import hashlib
import json
import math
from collections import Counter, defaultdict
from time import monotonic

from django.db import connection, transaction

from documents.models import Document, DocumentDeletion, DocumentVersion
from ingestion.models import ContentChunk, ParseArtifact, ParseTask
from ingestion.publication import artifact_execution_accepted
from knowledge_bases.models import KnowledgeBase, Organization, Project
from knowledge_bases.recovery import recovery_operator
from knowledge_bases.services import Conflict
from retrieval.embedding_pipeline import checked_vector, validate_generation_configuration
from retrieval.models import IndexGeneration, IndexedChunk
from retrieval.services import _context_projection, _deterministic_context, _metadata, _source_fingerprint
from .recovery_execution import _offline, execution_observation, locked_execution
from .recovery_replay import _source


class _Incomplete(Exception):
    """A bounded inspection cannot claim an exhausted inventory."""


def _budget(deadline):
    if monotonic() >= deadline:
        raise _Incomplete('time_budget')


def _inventory_visibility(deadline, *, models, unavailable_reason='inventory_visibility_unverified'):
    """Filtered sources or joins cannot establish a complete local inventory."""
    _budget(deadline)
    if connection.vendor != 'postgresql':
        raise _Incomplete('postgresql_visibility_required')
    names = [model._meta.db_table for model in models]
    with connection.cursor() as cursor:
        cursor.execute("""SELECT c.relname::text, c.oid::text, c.relkind,
            c.relrowsecurity, c.relforcerowsecurity, c.relhassubclass, c.relispartition,
            EXISTS(SELECT 1 FROM pg_catalog.pg_inherits i WHERE i.inhrelid=c.oid OR i.inhparent=c.oid),
            pg_catalog.has_table_privilege(c.oid, 'SELECT'),
            pg_catalog.to_regclass(c.relname::text)::oid = c.oid,
            CURRENT_USER, SESSION_USER, pg_catalog.current_database()
            FROM pg_catalog.pg_class c
            JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname=%s AND c.relname::text=ANY(%s)
            ORDER BY c.relname""", ['public', names])
        rows = cursor.fetchall()
    _budget(deadline)
    if (len(rows) != len(names) or {row[0] for row in rows} != set(names)
            or any(row[2] != 'r' or any(row[index] is not False for index in (3, 4, 5, 6, 7))
                or row[8] is not True or row[9] is not True for row in rows)):
        raise _Incomplete(unavailable_reason)
    return rows


def _invalid_lineage(chunks, deadline):
    """Walk the bounded same-artifact forest once; cycles poison descendants."""
    parents = {}
    for chunk in chunks:
        key = (chunk.version_id, chunk.chunk_id, chunk.parse_artifact_id, chunk.parser_version)
        parents[key] = ((chunk.version_id, chunk.parent_id, chunk.parse_artifact_id, chunk.parser_version)
                        if chunk.parent_id else None)
    valid = {}
    for key in parents:
        path = set()
        current = key
        while current is not None and current in parents and current not in valid and current not in path:
            _budget(deadline)
            path.add(current)
            current = parents[current]
        healthy = current is None or valid.get(current, False)
        for current in path:
            valid[current] = healthy
    return {key for key, healthy in valid.items() if not healthy}


def _source_record(chunk):
    artifact = chunk.parse_artifact
    return {
        'id': chunk.pk, 'current': chunk.is_current,
        'lineage': [chunk.version_id, chunk.chunk_id, chunk.parse_artifact_id, chunk.parser_version, chunk.parent_id],
        'source_fingerprint': _source_fingerprint(chunk),
        'version_identity': _source(chunk.version),
        'governance_revision': chunk.version.governance_revision,
        'artifact': None if artifact is None else {
            'id': artifact.pk, 'source_sha256': artifact.source_sha256,
            'parser_version': artifact.parser_version, 'render_version': artifact.render_version,
            'quality_status': artifact.quality_status, 'reviewed_by': artifact.reviewed_by_id,
            'reviewed_at': artifact.reviewed_at, 'task_id': artifact.task_id,
            'task_version': artifact.task.version_id, 'task_status': artifact.task.status,
            'task_sandbox_status': artifact.task.sandbox_status, 'task_completed_at': artifact.task.completed_at,
            'task_generation': artifact.task.generation, 'config_digest': artifact.task.config_digest,
            'source_actor': artifact.task.source_actor_id,
            'source_identity_revision': artifact.task.source_identity_revision,
        },
    }


def _snapshot(library_id, max_rows, deadline):
    """Capture bounded DB source and projection values; never opens an embedder."""
    visibility = _inventory_visibility(deadline, models=(IndexGeneration, IndexedChunk,
        ContentChunk, ParseArtifact, ParseTask, DocumentVersion, Document, DocumentDeletion,
        KnowledgeBase, Project, Organization))
    _budget(deadline)
    generations = list(IndexGeneration.objects.filter(
        knowledge_base_id=library_id, status=IndexGeneration.Status.ACTIVE
    ).order_by('generation', 'pk')[:max_rows + 1])
    if len(generations) > max_rows:
        raise _Incomplete('row_limit')
    related = ('version__document__knowledge_base__project__organization', 'parse_artifact__task')
    chunks = list(ContentChunk.objects.filter(is_current=True,
        version__document__knowledge_base_id=library_id, version__status='searchable',
        version__deletion_request__isnull=True).select_related(*related).order_by('pk')[:max_rows + 1])
    entries = list(IndexedChunk.objects.filter(generation__in=generations).select_related(
        *('chunk__' + name for name in related)).order_by('pk')[:max_rows + 1])
    _budget(deadline)
    if len(chunks) > max_rows or len(entries) > max_rows:
        raise _Incomplete('row_limit')
    sources = {}
    for chunk in [*chunks, *(entry.chunk for entry in entries)]:
        _budget(deadline)
        if chunk.pk not in sources:
            sources[chunk.pk] = _source_record(chunk)
    payload = {
        'visibility': visibility,
        'generations': [{field: getattr(generation, field) for field in (
            'pk', 'knowledge_base_id', 'generation', 'status', 'write_active', 'index_backend', 'parser_version',
            'embedding_version', 'embedding_configuration', 'embedding_dimension', 'reranker_version',
            'context_version', 'context_template_version', 'document_count', 'chunk_count',
            'build_finished_at', 'published_at')} for generation in generations],
        'expected_ids': [chunk.pk for chunk in chunks], 'sources': sources,
        'entries': [{field: getattr(entry, field) for field in (
            'pk', 'generation_id', 'chunk_id', 'search_text', 'context_text',
            'context_source_ids', 'context_metadata', 'embedding', 'metadata')} for entry in entries],
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=True,
        separators=(',', ':'), default=str).encode()).hexdigest()
    _budget(deadline)
    return {'generations': generations, 'chunks': chunks, 'entries': entries,
            'sources': sources, 'sha256': digest}


@transaction.atomic
def recovery_index_inventory(actor, library_id, execution_id, *, max_rows=1000, budget_seconds=5):
    """Compare current readable DB projections without accessing the physical index."""
    _offline()
    if (type(library_id) is not int or library_id < 1 or type(max_rows) is not int or not 1 <= max_rows <= 1000
            or type(budget_seconds) not in (int, float) or not math.isfinite(budget_seconds)
            or not 0 < budget_seconds <= 30):
        raise ValueError('Invalid offline index inventory bounds')
    recovery_operator(actor)
    library = KnowledgeBase.objects.select_for_update().get(pk=library_id)
    execution = locked_execution(library, execution_id)
    observation = execution_observation(execution)
    plan = observation[0]
    policy_version = library.policy_version
    report = {
        'execution_id': str(execution.pk), 'plan_sha256': plan['plan_sha256'],
        'knowledge_base_id': library.pk, 'policy_version': policy_version,
        'active_generation_id': None, 'active_generation': None, 'readable_generations': [],
        'snapshot_sha256': None,
        'status': 'incomplete', 'scan_complete': False, 'locally_consistent': False,
        'scanned': {'expected_chunks': 0, 'entries': 0}, 'mismatches': {}, 'reasons': [],
        'checked_against': 'restored_database_only', 'point_in_time': True,
        'release_ready': False, 'traffic_permitted': False,
        'unverified_requirements': ['physical_search_engine', 'graph', 'manifest_index_binding',
            'common_recovery_watermark', 'old_primary_fencing', 'other_authorization_deltas',
            'current_object_bytes', 'generated_context_domain_accuracy', 'full_recovery_approval'],
    }
    deadline = monotonic() + budget_seconds
    try:
        snapshot = _snapshot(library.pk, max_rows, deadline)
        generations, chunks, entries = snapshot['generations'], snapshot['chunks'], snapshot['entries']
        report['scanned'] = {'expected_chunks': len(chunks), 'entries': len(entries)}
        writers = [generation for generation in generations if generation.write_active]
        if len(writers) != 1:
            raise _Incomplete('no_unique_active_generation')
        writer = writers[0]
        report['active_generation_id'] = writer.pk
        report['active_generation'] = writer.generation
        report['readable_generations'] = [
            {'id': generation.pk, 'generation': generation.generation, 'write_active': generation.write_active}
            for generation in generations
        ]
        expected_ids = {chunk.pk for chunk in chunks}
        invalid_lineage = _invalid_lineage(chunks, deadline)
        membership = Counter(entry.chunk_id for entry in entries)
        indexed_ids = set(membership)
        mismatches = dict.fromkeys(('missing_chunks', 'unexpected_entries', 'duplicate_current_membership',
            'cross_library_entries', 'source_fingerprints', 'artifact_sources', 'projection_payloads',
            'vectors', 'generation_counts', 'generation_configuration', 'source_lineage'), 0)
        mismatches['missing_chunks'] = len(expected_ids - indexed_ids)
        mismatches['unexpected_entries'] = len(indexed_ids - expected_ids)
        mismatches['duplicate_current_membership'] = sum(membership[chunk_id] > 1 for chunk_id in expected_ids)
        generations_by_id = {generation.pk: generation for generation in generations}
        generation_entry_counts = Counter()
        generation_document_ids = defaultdict(set)
        for entry in entries:
            _budget(deadline)
            generation = generations_by_id[entry.generation_id]
            chunk, artifact = entry.chunk, entry.chunk.parse_artifact
            generation_entry_counts[generation.pk] += 1
            generation_document_ids[generation.pk].add(chunk.version.document_id)
            if chunk.version.document.knowledge_base_id != library.pk:
                mismatches['cross_library_entries'] += 1
            if (chunk.version_id, chunk.chunk_id, chunk.parse_artifact_id, chunk.parser_version) in invalid_lineage:
                mismatches['source_lineage'] += 1
            if (not isinstance(entry.context_metadata, dict) or entry.context_metadata.get('source_fingerprint')
                    != snapshot['sources'][chunk.pk]['source_fingerprint']):
                mismatches['source_fingerprints'] += 1
            if (artifact is None or artifact.source_sha256 != chunk.version.sha256
                    or artifact.parser_version != chunk.parser_version or artifact.task.version_id != chunk.version_id
                    or not artifact_execution_accepted(artifact)):
                mismatches['artifact_sources'] += 1
            context, source_ids = _deterministic_context(chunk)
            context_status = entry.context_metadata.get('model_context_status') if isinstance(entry.context_metadata, dict) else None
            context_valid = (entry.context_text == context if context_status in {'disabled', 'rejected'} else
                context_status == 'accepted' and entry.context_text.startswith(context + '\n')
                and bool(entry.context_text[len(context) + 1:].strip()))
            if context_valid and context_status == 'accepted':
                # Replay the existing pure source checks on saved text. The
                # callback reads a stored suffix and never invokes a model.
                projected, _, projection_metadata = _context_projection(chunk,
                    lambda source, baseline: entry.context_text[len(context) + 1:])
                context_valid = projected == entry.context_text and projection_metadata['model_context_status'] == 'accepted'
            if (not context_valid or entry.context_source_ids != source_ids or entry.metadata != _metadata(chunk)
                    or entry.search_text != entry.context_text + '\n' + chunk.text):
                mismatches['projection_payloads'] += 1
            try:
                if generation.embedding_version == 'lexical-only-v1':
                    if entry.embedding != [] or generation.embedding_dimension != 0:
                        raise ValueError('Lexical projection has a vector')
                else:
                    checked_vector(entry.embedding, generation.embedding_dimension)
            except (ValueError, TypeError):
                mismatches['vectors'] += 1
        for generation in generations:
            _budget(deadline)
            if (generation.chunk_count != generation_entry_counts[generation.pk]
                    or generation.document_count != len(generation_document_ids[generation.pk])):
                mismatches['generation_counts'] += 1
            try:
                validate_generation_configuration(generation)
            except (ValueError, TypeError):
                mismatches['generation_configuration'] += 1
        # A second DB capture detects source/artifact/entry changes made while
        # scanning, including changes bypassing the normal library row lock.
        current = _snapshot(library.pk, max_rows, deadline)
        if current['sha256'] != snapshot['sha256']:
            raise Conflict('Recovery index source or projection changed during inspection')
        report.update(snapshot_sha256=snapshot['sha256'], scan_complete=True,
            mismatches=mismatches, locally_consistent=not any(mismatches.values()),
            status='mismatch' if any(mismatches.values()) else 'matched')
    except _Incomplete as incomplete:
        report['reasons'].append(str(incomplete))
    _offline()
    recovery_operator(actor)
    library.refresh_from_db()
    current_execution = locked_execution(library, execution.pk)
    if library.policy_version != policy_version or execution_observation(current_execution) != observation:
        raise Conflict('Recovery policy or execution changed during inspection')
    if monotonic() >= deadline:
        report.update(status='incomplete', scan_complete=False, locally_consistent=False, snapshot_sha256=None)
        if 'time_budget' not in report['reasons']:
            report['reasons'].append('time_budget')
    return report
