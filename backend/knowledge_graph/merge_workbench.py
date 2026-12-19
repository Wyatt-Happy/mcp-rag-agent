"""Bounded, authorized same-entity evidence for manual merge decisions."""
from django.db.models import OuterRef, Subquery
from knowledge_bases.services import visible_to
from .candidates import facts_with_current_source, guard_graph_governance
from .models import Entity, EntityMerge, RelationEvidence


def merge_options(user, library_id, offset=0):
    guard_graph_governance(user)
    from documents.evidence_preview import graph_preview_locator
    if (type(library_id) is not int or not 0 < library_id < 2**63
            or type(offset) is not int or not 0 <= offset <= 100000):
        raise ValueError('Invalid merge query')
    if not visible_to(user).filter(pk=library_id).exists():
        raise PermissionError('Not found')
    entities = facts_with_current_source(Entity.objects).filter(knowledge_base_id=library_id)
    query = facts_with_current_source(RelationEvidence.objects).filter(
        predicate='same_as', status='confirmed', subject__in=entities, object__in=entities,
        source_version__status='searchable', source_version__document__knowledge_base_id=library_id,
    ).exclude(locator={}).exclude(locator=[])
    latest = EntityMerge.objects.filter(evidence_id=OuterRef('pk'),
        source_id=OuterRef('subject_id'), target_id=OuterRef('object_id'),
        content_retired_at__isnull=True).order_by('-pk')
    query = query.annotate(merge_id=Subquery(latest.values('pk')[:1]),
                           merge_status=Subquery(latest.values('status')[:1]))
    evidence = list(query.select_related('subject', 'object', 'source_version__document')
                    .order_by('pk')[offset:offset + 21])
    can_review = visible_to(user, 'review').filter(pk=library_id).exists()
    incoming = set(EntityMerge.objects.filter(status='confirmed',
        target_id__in=[item.subject_id for item in evidence]).values_list('target_id', flat=True))
    rows = [{
        'id': item.pk,
        'source': {'id': item.subject_id, 'name': item.subject.canonical_name, 'type': item.subject.entity_type},
        'target': {'id': item.object_id, 'name': item.object.canonical_name, 'type': item.object.entity_type},
        'evidence': {'version_id': item.source_version_id, 'document_name': item.source_version.document.name,
                     'version': item.source_version.version, 'locator': graph_preview_locator(item.source_version, item.locator)},
        'merge_id': item.merge_id, 'merge_status': item.merge_status or 'unmerged',
        'can_merge': bool(can_review and item.subject_id != item.object_id
            and item.subject.entity_type == item.object.entity_type
            and not item.subject.redirect_to_id and not item.object.redirect_to_id
            and item.subject_id not in incoming and item.merge_status != 'confirmed'),
        'can_revoke': bool(can_review and item.merge_status == 'confirmed'),
    } for item in evidence[:20] if isinstance(item.locator, dict) and item.locator]
    # Recheck both authorization and source truth after assembling the page.
    current = set(query.filter(pk__in=[row['id'] for row in rows]).values_list('pk', flat=True))
    if not visible_to(user).filter(pk=library_id).exists():
        raise PermissionError('Not found')
    if not visible_to(user, 'review').filter(pk=library_id).exists():
        for row in rows:
            row['can_merge'] = row['can_revoke'] = False
    return {'results': [row for row in rows if row['id'] in current], 'has_next': len(evidence) > 20}
