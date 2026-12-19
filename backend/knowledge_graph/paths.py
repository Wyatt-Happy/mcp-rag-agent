"""Arrange two already ranked originals together. Edges are never answer evidence."""
from collections import defaultdict

from django.db.models import F, Q
from django.utils import timezone

from .candidates import facts_with_current_source
from .expansion import _mentioned
from .models import Alias, RelationEvidence, ReviewStatus
from .proofs import chunk_key, verify_page
from .publication import _locator


def _verified(query, *related):
    # An incomplete shortlist cannot rule out competing endpoints. Preserve
    # the unmodified reranking in that case, without scanning the library.
    rows = list(query.select_related('extraction', *related).order_by('pk')[:513])
    return list(verify_page(rows)) if len(rows) <= 512 else []


def _bridge(left, right, first, second):
    if left.extraction_id == right.extraction_id:
        return True
    if left.source_version_id == right.source_version_id:
        return False
    # Generated identifiers are scoped to one version. Only an explicitly
    # provisioned non-display identifier, present in both originals, can bridge.
    entity = left.object
    key = entity.canonical_identifier.strip()
    return (bool(key) and key.casefold() != entity.canonical_name.strip().casefold()
            and not key.startswith(('equipment:v1:', 'clause:v1:'))
            and all(_mentioned(key, row.text) for row in (first, second)))


def order_originals(rows, query, kb_ids, *, versions, version_ids):
    """Retain the first hit and promote at most one unambiguous continuation."""
    window = rows[:100]
    authorized = {row.version_id for row in window}
    if version_ids is not None:
        authorized.intersection_update(version_ids)
    if versions is not None:
        authorized.intersection_update(versions.filter(pk__in=authorized).values_list('pk', flat=True))
    first = window[0]
    if first.version_id not in authorized:
        return rows
    selected = {row.pk: row for row in window if row.version_id in authorized}
    filters = dict(status=ReviewStatus.CONFIRMED, source_version_id__in=authorized,
                   extraction__isnull=False, source_version__document__knowledge_base_id__in=kb_ids)
    today = timezone.localdate()
    edges = facts_with_current_source(RelationEvidence.objects).filter(
        Q(valid_from__isnull=True) | Q(valid_from__lte=today),
        Q(valid_to__isnull=True) | Q(valid_to__gte=today),
        subject__knowledge_base_id=F('source_version__document__knowledge_base_id'),
        object__knowledge_base_id=F('subject__knowledge_base_id'),
        subject__redirect_to__isnull=True, object__redirect_to__isnull=True,
        locator__chunk_id__in=[row.evidence_reference for row in selected.values()], **filters,
    ).exclude(predicate__in=['unknown', 'same_as'])
    verified = []
    for edge in _verified(edges, 'subject', 'object'):
        row = selected.get(chunk_key(edge))
        if (row is not None and row.version_id == edge.source_version_id and row.parse_artifact_id == edge.extraction.parse_artifact_id
                and edge.locator == _locator(row)):
            verified.append((edge, row))
    if len(verified) < 2 or not any(row is first for _, row in verified):
        return rows

    ids = {pk for edge, _ in verified for pk in (edge.subject_id, edge.object_id)}
    aliases = facts_with_current_source(Alias.objects).filter(entity_id__in=ids,
        entity__knowledge_base_id=F('source_version__document__knowledge_base_id'), **filters)
    names = defaultdict(set)
    for label in _verified(aliases, 'entity'):
        names[label.extraction_id, label.entity_id].add(label.name)
    valid = [(edge, row) for edge, row in verified
             if all(names.get((edge.extraction_id, endpoint)) for endpoint in (edge.subject_id, edge.object_id))]
    roots = [(edge, row) for edge, row in valid if row is first
             and any(_mentioned(n, query) and _mentioned(n, row.text) for n in names[edge.extraction_id, edge.subject_id])]
    if len(roots) != 1:
        return rows
    left, _ = roots[0]
    continuations = [row for right, row in valid if row is not first and left.object_id == right.subject_id
                     and right.object_id not in (left.subject_id, left.object_id)
                     and _bridge(left, right, first, row)]
    if len(continuations) != 1 or continuations[0] is rows[1]:
        return rows
    other, = continuations
    return [first, other, *(row for row in rows[1:] if row is not other)]
