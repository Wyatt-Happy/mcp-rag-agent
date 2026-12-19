"""Move one library's current retained sources to its pinned GPU writer."""

import json
import re
from itertools import islice

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, connection, transaction

from conversation.automatic_scope import run_library_ids
from conversation.models import ConversationRun
from documents.models import WorkspaceEvent
from identity.administration import current_administrator
from knowledge_bases.models import KnowledgeBase
from model_gateway.configuration import EMBEDDING_GEMMA_GPU_CONTRACT
from operations.authorization_gate import AuthorizationAnchorGateError, require_authorization_anchor
from operations.resource_pressure import ResourcePressureError, require_resource_capacity
from retrieval.embedding_cache import warm_chunks
from retrieval.embedding_pipeline import (
    EmbeddingPipelineError, index_embedding_configuration, validate_generation_configuration,
)
from retrieval.milvus_backend import MilvusIndex
from retrieval.models import IndexedChunk, IndexGeneration
from retrieval.services import (
    _index_artifact_source, _index_projection_fields, _source_fingerprint, _source_parent_rows,
    build_generation, publish_generation, start_generation,
)


_WINDOW = 64
_LIVE_STATUSES = ('queued', 'running', 'awaiting_input')
_PROFILE_FIELDS = ('parser_version', 'reranker_version', 'context_version', 'context_template_version')


def _authorized_operator(actor_id, library_id):
    actor = get_user_model().objects.filter(pk=actor_id, is_active=True).first()
    operator = current_administrator(actor)
    if (operator is None or settings.MCP_RAG_RECOVERY_LOCK or not KnowledgeBase.objects.filter(
            pk=library_id, published=True, recovery_content_pending=False).exists()
            or KnowledgeBase.objects.filter(recovery_authorization_pending=True).exists()):
        raise CommandError('gpu_history_operation_unavailable')
    require_authorization_anchor('knowledge_base', library_id)
    return operator


def _pinned_gpu(fingerprint):
    configuration, current = index_embedding_configuration(for_write=True)
    if (configuration.get('selection_mode') != 'embedding_write'
            or configuration.get('contract_sha256') != EMBEDDING_GEMMA_GPU_CONTRACT
            or current != fingerprint):
        raise CommandError('gpu_history_writer_changed')


def _index_scope(library_id, original_ids, fingerprint, *, original_status=IndexGeneration.Status.ACTIVE):
    cohort = list(IndexGeneration.objects.filter(knowledge_base_id=library_id,
        pk__in=original_ids, status=original_status).order_by('pk'))
    gpu = [generation for generation in cohort if generation.embedding_version == fingerprint]
    if (len(gpu) != 1 or {generation.pk for generation in cohort} != original_ids
            or any(generation.index_backend != IndexGeneration.Backend.MILVUS or generation.published_at is None
                   for generation in cohort)
            or any(generation.write_active != (original_status == IndexGeneration.Status.ACTIVE
                    and generation.pk == gpu[0].pk) for generation in cohort)):
        raise CommandError('gpu_history_original_generations_changed')
    writer = gpu[0]
    if (writer.embedding_configuration.get('selection_mode') != 'embedding_write'
            or writer.embedding_configuration.get('contract_sha256') != EMBEDDING_GEMMA_GPU_CONTRACT):
        raise CommandError('gpu_history_original_generations_changed')
    _pinned_gpu(fingerprint)
    if original_status == IndexGeneration.Status.ACTIVE and not _active_is(library_id, original_ids):
        raise CommandError('gpu_history_original_generations_changed')

    source = _index_artifact_source(library_id, None, protected_source=True)
    # A successful unblock makes the existing projection available again. Keep
    # those projections live until the reversible moderation case is resolved.
    base = _index_artifact_source(library_id, None)
    if base.exclude(pk__in=source.values('pk')).filter(version__document__workspace_deleted_at__isnull=True).exists():
        raise CommandError('gpu_history_reversible_source_present')
    rows = IndexedChunk.objects.filter(generation__in=cohort)
    retained = rows.filter(chunk_id__in=source.values('pk'))
    covered = dict(retained.values_list('chunk_id', 'generation_id'))
    if len(covered) != retained.count() or set(covered) != set(source.values_list('pk', flat=True)):
        raise CommandError('gpu_history_original_coverage_changed')
    legacy = sorted(chunk_id for chunk_id, generation_id in covered.items() if generation_id != writer.pk)
    return writer, source, legacy, {
        'library_id': library_id,
        'original_generation_ids': sorted(original_ids),
        'writer_generation_id': writer.pk,
        'legacy_chunks': len(legacy),
        'retained_gpu_chunks': len(covered) - len(legacy),
        'excluded_legacy_chunks': rows.exclude(generation=writer).count() - len(legacy),
        'document_versions': source.order_by().values('version_id').distinct().count(),
    }


def _active_is(library_id, generation_ids):
    active = IndexGeneration.objects.filter(knowledge_base_id=library_id, status=IndexGeneration.Status.ACTIVE)
    return set(active.values_list('pk', flat=True)) == generation_ids


def _require_session_quiet(library_id, *, lock=False):
    if lock and connection.vendor == 'postgresql':
        # Run/status creation follows KB lock → ConversationRun write. A
        # competing writer causes immediate rollback. Existing readers retain
        # MVCC visibility and can start new runs immediately after commit.
        table = connection.ops.quote_name(ConversationRun._meta.db_table)
        with connection.cursor() as cursor:
            cursor.execute(f'LOCK TABLE {table} IN SHARE MODE NOWAIT')
    active = ConversationRun.objects.filter(status__in=_LIVE_STATUSES).select_related('conversation')
    for run in active:
        try:
            libraries = run_library_ids(run)
        except (PermissionError, ValueError, TypeError):
            raise CommandError('gpu_history_conversation_scope_unknown') from None
        if library_id in libraries:
            raise CommandError('gpu_history_conversation_in_flight')


def _candidate(library_id, generation_id, fingerprint, status):
    generation = IndexGeneration.objects.select_for_update().filter(
        pk=generation_id, knowledge_base_id=library_id, status=status,
        embedding_version=fingerprint, index_backend=IndexGeneration.Backend.MILVUS,
        build_finished_at__isnull=False).first()
    if (generation is None or not generation.chunk_count
            or generation.embedding_configuration.get('contract_sha256') != EMBEDDING_GEMMA_GPU_CONTRACT):
        raise CommandError('gpu_history_candidate_unavailable')
    return generation


@transaction.atomic
def _activate(library_id, original_ids, fingerprint, generation_id, actor_id):
    KnowledgeBase.objects.select_for_update().get(pk=library_id)
    operator = _authorized_operator(actor_id, library_id)
    _writer, _source, _legacy, _plan = _index_scope(library_id, original_ids, fingerprint)
    candidate = _candidate(library_id, generation_id, fingerprint, IndexGeneration.Status.BUILDING)
    if not publish_generation(candidate.pk, protected_source=True):
        raise CommandError('gpu_history_publish_failed')
    # Verify after the expensive Milvus read, so this lock spans only the
    # final small transaction tail. Failing here rolls back every SQL pointer.
    _require_session_quiet(library_id, lock=True)
    WorkspaceEvent.objects.create(actor=operator, action='gpu_history_activated',
        target_type='knowledge_base', target_id=library_id, revision=candidate.generation,
        details={'candidate_id': candidate.pk, 'original_generation_ids': sorted(original_ids),
                 'embedding_fingerprint': fingerprint, 'chunks': candidate.chunk_count})


def _verify_retained_generation(generation, source):
    validate_generation_configuration(generation)
    entries = IndexedChunk.objects.filter(generation=generation,
        chunk_id__in=source.values('pk')).select_related(
            'generation', 'chunk__version__document__knowledge_base__project')
    rows = entries.iterator(chunk_size=_WINDOW)
    index = MilvusIndex(generation)
    while window := list(islice(rows, _WINDOW)):
        parents = _source_parent_rows([entry.chunk for entry in window])
        if any(entry.context_metadata.get('source_fingerprint') != _source_fingerprint(
                entry.chunk, parent_rows=parents) for entry in window):
            raise CommandError('gpu_history_rollback_source_changed')
        if not index.verify_delta(window, fields=_index_projection_fields):
            raise CommandError('gpu_history_rollback_index_unverified')


@transaction.atomic
def _rollback(library_id, original_ids, fingerprint, generation_id, actor_id):
    KnowledgeBase.objects.select_for_update().get(pk=library_id)
    operator = _authorized_operator(actor_id, library_id)
    require_resource_capacity('publish')
    candidate = _candidate(library_id, generation_id, fingerprint, IndexGeneration.Status.ACTIVE)
    activation = WorkspaceEvent.objects.filter(action='gpu_history_activated',
        target_type='knowledge_base', target_id=library_id, revision=candidate.generation).order_by('-pk').first()
    if (activation is None or activation.details != {'candidate_id': candidate.pk,
            'original_generation_ids': sorted(original_ids), 'embedding_fingerprint': fingerprint,
            'chunks': candidate.chunk_count} or not candidate.write_active or not _active_is(library_id, {candidate.pk})):
        raise CommandError('gpu_history_rollback_candidate_changed')
    writer, source, _legacy, _plan = _index_scope(
        library_id, original_ids, fingerprint, original_status=IndexGeneration.Status.SUPERSEDED)
    if set(candidate.entries.values_list('chunk_id', flat=True)) != set(source.values_list('pk', flat=True)):
        raise CommandError('gpu_history_rollback_source_changed')
    for previous in IndexGeneration.objects.select_for_update().filter(pk__in=original_ids).order_by('pk'):
        _verify_retained_generation(previous, source)
    _require_session_quiet(library_id, lock=True)
    require_authorization_anchor('knowledge_base', library_id)
    candidate.status = IndexGeneration.Status.SUPERSEDED
    candidate.write_active = False
    candidate.save(update_fields=['status', 'write_active'])
    IndexGeneration.objects.filter(pk__in=original_ids).update(status=IndexGeneration.Status.ACTIVE)
    IndexGeneration.objects.filter(pk=writer.pk).update(write_active=True)
    WorkspaceEvent.objects.create(actor=operator, action='gpu_history_rolled_back',
        target_type='knowledge_base', target_id=library_id, revision=candidate.generation,
        details={'candidate_id': candidate.pk, 'original_generation_ids': sorted(original_ids)})


class Command(BaseCommand):
    help = ('Plan one library GPU migration. Warm then build in a low-traffic window. '
            'Activate and rollback preserve original SQL and Milvus history.')
    requires_migrations_checks = True

    def add_arguments(self, parser):
        parser.add_argument('library_id', type=int)
        parser.add_argument('--actor', type=int, required=True, help='Current workspace administrator ID.')
        parser.add_argument('--embedding-fingerprint', required=True)
        parser.add_argument('--generation-ids', nargs='+', type=int, required=True)
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument('--warm', action='store_true', help='Fill only missing historical GPU vectors.')
        mode.add_argument('--build', action='store_true', help='Prepare an inactive index using cached vectors only.')
        mode.add_argument('--activate', type=int, metavar='CANDIDATE_ID')
        mode.add_argument('--rollback', type=int, metavar='CANDIDATE_ID')

    def _receipt(self, phase, **fields):
        self.stdout.write(json.dumps({'phase': phase, **fields}, sort_keys=True))
        self.stdout.flush()

    def handle(self, *args, **options):
        library_id, actor_id = options['library_id'], options['actor']
        fingerprint, generations = options['embedding_fingerprint'], options['generation_ids']
        original_ids = set(generations)
        activate, rollback = options['activate'], options['rollback']
        if (len(original_ids) < 2 or len(original_ids) != len(generations) or any(not 0 < value < 2**63 for value in (
                library_id, actor_id, *original_ids, *(value for value in (activate, rollback) if value is not None)))
                or not re.fullmatch(r'[0-9a-f]{64}', fingerprint)):
            raise CommandError('gpu_history_scope_invalid')
        try:
            _authorized_operator(actor_id, library_id)
            if rollback is not None:
                _rollback(library_id, original_ids, fingerprint, rollback, actor_id)
                self._receipt('rolled_back', active_ids=sorted(original_ids))
                return
            writer, source, legacy, plan = _index_scope(library_id, original_ids, fingerprint)
            self._receipt('plan', **plan)
            if options['warm']:
                filled = 0
                for start in range(0, len(legacy), _WINDOW):
                    batch = legacy[start:start + _WINDOW]

                    def warm_guard():
                        _authorized_operator(actor_id, library_id)
                        require_resource_capacity('rebuild')
                        if list(source.filter(pk__in=batch).values_list('pk', flat=True)) != batch:
                            raise CommandError('gpu_history_source_changed')

                    warm_guard()
                    filled += warm_chunks(batch, expected_embedding_version=fingerprint, execution_guard=warm_guard)
                self._receipt('warmed', new_cache_entries=filled)
            elif options['build']:
                # Preflight before holding the library lock for Milvus writes.
                _require_session_quiet(library_id)
                profile = {field: getattr(writer, field) for field in _PROFILE_FIELDS}
                candidate = start_generation(library_id, **profile)
                if candidate.embedding_version != fingerprint:
                    raise CommandError('gpu_history_writer_changed')
                self._receipt('building', generation_id=candidate.pk)

                def guard():
                    _authorized_operator(actor_id, library_id)

                count = build_generation(candidate.pk, execution_guard=guard, cached_only=True,
                                         protected_source=True, raise_on_failure=True)
                if not count:
                    raise CommandError('gpu_history_build_failed')
                self._receipt('built', generation_id=candidate.pk)
            elif activate is not None:
                _require_session_quiet(library_id)
                _activate(library_id, original_ids, fingerprint, activate, actor_id)
                self._receipt('activated', active_ids=[activate], retained_generation_ids=sorted(original_ids))
        except DatabaseError:
            raise CommandError('gpu_history_database_unavailable_or_busy') from None
        except (EmbeddingPipelineError, AuthorizationAnchorGateError, ResourcePressureError) as error:
            raise CommandError(str(error)) from None
        except (RuntimeError, ValueError, TypeError):
            raise CommandError('gpu_history_operation_failed') from None
