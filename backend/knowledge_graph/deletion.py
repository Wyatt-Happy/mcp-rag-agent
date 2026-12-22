"""清除原来源派生正文、撤销关联合并；稳定ID/哈希和旧审计保留。"""
from django.db import transaction
import hashlib
import json
from django.db.models import F, Q
from django.db.models.functions import Greatest
from django.utils import timezone
from documents.models import DocumentVersion
from knowledge_bases.models import KnowledgeBase
from .models import (Alias, Entity, EntityMerge, GraphBatchReceipt, GraphExtraction, GraphRetirement,
                     GraphCandidate, RelationEvidence)
from .window import PAUSE_REASONS


def stop_document_extractions(document):
    """Called under the workspace document lock. Keep published and audit history intact."""
    if not transaction.get_connection().in_atomic_block or not document.globally_blocked:
        raise ValueError('Graph cancellation requires a blocked document in the current transaction')
    _stop_runs(GraphExtraction.objects.filter(version__document=document),
               'source_deleted' if document.workspace_deleted_at else 'source_changed')


def _stop_runs(runs, reason):
    # A temporary block must not consume a retry. An operator cancellation stays permanent.
    runs.filter(status=GraphExtraction.Status.RUNNING).update(
        status=GraphExtraction.Status.FAILED, finished_at=timezone.now(), error=reason,
        attempts=Greatest(F('attempts') - 1, 0))
    runs.filter(status=GraphExtraction.Status.FAILED, error__in=PAUSE_REASONS).update(error=reason)
    GraphBatchReceipt.objects.filter(extraction__in=runs).delete()


def retire_version_graph(version_id, actor):
    if not transaction.get_connection().in_atomic_block:
        raise ValueError('Graph retirement requires a transaction')
    version = DocumentVersion.objects.select_related('document').get(pk=version_id)
    if version.status != 'withdrawn' or not hasattr(version, 'deletion_request'):
        raise ValueError('Source has not been withdrawn for deletion')
    library_id = version.document.knowledge_base_id
    KnowledgeBase.objects.select_for_update().get(pk=library_id)
    _stop_runs(GraphExtraction.objects.filter(version_id=version_id), 'source_deleted')
    candidates = list(GraphCandidate.objects.select_for_update().filter(chunk__version_id=version_id).order_by('pk'))
    aliases = list(Alias.objects.select_for_update().filter(source_version_id=version_id).order_by('pk'))
    relations = list(RelationEvidence.objects.select_for_update().filter(source_version_id=version_id).order_by('pk'))
    entity_ids = {row.created_entity_id for row in candidates if row.created_entity_id is not None}
    entities = list(Entity.objects.select_for_update().filter(pk__in=entity_ids).order_by('pk'))
    merges = list(EntityMerge.objects.select_for_update().filter(
        Q(evidence__source_version_id=version_id) | Q(source_id__in=entity_ids) | Q(target_id__in=entity_ids)).order_by('pk'))
    if (any(row.knowledge_base_id != library_id for row in candidates + entities)
            or any(row.entity.knowledge_base_id != library_id for row in aliases)
            or any(row.subject.knowledge_base_id != library_id or row.object.knowledge_base_id != library_id for row in relations)
            or any(row.source.knowledge_base_id != library_id or row.target.knowledge_base_id != library_id for row in merges)
            or any(row.created_alias_id is not None and row.created_alias_id not in {item.pk for item in aliases}
                   or row.created_relation_id is not None and row.created_relation_id not in {item.pk for item in relations}
                   for row in candidates)):
        raise ValueError('Graph asset scope is inconsistent')
    if any(row.parse_artifact_id != row.chunk.parse_artifact_id
           or row.parse_artifact.task.version_id != version_id
           or row.source_sha256 != version.sha256
           or row.parse_artifact.source_sha256 != version.sha256
           or row.created_entity_id is not None and row.kind != 'entity'
           or row.created_alias_id is not None and row.kind != 'alias'
           or row.created_relation_id is not None and row.kind != 'relation'
           for row in candidates):
        raise ValueError('Graph source lineage is inconsistent')
    now = timezone.now()
    needs_audit = any(row.content_retired_at is None for row in candidates + aliases + relations + entities + merges)
    for merge in merges:
        source = Entity.objects.select_for_update().get(pk=merge.source_id)
        if merge.status == 'confirmed' and source.redirect_to_id not in {None, merge.target_id}:
            raise ValueError('Graph redirect is inconsistent')
        if source.redirect_to_id == merge.target_id:
            source.redirect_to_id = None
            source.save(update_fields=['redirect_to'])
        merge.content_retired_at = merge.content_retired_at or now
        if merge.status == 'confirmed':
            merge.status, merge.revoked_by, merge.revoked_at = 'revoked', actor, now
        merge.save(update_fields=['content_retired_at', 'status', 'revoked_by', 'revoked_at'])
    for entity in entities:
        entity.content_retired_at = entity.content_retired_at or now
        entity.canonical_name, entity.canonical_identifier, entity.context_snapshot = '', '', ''
        entity.redirect_to_id = None
        entity.save(update_fields=['content_retired_at', 'canonical_name', 'canonical_identifier',
                                   'context_snapshot', 'redirect_to'])
    for alias in aliases:
        alias.content_retired_at = alias.content_retired_at or now
        alias.name, alias.locator = '', {}
        alias.save(update_fields=['content_retired_at', 'name', 'locator'])
    for relation in relations:
        relation.content_retired_at = relation.content_retired_at or now
        relation.locator = {}
        relation.save(update_fields=['content_retired_at', 'locator'])
    for candidate in candidates:
        candidate.content_retired_at = candidate.content_retired_at or now
        candidate.payload, candidate.evidence_quote, candidate.evidence_text = {}, '', ''
        candidate.rationale, candidate.review_notes = '', ''
        candidate.source_locator, candidate.source_spans, candidate.table_snapshot = {}, [], {}
        candidate.save(update_fields=['content_retired_at', 'payload', 'evidence_quote', 'evidence_text',
                                      'rationale', 'review_notes', 'source_locator', 'source_spans', 'table_snapshot'])
    if needs_audit:
        approval = version.deletion_request
        details = {'deletion_id': approval.pk, 'version_id': version_id, 'policy_version': approval.policy_version,
                   'approval_revision': approval.requested_revision, 'identity_revision': approval.identity_revision,
                   'candidate_ids': [row.pk for row in candidates], 'entity_ids': sorted(entity_ids),
                   'alias_ids': [row.pk for row in aliases], 'relation_ids': [row.pk for row in relations],
                   'merge_ids': [row.pk for row in merges]}
        fingerprint = hashlib.sha256(json.dumps(details, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        if not GraphRetirement.objects.filter(version=version, asset_fingerprint=fingerprint).exists():
            GraphRetirement.objects.create(version=version, deletion=approval, actor=actor,
                                           asset_fingerprint=fingerprint, details=details)


def version_assets_pending(version_id):
    return (GraphBatchReceipt.objects.filter(extraction__version_id=version_id).exists()
            or Alias.objects.filter(source_version_id=version_id, content_retired_at__isnull=True).exists()
            or RelationEvidence.objects.filter(source_version_id=version_id, content_retired_at__isnull=True).exists()
            or GraphCandidate.objects.filter(chunk__version_id=version_id, content_retired_at__isnull=True).exists()
            or Entity.objects.filter(candidate_origin__chunk__version_id=version_id, content_retired_at__isnull=True).exists()
            or EntityMerge.objects.filter(evidence__source_version_id=version_id, content_retired_at__isnull=True).exists())
