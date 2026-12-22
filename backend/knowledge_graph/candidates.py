"""Evidence-bound manual candidates; approval is an independent transaction."""
import hashlib
import json
import re
from datetime import timedelta
from uuid import UUID

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q, Subquery
from django.utils import timezone

from documents.models import DocumentVersion
from ingestion.models import ContentChunk
from ingestion.publication import publishable_artifacts
from knowledge_bases.services import visible_to
from .models import Alias, Entity, EntityMerge, GraphAuditEvent, GraphCandidate, RelationEvidence, ReviewStatus
from .clause_identity import filter_clause_identity


class CandidateConflict(Exception):
    pass


def guard_graph_governance(user):
    if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False):
        from identity.administration import current_administrator
        if current_administrator(user) is not None:
            raise NotImplementedError('当前工作区尚未支持该操作')
        raise PermissionError('Not found')


def current_sources():
    return ContentChunk.objects.filter(
        version__status='searchable', is_current=True,
        version__document__workspace_deleted_at__isnull=True, version__document__globally_blocked=False,
        version__deletion_request__isnull=True,
        parse_artifact__source_sha256=F('version__sha256'),
        parse_artifact__task__version_id=F('version_id'),
        parse_artifact__parser_version=F('parser_version'),
        parse_artifact__in=publishable_artifacts(),
        parse_artifact__quality_status__in=['ready', 'approved'])


def current_candidates():
    return GraphCandidate.objects.filter(
        content_retired_at__isnull=True,
        chunk__in=current_sources(), parse_artifact_id=F('chunk__parse_artifact_id'),
        knowledge_base_id=F('chunk__version__document__knowledge_base_id'),
        source_sha256=F('chunk__version__sha256'), evidence_text=F('chunk__text'),
        source_locator=F('chunk__locator'), source_spans=F('chunk__source_spans'),
        table_snapshot=F('chunk__table_data'), parser_version=F('chunk__parser_version'))


def facts_with_current_source(query):
    query = filter_clause_identity(query)
    query = query.filter(content_retired_at__isnull=True).filter(Q(candidate_origin__isnull=True) | Q(
        candidate_origin__in=current_candidates().filter(status=ReviewStatus.CONFIRMED)))
    # Keep immutable historical facts, but hide projections from an older
    # version once a newer searchable version is published. A withdrawn
    # replacement does not supersede the last published evidence.
    if query.model in (Alias, RelationEvidence):
        query = query.filter(source_version__deletion_request__isnull=True).filter(
            Q(source_version__isnull=True) | Q(source_version__document__globally_blocked=False,
                                              source_version__document__workspace_deleted_at__isnull=True))
        newer_searchable = DocumentVersion.objects.filter(
            document_id=OuterRef('source_version__document_id'),
            version__gt=OuterRef('source_version__version'),
            status=DocumentVersion.Status.SEARCHABLE,
            deletion_request__isnull=True,
        )
        query = query.filter(
            Q(source_version__isnull=True) | ~Exists(newer_searchable))
    if query.model is Alias:
        query = query.filter(entity__content_retired_at__isnull=True)
    elif query.model is RelationEvidence:
        query = query.filter(subject__content_retired_at__isnull=True, object__content_retired_at__isnull=True)
    elif query.model is Entity:
        proof = facts_with_current_source(RelationEvidence.objects).filter(
            status='confirmed', predicate='same_as', source_version__status='searchable')
        merges = EntityMerge.objects.filter(
            source_id=OuterRef('pk'), target_id=OuterRef('redirect_to_id'),
            target__knowledge_base_id=OuterRef('knowledge_base_id'),
            target__content_retired_at__isnull=True, content_retired_at__isnull=True,
            status='confirmed', evidence__in=proof,
            evidence__subject_id=OuterRef('pk'), evidence__object_id=OuterRef('redirect_to_id'))
        query = query.annotate(current_redirect_id=Subquery(merges.values('target_id')[:1]))
    return query


def visible_candidates(user, library_id):
    guard_graph_governance(user)
    return current_candidates().select_related('chunk__version__document').filter(
        knowledge_base_id=library_id,
        knowledge_base_id__in=visible_to(user, 'read').values('pk')).filter(
        Q(submitted_by_id=getattr(user, 'pk', None)) | Q(
            knowledge_base_id__in=visible_to(user, 'review').values('pk')))


def _lock_scope(user, library_id):
    subject = get_user_model().objects.select_for_update().filter(pk=getattr(user, 'pk', None)).first()
    library = visible_to(user, 'read').select_for_update().filter(pk=library_id).first()
    if not subject or not subject.is_active or library is None:
        raise GraphCandidate.DoesNotExist
    return library


def _text(payload, name, maximum, *, optional=False):
    value = payload.get(name, '' if optional else None)
    if not isinstance(value, str) or len(value) > maximum or not optional and not value.strip():
        raise ValueError('Invalid candidate field')
    return value.strip()


def _entity(entity_id, library_id):
    if type(entity_id) is not int or not 0 < entity_id < 2**63:
        raise ValueError('Invalid entity')
    entity = facts_with_current_source(Entity.objects).filter(
        pk=entity_id, knowledge_base_id=library_id, redirect_to__isnull=True).first()
    if entity is None:
        raise GraphCandidate.DoesNotExist
    return entity


def candidate_payload_snapshot(kind, payload):
    """Normalize the stored payload schema without consulting current entity visibility."""
    if not isinstance(payload, dict):
        raise ValueError('Invalid candidate payload')
    if kind == 'entity' and set(payload) <= {'canonical_name', 'entity_type', 'identifier', 'context'}:
        entity_type = _text(payload, 'entity_type', 32)
        if entity_type not in {'project', 'pipeline', 'station', 'equipment', 'term', 'standard', 'clause'}:
            raise ValueError('Invalid entity type')
        return {'canonical_name': _text(payload, 'canonical_name', 255), 'entity_type': entity_type,
                'identifier': _text(payload, 'identifier', 128, optional=True),
                'context': _text(payload, 'context', 1000, optional=True)}
    if kind == 'alias' and set(payload) == {'entity_id', 'name'}:
        if type(payload['entity_id']) is not int or not 0 < payload['entity_id'] < 2**63:
            raise ValueError('Invalid entity')
        return {'entity_id': payload['entity_id'], 'name': _text(payload, 'name', 255)}
    if kind == 'relation' and set(payload) == {'subject_id', 'object_id', 'predicate'}:
        if any(type(payload[field]) is not int or not 0 < payload[field] < 2**63
                for field in ('subject_id', 'object_id')):
            raise ValueError('Invalid entity')
        if (not isinstance(payload['predicate'], str)
                or payload['predicate'] not in RelationEvidence.Predicate.values
                or payload['predicate'] == RelationEvidence.Predicate.UNKNOWN):
            raise ValueError('Invalid relation type')
        return dict(payload)
    raise ValueError('Invalid candidate kind or fields')


def _payload(kind, payload, library_id):
    # Keep current entity checks in their original order at the write boundary.
    if isinstance(payload, dict):
        if kind == 'alias' and set(payload) == {'entity_id', 'name'}:
            _entity(payload['entity_id'], library_id)
        elif kind == 'relation' and set(payload) == {'subject_id', 'object_id', 'predicate'}:
            _entity(payload['subject_id'], library_id); _entity(payload['object_id'], library_id)
    return candidate_payload_snapshot(kind, payload)


@transaction.atomic
def submit_candidate(user, data, key):
    guard_graph_governance(user)
    if (not isinstance(data, dict) or set(data) != {'knowledge_base_id', 'chunk_id', 'kind', 'payload', 'evidence_quote', 'rationale'}
            or type(data['knowledge_base_id']) is not int or not 0 < data['knowledge_base_id'] < 2**63
            or not isinstance(data['chunk_id'], str) or not re.fullmatch(r'evidence:[1-9][0-9]{0,18}', data['chunk_id'])
            or not isinstance(key, str)):
        raise ValueError('Invalid graph candidate')
    try:
        submission_key = UUID(key)
    except (ValueError, AttributeError) as error:
        raise ValueError('Invalid submission key') from error
    library = _lock_scope(user, data['knowledge_base_id'])
    chunk_pk = int(data['chunk_id'].split(':')[1])
    if chunk_pk >= 2**63:
        raise ValueError('Invalid evidence')
    chunk = current_sources().select_for_update(of=('self',)).select_related('version__document').filter(
        pk=chunk_pk, version__document__knowledge_base_id=library.pk).first()
    if chunk is None:
        raise GraphCandidate.DoesNotExist
    quote = _text(data, 'evidence_quote', 10000)
    rationale = _text(data, 'rationale', 2000)
    if quote not in chunk.text:
        raise ValueError('Quote is not in source evidence')
    payload = _payload(data['kind'], data['payload'], library.pk)
    existing = GraphCandidate.objects.filter(submitted_by=user, submission_key=submission_key).first()
    if existing:
        if (existing.chunk_id, existing.kind, existing.payload, existing.evidence_quote, existing.rationale) != (
                chunk.pk, data['kind'], payload, quote, rationale):
            raise CandidateConflict('Submission key changed')
        if not visible_candidates(user, library.pk).filter(pk=existing.pk).exists():
            raise GraphCandidate.DoesNotExist
        return existing, False
    if GraphCandidate.objects.filter(submitted_by=user, created_at__gte=timezone.now() - timedelta(minutes=1)).count() >= 20:
        raise CandidateConflict('Candidate rate limit')
    snapshot = {'text': chunk.text, 'locator': chunk.locator, 'source_spans': chunk.source_spans,
                'table_data': chunk.table_data, 'parser_version': chunk.parser_version,
                'parse_artifact_id': chunk.parse_artifact_id, 'source_sha256': chunk.version.sha256}
    candidate = GraphCandidate.objects.create(
        knowledge_base=library, chunk=chunk, parse_artifact_id=chunk.parse_artifact_id,
        kind=data['kind'], payload=payload, evidence_quote=quote, rationale=rationale,
        source_sha256=chunk.version.sha256, evidence_text=chunk.text, source_locator=chunk.locator,
        source_spans=chunk.source_spans, table_snapshot=chunk.table_data, parser_version=chunk.parser_version,
        evidence_sha256=hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False,
            separators=(',', ':')).encode()).hexdigest(), policy_version=library.policy_version,
        submitted_by=user, submission_key=submission_key)
    GraphAuditEvent.objects.create(knowledge_base=library, actor=user, action='candidate_submit',
        object_type='graph_candidate', object_id=candidate.pk,
        details={'kind': candidate.kind, 'chunk_id': chunk.evidence_reference, 'policy_version': library.policy_version})
    return candidate, True


@transaction.atomic
def review_candidate(user, candidate_id, *, decision, expected_revision, notes):
    guard_graph_governance(user)
    if (type(candidate_id) is not int or candidate_id < 1
            or decision not in {ReviewStatus.CONFIRMED, ReviewStatus.REJECTED}
            or type(expected_revision) is not int or expected_revision < 1
            or not isinstance(notes, str) or not notes.strip() or len(notes) > 500):
        raise ValueError('Invalid candidate review')
    library_id = GraphCandidate.objects.filter(pk=candidate_id).values_list('knowledge_base_id', flat=True).first()
    library = _lock_scope(user, library_id)
    if not visible_to(user, 'review').filter(pk=library_id).exists():
        raise GraphCandidate.DoesNotExist
    candidate = visible_candidates(user, library_id).select_for_update(of=('self',)).filter(pk=candidate_id).first()
    if candidate is None or candidate.submitted_by_id == user.pk:
        raise GraphCandidate.DoesNotExist
    if candidate.policy_version != library.policy_version:
        raise CandidateConflict('Source policy changed')
    if candidate.status in {ReviewStatus.CONFIRMED, ReviewStatus.REJECTED}:
        if (candidate.status == decision and candidate.review_notes == notes.strip()
                and candidate.revision - 1 == expected_revision):
            return candidate
        raise CandidateConflict('Decision is final')
    if candidate.revision != expected_revision:
        raise CandidateConflict('Revision changed')
    payload = _payload(candidate.kind, candidate.payload, library_id)
    now = timezone.now()
    locator = {**candidate.source_locator, 'chunk_id': candidate.chunk.evidence_reference,
               'parse_artifact_id': candidate.parse_artifact_id, 'evidence_sha256': candidate.evidence_sha256}
    if decision == ReviewStatus.CONFIRMED:
        if candidate.kind == 'entity':
            candidate.created_entity = Entity.objects.create(knowledge_base=library,
                entity_type=payload['entity_type'], canonical_name=payload['canonical_name'],
                canonical_identifier=payload['identifier'], context_snapshot=payload['context'])
        elif candidate.kind == 'alias':
            if Alias.objects.filter(entity_id=payload['entity_id'], name=payload['name'],
                                    content_retired_at__isnull=True).exists():
                raise CandidateConflict('Alias already exists; review its original source')
            candidate.created_alias = Alias.objects.create(entity_id=payload['entity_id'], name=payload['name'],
                source_version=candidate.chunk.version, locator=locator, status=decision, reviewed_by=user, reviewed_at=now)
        else:
            candidate.created_relation = RelationEvidence.objects.create(subject_id=payload['subject_id'],
                object_id=payload['object_id'], predicate=payload['predicate'], source_version=candidate.chunk.version,
                locator=locator, status=decision, reviewed_by=user, reviewed_at=now)
    candidate.status = decision; candidate.revision += 1
    candidate.reviewed_by = user; candidate.reviewed_at = now; candidate.review_notes = notes.strip()
    candidate.save(update_fields=['status', 'revision', 'reviewed_by', 'reviewed_at', 'review_notes',
                                 'created_entity', 'created_alias', 'created_relation'])
    if not current_candidates().filter(pk=candidate.pk).exists():
        raise GraphCandidate.DoesNotExist
    GraphAuditEvent.objects.create(knowledge_base=library, actor=user,
        action='candidate_confirm' if decision == ReviewStatus.CONFIRMED else 'candidate_reject',
        object_type='graph_candidate', object_id=candidate.pk,
        details={'revision': candidate.revision, 'kind': candidate.kind,
                 'chunk_id': candidate.chunk.evidence_reference, 'policy_version': library.policy_version})
    return candidate


def serialize_candidate(user, candidate):
    guard_graph_governance(user)
    from documents.evidence_preview import preview_locator
    return {'id': candidate.pk, 'knowledge_base_id': candidate.knowledge_base_id,
        'kind': candidate.kind, 'payload': candidate.payload, 'evidence_quote': candidate.evidence_quote,
        'rationale': candidate.rationale, 'confidence': candidate.confidence,
        'version_id': candidate.chunk.version_id, 'chunk_id': candidate.chunk.evidence_reference,
        'parse_artifact_id': candidate.parse_artifact_id, 'locator': preview_locator(candidate.chunk),
        'source_sha256': candidate.source_sha256, 'evidence_sha256': candidate.evidence_sha256,
        'policy_version': candidate.policy_version, 'status': candidate.status, 'revision': candidate.revision,
        'submitted_by_id': candidate.submitted_by_id, 'reviewed_by_id': candidate.reviewed_by_id,
        'review_notes': candidate.review_notes, 'created_entity_id': candidate.created_entity_id,
        'created_alias_id': candidate.created_alias_id, 'created_relation_id': candidate.created_relation_id,
        'can_review': candidate.status in {'candidate', 'pending'} and candidate.submitted_by_id != user.pk
            and visible_to(user, 'review').filter(pk=candidate.knowledge_base_id).exists()}
