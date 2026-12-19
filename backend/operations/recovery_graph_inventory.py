"""Bounded structural inspection of restored graph records, without release authority."""
import hashlib
import json
import math
from time import monotonic

from django.db import transaction
from django.db.models import Exists, OuterRef, Q

from documents.models import Document, DocumentDeletion, DocumentVersion
from ingestion.models import ContentChunk, ParseArtifact, ParseTask
from knowledge_bases.models import KnowledgeBase
from knowledge_bases.recovery import recovery_operator
from knowledge_bases.services import Conflict
from knowledge_graph.candidates import candidate_payload_snapshot, current_candidates
from knowledge_graph.models import Alias, Entity, EntityMerge, GraphCandidate, RelationEvidence, ReviewStatus
from .recovery_execution import _offline, execution_observation, locked_execution
from .recovery_index_inventory import _Incomplete, _budget, _inventory_visibility


def _graph_snapshot(library_id, max_rows, deadline):
    """Include incoming corrupt references as well as records owned by this library."""
    visibility = _inventory_visibility(deadline, models=(Entity, Alias, RelationEvidence,
        EntityMerge, GraphCandidate, ContentChunk, ParseArtifact, ParseTask,
        DocumentVersion, Document, DocumentDeletion, KnowledgeBase))
    queries = {
        'entities': Entity.objects.filter(Q(knowledge_base_id=library_id)
            | Q(redirect_to__knowledge_base_id=library_id)).values(
                'id', 'knowledge_base_id', 'entity_type', 'canonical_name',
                'canonical_identifier', 'context_snapshot', 'content_retired_at',
                'redirect_to_id', 'redirect_to__knowledge_base_id', 'redirect_to__entity_type',
                'redirect_to__content_retired_at', 'redirect_to__redirect_to_id'),
        'aliases': Alias.objects.filter(Q(entity__knowledge_base_id=library_id)
            | Q(source_version__document__knowledge_base_id=library_id)).values(
                'id', 'entity_id', 'entity__knowledge_base_id', 'entity__content_retired_at',
                'source_version_id', 'source_version__document__knowledge_base_id',
                'source_version__sha256', 'source_version__status', 'source_version__deletion_request__id',
                'name', 'locator', 'status', 'reviewed_by_id', 'reviewed_at', 'content_retired_at'),
        'relations': RelationEvidence.objects.filter(Q(subject__knowledge_base_id=library_id)
            | Q(object__knowledge_base_id=library_id)
            | Q(source_version__document__knowledge_base_id=library_id)).values(
                'id', 'subject_id', 'object_id', 'subject__knowledge_base_id',
                'object__knowledge_base_id', 'subject__content_retired_at', 'object__content_retired_at',
                'source_version_id', 'source_version__document__knowledge_base_id',
                'source_version__sha256', 'source_version__status', 'source_version__deletion_request__id',
                'predicate', 'locator', 'status', 'valid_from', 'valid_to',
                'reviewed_by_id', 'reviewed_at', 'content_retired_at'),
        'merges': EntityMerge.objects.filter(Q(source__knowledge_base_id=library_id)
            | Q(target__knowledge_base_id=library_id)
            | Q(evidence__subject__knowledge_base_id=library_id)
            | Q(evidence__object__knowledge_base_id=library_id)
            | Q(evidence__source_version__document__knowledge_base_id=library_id)).values(
                'id', 'source_id', 'target_id', 'evidence_id', 'status', 'content_retired_at',
                'created_by_id', 'created_at', 'revoked_by_id', 'revoked_at',
                'source__knowledge_base_id', 'target__knowledge_base_id',
                'source__entity_type', 'target__entity_type',
                'source__content_retired_at', 'target__content_retired_at',
                'source__redirect_to_id', 'target__redirect_to_id',
                'evidence__subject_id', 'evidence__object_id', 'evidence__predicate',
                'evidence__status', 'evidence__content_retired_at', 'evidence__locator',
                'evidence__source_version__document__knowledge_base_id',
                'evidence__source_version__sha256', 'evidence__source_version__status',
                'evidence__source_version__deletion_request__id'),
        'candidates': GraphCandidate.objects.filter(Q(knowledge_base_id=library_id)
            | Q(chunk__version__document__knowledge_base_id=library_id)
            | Q(chunk__parse_artifact__task__version__document__knowledge_base_id=library_id)
            | Q(parse_artifact__task__version__document__knowledge_base_id=library_id)
            | Q(created_entity__knowledge_base_id=library_id)
            | Q(created_alias__entity__knowledge_base_id=library_id)
            | Q(created_alias__source_version__document__knowledge_base_id=library_id)
            | Q(created_relation__subject__knowledge_base_id=library_id)
            | Q(created_relation__object__knowledge_base_id=library_id)
            | Q(created_relation__source_version__document__knowledge_base_id=library_id)
        ).annotate(source_predicate_matches=Exists(current_candidates().filter(pk=OuterRef('pk')))).values(
            *(field.attname for field in GraphCandidate._meta.concrete_fields), 'source_predicate_matches',
            'chunk__version_id', 'chunk__text', 'chunk__locator', 'chunk__source_spans',
            'chunk__table_data', 'chunk__parser_version', 'chunk__parse_artifact_id', 'chunk__is_current',
            'chunk__version__sha256', 'chunk__version__status', 'chunk__version__deletion_request__id',
            'chunk__version__document__knowledge_base_id',
            'parse_artifact__task__version_id', 'parse_artifact__task__status',
            'parse_artifact__task__sandbox_status', 'parse_artifact__task__completed_at',
            'parse_artifact__reviewed_by_id', 'parse_artifact__reviewed_at',
            'parse_artifact__task__version__document__knowledge_base_id',
            'parse_artifact__source_sha256', 'parse_artifact__parser_version', 'parse_artifact__quality_status',
            'created_entity__knowledge_base_id', 'created_entity__entity_type', 'created_entity__canonical_name',
            'created_entity__canonical_identifier', 'created_entity__context_snapshot', 'created_entity__content_retired_at',
            'created_alias__entity_id', 'created_alias__entity__knowledge_base_id',
            'created_alias__source_version_id', 'created_alias__source_version__document__knowledge_base_id',
            'created_alias__name', 'created_alias__locator', 'created_alias__status',
            'created_alias__reviewed_by_id', 'created_alias__reviewed_at', 'created_alias__content_retired_at',
            'created_relation__subject_id', 'created_relation__object_id', 'created_relation__predicate',
            'created_relation__subject__knowledge_base_id', 'created_relation__object__knowledge_base_id',
            'created_relation__source_version_id', 'created_relation__source_version__document__knowledge_base_id',
            'created_relation__locator', 'created_relation__status', 'created_relation__reviewed_by_id',
            'created_relation__reviewed_at', 'created_relation__content_retired_at'),
    }
    snapshot = {}
    remaining = max_rows
    for name, query in queries.items():
        _budget(deadline)
        rows = list(query.order_by('pk')[:remaining + 1])
        _budget(deadline)
        if len(rows) > remaining:
            raise _Incomplete('row_limit')
        snapshot[name] = rows
        remaining -= len(rows)
    referenced_ids = set()
    for candidate in snapshot['candidates']:
        _budget(deadline)
        if candidate['content_retired_at'] is not None:
            continue
        try:
            payload = candidate_payload_snapshot(candidate['kind'], candidate['payload'])
        except ValueError:
            continue
        referenced_ids.update(payload[field] for field in ('entity_id', 'subject_id', 'object_id') if field in payload)
    # JSON payload references have no FK. Fetch any endpoints outside the core
    # inventory so a foreign or missing pending-candidate target cannot vanish.
    referenced_ids.difference_update(row['id'] for row in snapshot['entities'])
    _budget(deadline)
    snapshot['payload_entities'] = list(Entity.objects.filter(pk__in=referenced_ids).order_by('pk').values(
        'id', 'knowledge_base_id', 'entity_type', 'content_retired_at', 'redirect_to_id')[:remaining + 1])
    _budget(deadline)
    if len(snapshot['payload_entities']) > remaining:
        raise _Incomplete('row_limit')
    snapshot['visibility'] = visibility
    snapshot['sha256'] = hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=True,
        separators=(',', ':'), default=str).encode()).hexdigest()
    _budget(deadline)
    return snapshot


def _graph_mismatches(snapshot, library_id, deadline):
    mismatches = dict.fromkeys(('cross_library_references', 'invalid_entities', 'invalid_aliases',
        'invalid_relations', 'unavailable_fact_sources', 'invalid_merges', 'unbacked_redirects'), 0)
    active_merges = {}
    for merge in snapshot['merges']:
        _budget(deadline)
        if any(merge[field] != library_id for field in ('source__knowledge_base_id',
                'target__knowledge_base_id', 'evidence__source_version__document__knowledge_base_id')):
            mismatches['cross_library_references'] += 1
        if merge['status'] not in EntityMerge.Status.values:
            mismatches['invalid_merges'] += 1
        if merge['content_retired_at'] is not None or merge['status'] != 'confirmed':
            continue
        active_merges.setdefault(merge['source_id'], []).append(merge)
        if (merge['source_id'] == merge['target_id']
                or merge['source__entity_type'] != merge['target__entity_type']
                or merge['source__content_retired_at'] is not None
                or merge['target__content_retired_at'] is not None
                or merge['target__redirect_to_id'] is not None
                or merge['source__redirect_to_id'] != merge['target_id']
                or merge['evidence__subject_id'] != merge['source_id']
                or merge['evidence__object_id'] != merge['target_id']
                or merge['evidence__predicate'] != 'same_as'
                or merge['evidence__status'] != 'confirmed'
                or merge['evidence__content_retired_at'] is not None
                or not isinstance(merge['evidence__locator'], dict) or not merge['evidence__locator']
                or merge['evidence__source_version__status'] != 'searchable'
                or merge['evidence__source_version__deletion_request__id'] is not None):
            mismatches['invalid_merges'] += 1
    for entity in snapshot['entities']:
        _budget(deadline)
        if entity['knowledge_base_id'] != library_id or (entity['redirect_to_id'] is not None
                and entity['redirect_to__knowledge_base_id'] != library_id):
            mismatches['cross_library_references'] += 1
        if entity['content_retired_at'] is not None:
            if entity['redirect_to_id'] is not None:
                mismatches['invalid_entities'] += 1
            continue
        if not entity['canonical_name'].strip() or not entity['entity_type'].strip():
            mismatches['invalid_entities'] += 1
        if entity['redirect_to_id'] is not None:
            backing = active_merges.get(entity['id'], [])
            if (entity['redirect_to_id'] == entity['id']
                    or entity['redirect_to__entity_type'] != entity['entity_type']
                    or entity['redirect_to__content_retired_at'] is not None
                    or entity['redirect_to__redirect_to_id'] is not None
                    or len(backing) != 1 or backing[0]['target_id'] != entity['redirect_to_id']):
                mismatches['unbacked_redirects'] += 1
    for name in ('aliases', 'relations'):
        for fact in snapshot[name]:
            _budget(deadline)
            scopes = (['entity__knowledge_base_id'] if name == 'aliases' else
                      ['subject__knowledge_base_id', 'object__knowledge_base_id'])
            if fact['source_version_id'] is not None:
                scopes.append('source_version__document__knowledge_base_id')
            if any(fact[field] != library_id for field in scopes):
                mismatches['cross_library_references'] += 1
            if fact['content_retired_at'] is not None:
                continue
            invalid = fact['status'] not in ReviewStatus.values
            if name == 'aliases':
                invalid |= not fact['name'].strip() or fact['entity__content_retired_at'] is not None
            else:
                invalid |= (fact['predicate'] not in RelationEvidence.Predicate.values
                    or fact['subject__content_retired_at'] is not None
                    or fact['object__content_retired_at'] is not None
                    or fact['valid_from'] is not None and fact['valid_to'] is not None
                    and fact['valid_to'] < fact['valid_from'])
            if fact['status'] == 'confirmed':
                invalid |= (not isinstance(fact['locator'], dict) or not fact['locator']
                    or name == 'relations' and fact['predicate'] == 'unknown')
                if (fact['source_version_id'] is None or fact['source_version__status'] not in {'review', 'searchable'}
                        or fact['source_version__deletion_request__id'] is not None):
                    mismatches['unavailable_fact_sources'] += 1
            mismatches['invalid_' + name] += int(invalid)
    return mismatches


def _candidate_projection_matches(candidate, payload):
    present = [kind for kind in ('entity', 'alias', 'relation') if candidate['created_' + kind + '_id'] is not None]
    if candidate['status'] != 'confirmed':
        return not present
    if present != [candidate['kind']]:
        return False
    prefix = 'created_' + candidate['kind'] + '__'
    if candidate['kind'] == 'entity':
        expected = {'knowledge_base_id': candidate['knowledge_base_id'], 'entity_type': payload['entity_type'],
            'canonical_name': payload['canonical_name'], 'canonical_identifier': payload['identifier'],
            'context_snapshot': payload['context'], 'content_retired_at': None}
    else:
        expected = {'source_version_id': candidate['chunk__version_id'], 'status': 'confirmed',
            'reviewed_by_id': candidate['reviewed_by_id'], 'reviewed_at': candidate['reviewed_at'],
            'content_retired_at': None, 'locator': {**candidate['source_locator'],
                'chunk_id': 'evidence:' + str(candidate['chunk_id']),
                'parse_artifact_id': candidate['parse_artifact_id'], 'evidence_sha256': candidate['evidence_sha256']}}
        expected.update(payload)
    actual = {field: candidate[prefix + field] for field in expected}
    # JSON equality must distinguish a numeric locator from a boolean locator.
    return json.dumps(actual, sort_keys=True, default=str) == json.dumps(expected, sort_keys=True, default=str)


def _candidate_mismatches(snapshot, library_id, deadline):
    mismatches = dict.fromkeys(('candidate_scopes', 'candidate_payload_scopes', 'candidate_snapshots', 'candidate_lineage',
        'candidate_reviews', 'candidate_payloads', 'candidate_projections'), 0)
    observations = dict.fromkeys(('source_predicate_matches', 'source_predicate_misses', 'retired_snapshots_skipped'), 0)
    entities = {row['id']: row for row in snapshot['entities'] + snapshot['payload_entities']}
    for candidate in snapshot['candidates']:
        _budget(deadline)
        scopes = ['knowledge_base_id', 'chunk__version__document__knowledge_base_id',
            'parse_artifact__task__version__document__knowledge_base_id']
        if candidate['created_entity_id'] is not None:
            scopes.append('created_entity__knowledge_base_id')
        if candidate['created_alias_id'] is not None:
            scopes.extend(('created_alias__entity__knowledge_base_id',
                'created_alias__source_version__document__knowledge_base_id'))
        if candidate['created_relation_id'] is not None:
            scopes.extend(('created_relation__subject__knowledge_base_id', 'created_relation__object__knowledge_base_id',
                'created_relation__source_version__document__knowledge_base_id'))
        mismatches['candidate_scopes'] += int(any(candidate[field] != library_id for field in scopes))
        if candidate['kind'] not in {'entity', 'alias', 'relation'} or candidate['status'] not in ReviewStatus.values:
            mismatches['candidate_reviews'] += 1
        if candidate['content_retired_at'] is not None:
            observations['retired_snapshots_skipped'] += 1
            continue
        observations['source_predicate_matches' if candidate['source_predicate_matches'] else 'source_predicate_misses'] += 1
        saved = {'text': candidate['evidence_text'], 'locator': candidate['source_locator'],
            'source_spans': candidate['source_spans'], 'table_data': candidate['table_snapshot'],
            'parser_version': candidate['parser_version'], 'parse_artifact_id': candidate['parse_artifact_id'],
            'source_sha256': candidate['source_sha256']}
        source = {'text': candidate['chunk__text'], 'locator': candidate['chunk__locator'],
            'source_spans': candidate['chunk__source_spans'], 'table_data': candidate['chunk__table_data'],
            'parser_version': candidate['chunk__parser_version'], 'parse_artifact_id': candidate['chunk__parse_artifact_id'],
            'source_sha256': candidate['chunk__version__sha256']}
        hashes = [hashlib.sha256(json.dumps(evidence, sort_keys=True, ensure_ascii=False,
            separators=(',', ':')).encode()).hexdigest() for evidence in (saved, source)]
        if (any(digest != candidate['evidence_sha256'] for digest in hashes)
                or not candidate['evidence_quote'].strip() or candidate['evidence_quote'] not in candidate['evidence_text']
                or not isinstance(candidate['source_locator'], dict) or not candidate['source_locator']
                or not isinstance(candidate['source_spans'], list) or not isinstance(candidate['table_snapshot'], dict)):
            mismatches['candidate_snapshots'] += 1
        if (candidate['parse_artifact_id'] != candidate['chunk__parse_artifact_id']
                or candidate['parse_artifact__task__version_id'] != candidate['chunk__version_id']
                or candidate['parse_artifact__source_sha256'] != candidate['source_sha256']
                or candidate['parse_artifact__parser_version'] != candidate['parser_version']):
            mismatches['candidate_lineage'] += 1
        if (candidate['revision'] < 1 or candidate['policy_version'] < 1
                or candidate['confidence'] is not None and (not math.isfinite(candidate['confidence'])
                    or not 0 <= candidate['confidence'] <= 1)
                or candidate['status'] in {'confirmed', 'rejected'} and (
                    candidate['revision'] < 2 or candidate['reviewed_by_id'] is None or candidate['reviewed_at'] is None
                    or candidate['reviewed_by_id'] == candidate['submitted_by_id'] or not candidate['review_notes'].strip())):
            mismatches['candidate_reviews'] += 1
        try:
            payload = candidate_payload_snapshot(candidate['kind'], candidate['payload'])
        except ValueError:
            mismatches['candidate_payloads'] += 1
            continue
        if payload != candidate['payload']:
            mismatches['candidate_payloads'] += 1
        if any(payload[field] not in entities or entities[payload[field]]['knowledge_base_id'] != library_id
                for field in ('entity_id', 'subject_id', 'object_id') if field in payload):
            mismatches['candidate_payload_scopes'] += 1
        if isinstance(candidate['source_locator'], dict) and not _candidate_projection_matches(candidate, payload):
            mismatches['candidate_projections'] += 1
    return mismatches, observations


@transaction.atomic
def recovery_graph_inventory(actor, library_id, execution_id, *, max_rows=1000, budget_seconds=5):
    """Check restored graph structure and candidate snapshots, never domain accuracy."""
    _offline()
    if (type(library_id) is not int or not 0 < library_id < 2**63
            or type(max_rows) is not int or not 1 <= max_rows <= 1000
            or type(budget_seconds) not in (int, float) or not math.isfinite(budget_seconds)
            or not 0 < budget_seconds <= 30):
        raise ValueError('Invalid offline graph inventory bounds')
    recovery_operator(actor)
    library = KnowledgeBase.objects.select_for_update().get(pk=library_id)
    execution = locked_execution(library, execution_id)
    observation, policy_version = execution_observation(execution), library.policy_version
    plan = observation[0]
    report = {
        'execution_id': str(execution.pk), 'plan_sha256': plan['plan_sha256'],
        'knowledge_base_id': library.pk, 'policy_version': policy_version,
        'snapshot_sha256': None, 'status': 'incomplete', 'scan_complete': False,
        'locally_consistent': False, 'scanned': {}, 'mismatches': {}, 'observations': {}, 'reasons': [],
        'checked_against': 'restored_database_structure_only', 'point_in_time': True,
        'release_ready': False, 'traffic_permitted': False,
        'unverified_requirements': ['candidate_source_authenticity', 'chunk_parent_lineage', 'source_bytes',
            'source_temporal_applicability', 'graph_domain_accuracy', 'graph_manifest_binding',
            'review_audit_chain', 'physical_graph_rebuild', 'common_recovery_watermark',
            'old_primary_fencing', 'other_authorization_deltas', 'full_recovery_approval'],
    }
    deadline = monotonic() + budget_seconds
    try:
        snapshot = _graph_snapshot(library.pk, max_rows, deadline)
        report['scanned'] = {name: len(snapshot[name]) for name in (
            'entities', 'aliases', 'relations', 'merges', 'candidates', 'payload_entities')}
        mismatches = _graph_mismatches(snapshot, library.pk, deadline)
        candidate_mismatches, observations = _candidate_mismatches(snapshot, library.pk, deadline)
        mismatches.update(candidate_mismatches)
        if _graph_snapshot(library.pk, max_rows, deadline)['sha256'] != snapshot['sha256']:
            raise Conflict('Recovery graph records changed during inspection')
        report.update(snapshot_sha256=snapshot['sha256'], scan_complete=True,
            mismatches=mismatches, observations=observations, locally_consistent=not any(mismatches.values()),
            status='mismatch' if any(mismatches.values()) else 'matched')
    except _Incomplete as incomplete:
        report['reasons'].append(str(incomplete))
    _offline()
    recovery_operator(actor)
    library.refresh_from_db()
    current_execution = locked_execution(library, execution.pk)
    if library.policy_version != policy_version or execution_observation(current_execution) != observation:
        raise Conflict('Recovery policy or execution changed during graph inspection')
    if monotonic() >= deadline:
        report.update(status='incomplete', scan_complete=False, locally_consistent=False, snapshot_sha256=None)
        if 'time_budget' not in report['reasons']:
            report['reasons'].append('time_budget')
    return report
