"""Build all replacement indexes before moving their active PostgreSQL pointers."""

import hashlib
import json
import re
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction
from django.db.models import Exists, Max, OuterRef

from knowledge_bases.models import KnowledgeBase
from retrieval.models import IndexedChunk, IndexGeneration
from retrieval.services import (
    _index_source_chunks, _source_fingerprint, build_generation, publish_generation, start_generation,
)


_PROFILE_FIELDS = ('parser_version', 'reranker_version', 'context_version', 'context_template_version')
_MAX_RECEIPT = 8 * 1024 * 1024


def _target_ids():
    active = IndexGeneration.objects.filter(knowledge_base_id=OuterRef('pk'),
                                            status=IndexGeneration.Status.ACTIVE)
    sources = _index_source_chunks(OuterRef('pk'))
    return tuple(KnowledgeBase.objects.filter(Exists(active) | Exists(sources))
                 .order_by('pk').values_list('pk', flat=True))


def _active_generations(target_ids, *, lock=False):
    generations = IndexGeneration.objects.filter(
        knowledge_base_id__in=target_ids, status=IndexGeneration.Status.ACTIVE,
    ).only('pk', 'knowledge_base_id', 'generation', 'index_backend', 'chunk_count', *_PROFILE_FIELDS)
    if lock:
        generations = generations.select_for_update().order_by('knowledge_base_id', 'pk')
    active = {}
    for generation in generations:
        if generation.knowledge_base_id in active:
            # This legacy rollback receipt can restore only one generation per library.
            raise CommandError('milvus_cutover_multiple_readable_generations')
        active[generation.knowledge_base_id] = generation
    return active


def _lock_targets(target_ids):
    locked = tuple(KnowledgeBase.objects.select_for_update().filter(pk__in=target_ids)
                   .order_by('pk').values_list('pk', flat=True))
    if locked != target_ids or _target_ids() != target_ids:
        raise CommandError('milvus_cutover_target_scope_changed')


def _source_seal(records):
    digest = hashlib.sha256()
    for chunk_id, fingerprint in records:
        if not isinstance(fingerprint, str) or not re.fullmatch('[0-9a-f]{64}', fingerprint):
            raise CommandError('milvus_cutover_source_seal_failed')
        digest.update(f'{chunk_id}:{fingerprint}\n'.encode('ascii'))
    return digest.hexdigest()


def _prepare_generation(library_id, original):
    profile = {name: getattr(original, name) for name in _PROFILE_FIELDS} if original else {}
    try:
        generation = start_generation(library_id, **profile)
        if generation.index_backend != IndexGeneration.Backend.MILVUS:
            raise CommandError(f'milvus_cutover_candidate_backend_mismatch library_id={library_id}')
        count = build_generation(generation.pk)
        generation.refresh_from_db(fields=('status', 'build_finished_at', 'chunk_count'))
    except CommandError:
        raise
    except Exception:
        raise CommandError(f'milvus_cutover_prepare_failed library_id={library_id}') from None
    if (generation.status != IndexGeneration.Status.BUILDING or generation.build_finished_at is None
            or generation.chunk_count != count):
        raise CommandError(f'milvus_cutover_build_failed library_id={library_id} generation_id={generation.pk}')
    return generation


@transaction.atomic
def _activate(target_ids, original_ids, prepared):
    _lock_targets(target_ids)
    current = _active_generations(target_ids, lock=True)
    if {library_id: generation.pk for library_id, generation in current.items()} != original_ids:
        raise CommandError('milvus_cutover_active_generations_changed')

    for library_id, generation_id in prepared.items():
        try:
            # The existing gate checks exact current source IDs, fingerprints,
            # authorization/resource state and the complete Milvus projection.
            published = publish_generation(generation_id)
        except Exception:
            published = False
        if not published:
            raise CommandError(f'milvus_cutover_publish_failed library_id={library_id} generation_id={generation_id}')

    active = _active_generations(target_ids)
    if (_target_ids() != target_ids or set(active) != set(prepared)
            or any(generation.pk != prepared[library_id]
                   or generation.index_backend != IndexGeneration.Backend.MILVUS
                   for library_id, generation in active.items())):
        raise CommandError('milvus_cutover_final_state_mismatch')
    return {library_id: _source_seal(IndexedChunk.objects.filter(generation_id=generation_id)
                                     .order_by('chunk_id').values_list('chunk_id', 'context_metadata__source_fingerprint')
                                     .iterator(chunk_size=1000))
            for library_id, generation_id in prepared.items()}


def _valid_id(value):
    return type(value) is int and 0 < value < 2**63


def _unique_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate receipt member')
    return result


def _receipt_map(values):
    if not isinstance(values, dict):
        raise ValueError('receipt map required')
    out = {}
    for key, value in values.items():
        library_id = int(key)
        if not _valid_id(library_id) or str(library_id) != key:
            raise ValueError('invalid receipt key')
        out[library_id] = value
    return out


def _read_receipt(filename):
    try:
        path = Path(filename)
        if path.is_symlink() or not path.is_file():
            raise ValueError('regular receipt file required')
        with path.open('rb') as receipt:
            raw = receipt.read(_MAX_RECEIPT + 1)
        if len(raw) > _MAX_RECEIPT:
            raise ValueError('receipt too large')
        records = [json.loads(line, object_pairs_hook=_unique_pairs)
                   for line in raw.decode('utf-8-sig').splitlines()]
        if len(records) < 2 or not all(isinstance(row, dict) for row in records):
            raise ValueError('receipt rows required')
        first, last = records[0], records[-1]
        if (set(first) != {'phase', 'library_ids', 'active_ids'} or first['phase'] != 'plan'
                or set(last) != {'phase', 'milvus_active_ids', 'source_seals'} or last['phase'] != 'activated'):
            raise ValueError('receipt was not activated')
        if not isinstance(first['library_ids'], list):
            raise ValueError('invalid target set')
        targets = tuple(first['library_ids'])
        if not all(_valid_id(value) for value in targets) or targets != tuple(sorted(set(targets))):
            raise ValueError('invalid target set')
        original = _receipt_map(first['active_ids'])
        expected = _receipt_map(last['milvus_active_ids'])
        seals = _receipt_map(last['source_seals'])
        if (set(expected) != set(targets) or set(seals) != set(targets) or not set(original) <= set(targets)
                or not all(_valid_id(value) for value in (*original.values(), *expected.values()))
                or not all(isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) for value in seals.values())
                or len(set(original.values()) | set(expected.values())) != len(original) + len(expected)
                or len(records) != len(targets) + 2):
            raise ValueError('invalid receipt maps')
        counts = {}
        for library_id, row in zip(targets, records[1:-1]):
            if (set(row) != {'phase', 'library_id', 'generation_id', 'chunks'} or row['phase'] != 'prepared'
                    or not _valid_id(row['library_id']) or row['library_id'] != library_id
                    or not _valid_id(row['generation_id']) or row['generation_id'] != expected[library_id]
                    or type(row['chunks']) is not int or row['chunks'] < 0):
                raise ValueError('invalid preparation record')
            counts[library_id] = row['chunks']
    except (OSError, ValueError, TypeError, RecursionError):
        raise CommandError('milvus_cutover_rollback_receipt_invalid') from None
    return targets, original, expected, seals, counts


@transaction.atomic
def _rollback(target_ids, original_ids, expected, seals, counts):
    _lock_targets(target_ids)
    active = _active_generations(target_ids, lock=True)
    if ({library_id: generation.pk for library_id, generation in active.items()} != expected
            or any(generation.index_backend != IndexGeneration.Backend.MILVUS for generation in active.values())):
        raise CommandError('milvus_cutover_rollback_active_changed')
    latest = dict(IndexGeneration.objects.filter(knowledge_base_id__in=target_ids)
                  .values('knowledge_base_id').annotate(latest=Max('generation'))
                  .values_list('knowledge_base_id', 'latest'))
    if any(generation.generation != latest[library_id] for library_id, generation in active.items()):
        raise CommandError('milvus_cutover_rollback_active_changed')

    originals = list(IndexGeneration.objects.select_for_update().filter(pk__in=original_ids.values())
                     .order_by('knowledge_base_id', 'pk'))
    if ({generation.knowledge_base_id: generation.pk for generation in originals} != original_ids
            or any(generation.status != IndexGeneration.Status.SUPERSEDED
                   or generation.published_at is None
                   or generation.generation >= active[generation.knowledge_base_id].generation
                   for generation in originals)):
        raise CommandError('milvus_cutover_rollback_original_changed')
    if any(generation.index_backend != IndexGeneration.Backend.MILVUS for generation in originals):
        raise CommandError('milvus_cutover_rollback_backend_retired')

    for library_id, generation in active.items():
        current = _index_source_chunks(library_id).iterator(chunk_size=300)
        if (generation.chunk_count != counts[library_id]
                or _source_seal((chunk.pk, _source_fingerprint(chunk)) for chunk in current) != seals[library_id]):
            raise CommandError(f'milvus_cutover_rollback_source_changed library_id={library_id}')

    demoted = IndexGeneration.objects.filter(pk__in=expected.values(), status=IndexGeneration.Status.ACTIVE,
                                             index_backend=IndexGeneration.Backend.MILVUS).update(
                                                 status=IndexGeneration.Status.SUPERSEDED)
    if demoted != len(expected):
        raise CommandError('milvus_cutover_rollback_active_changed')
    for original in originals:
        # Existing publication performs the exact original engine and source checks.
        # Temporarily marking the old generation building is invisible until commit.
        IndexGeneration.objects.filter(pk=original.pk).update(status=IndexGeneration.Status.BUILDING)
        try:
            restored = publish_generation(original.pk)
        except Exception:
            restored = False
        if not restored:
            raise CommandError(f'milvus_cutover_rollback_origin_unverified library_id={original.knowledge_base_id}')
        IndexGeneration.objects.filter(pk=original.pk).update(published_at=original.published_at)
    remaining = _active_generations(target_ids)
    if (_target_ids() != target_ids
            or {library_id: generation.pk for library_id, generation in remaining.items()} != original_ids):
        raise CommandError('milvus_cutover_rollback_final_state_mismatch')


class Command(BaseCommand):
    help = ('Plan an all-library Milvus cold cutover. --apply builds and atomically switches every target. '
            'Save its stdout as a UTF-8 JSONL receipt for --rollback RECEIPT when all original indexes are Milvus. '
            'Rollback is valid only before writers resume. '
            'Pause upload, ingestion, index, recovery and knowledge-base writers for the entire operation. '
            'Run migrations first. Existing index generations and storage are retained.')
    requires_migrations_checks = True

    def add_arguments(self, parser):
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument('--apply', action='store_true', help='Create and activate replacement Milvus generations.')
        mode.add_argument('--rollback', metavar='RECEIPT', help='Atomically restore validated pre-cutover active indexes.')

    def _receipt(self, fields):
        self.stdout.write(json.dumps(fields, sort_keys=True))
        self.stdout.flush()

    def handle(self, *args, **options):
        try:
            if options['rollback']:
                if options['apply']:
                    raise CommandError('milvus_cutover_rollback_apply_conflict')
                targets, original, expected, seals, counts = _read_receipt(options['rollback'])
                _rollback(targets, original, expected, seals, counts)
                self._receipt({'phase': 'rolled_back', 'active_ids': original,
                               'without_prior_active': sorted(set(targets) - set(original))})
                return
            target_ids = _target_ids()
            original = _active_generations(target_ids)
            original_ids = {library_id: generation.pk for library_id, generation in original.items()}
            self._receipt({'phase': 'plan', 'library_ids': target_ids, 'active_ids': original_ids})
            if not options['apply']:
                return

            prepared = {}
            for library_id in target_ids:
                generation = _prepare_generation(library_id, original.get(library_id))
                prepared[library_id] = generation.pk
                self._receipt({'phase': 'prepared', 'library_id': library_id,
                               'generation_id': generation.pk, 'chunks': generation.chunk_count})
            seals = _activate(target_ids, original_ids, prepared)
        except DatabaseError:
            raise CommandError('milvus_cutover_database_unavailable') from None
        self._receipt({'phase': 'activated', 'milvus_active_ids': prepared, 'source_seals': seals})
