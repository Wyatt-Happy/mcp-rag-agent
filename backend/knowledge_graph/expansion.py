"""Authorized lexical hints. A graph hint is never a substitute for a source grant."""
import re
from itertools import islice

from django.db.models import F, Q, Value
from django.db.models.functions import Lower, StrIndex

from .candidates import facts_with_current_source
from .models import Alias, RelationEvidence, ReviewStatus
from .name_index import compact_name, lookup_prefix, search_prefixes
from .proofs import verified_facts, verify_page
from .publication import normalize

_LIMIT = 200
_PAGE = 512


def _contains(field, query):
    # SQL narrows by literal occurrence. Word boundaries stay identical for
    # interactive and automated calls. No user input is part of the SQL.
    return StrIndex(Lower(Value(''.join(query.split()))), compact_name(field))


def _filter_names(rows, query, *, prefixes=None):
    if prefixes is None:
        prefixes = search_prefixes(''.join(query.split()).lower())
    if prefixes:
        rows = rows.alias(name_prefix=lookup_prefix('name')).filter(name_prefix__in=prefixes)
    return rows.alias(name_at=_contains('name', query)).filter(name_at__gt=0)


def _mentioned(name, query):
    pattern = r'\s+'.join(map(re.escape, name.split()))
    return bool(pattern and re.search(r'(?<![A-Za-z0-9])' + pattern + r'(?![A-Za-z0-9])', query, re.I))


def _matching_names(query, aliases, kb_ids, version_ids, canonical):
    """Cheap preselection, then authorize every match. Page past invalid or withdrawn rows."""
    candidates = Alias.objects.filter(status=ReviewStatus.CONFIRMED, content_retired_at__isnull=True)
    if version_ids is not None:
        candidates = candidates.filter(source_version_id__in=version_ids)
    else:
        candidates = candidates.filter(entity__knowledge_base_id__in=kb_ids)
    prefixes = () if canonical else search_prefixes(''.join(query.split()).lower())
    if canonical:
        candidates = candidates.alias(name_at=_contains('name', query),
                                      canonical_at=_contains('entity__canonical_name', query)).filter(
            Q(name_at__gt=0) | Q(canonical_at__gt=0))
    else:
        candidates = _filter_names(candidates, query, prefixes=prefixes)
    manual, generated = {}, {}
    last = 0
    prefix = None
    while True:
        if prefixes:
            page = candidates
            if prefix is not None:
                page = page.filter(Q(name_prefix__gt=prefix) | Q(name_prefix=prefix, pk__gt=last))
            keys = list(page.annotate(prefix=F('name_prefix')).order_by('prefix', 'pk')
                        .values_list('prefix', 'pk')[:_PAGE])
            ids = [pk for _, pk in keys]
            if keys:
                prefix, last = keys[-1]
        else:
            ids = list(candidates.filter(pk__gt=last).order_by('pk').values_list('pk', flat=True)[:_PAGE])
            if ids:
                last = ids[-1]
        if not ids:
            break
        for alias in verify_page(aliases.filter(pk__in=ids)):
            if _mentioned(alias.name, query):
                if alias.extraction_id is not None:
                    key = normalize(alias.name)
                    prior = generated.setdefault(key, alias)
                    if prior and (prior.entity_id, prior.source_version_id) != (alias.entity_id, alias.source_version_id):
                        generated[key] = None
                    continue
            elif alias.extraction_id is not None or not canonical or not _mentioned(alias.entity.canonical_name, query):
                continue
            manual.setdefault(alias.entity_id, alias)
            if len(manual) == _LIMIT:
                return list(manual.values())
        if len(ids) < _PAGE:
            break
    # A shared display name cannot disambiguate two pieces of equipment. A
    # unique identifier in the same question can still select its own version.
    return [*manual.values(), *(a for a in generated.values() if a)][:_LIMIT]


def expand(query, kb_ids, *, versions, version_ids):
    aliases = facts_with_current_source(Alias.objects).filter(
        entity__knowledge_base_id__in=kb_ids, status=ReviewStatus.CONFIRMED,
        source_version__status='searchable', source_version__deletion_request__isnull=True,
        source_version__document__knowledge_base_id=F('entity__knowledge_base_id'),
    ).exclude(locator={}).select_related('entity', 'extraction').order_by('pk')
    edges = facts_with_current_source(RelationEvidence.objects).filter(
        status=ReviewStatus.CONFIRMED, source_version__document__knowledge_base_id__in=kb_ids,
        source_version__status='searchable',
        subject__knowledge_base_id=F('source_version__document__knowledge_base_id'),
        object__knowledge_base_id=F('source_version__document__knowledge_base_id'),
    ).exclude(locator={}).exclude(predicate='unknown').select_related('extraction', 'subject', 'object').order_by('pk')
    if version_ids is not None:
        aliases = aliases.filter(source_version_id__in=version_ids)
        edges = edges.filter(source_version_id__in=version_ids)
    if versions is not None:
        aliases = aliases.filter(source_version__in=versions)
        edges = edges.filter(source_version__in=versions)
    matched = _matching_names(query, aliases, kb_ids, version_ids, versions is None)
    if not matched:
        return [query]
    roots = {item.entity_id for item in matched}
    pairs = {(item.entity_id, item.source_version_id) for item in matched}
    related = {item.entity_id for item in matched if item.extraction_id is None}
    permitted = set(pairs)
    neighbours = edges.filter(Q(subject_id__in=roots) | Q(object_id__in=roots))
    count = 0
    for edge in verified_facts(neighbours):
        endpoints = {(pk, edge.source_version_id) for pk in (edge.subject_id, edge.object_id)}
        if edge.extraction_id is None and (edge.subject_id in related or edge.object_id in related):
            related.update((edge.subject_id, edge.object_id))
            permitted.update(endpoints)
        elif endpoints & pairs:
            permitted.update(endpoints)
        else:
            continue
        count += 1
        if count >= _LIMIT:
            break
    # A neighbour without its own independently authorized name supplies no new term.
    terms = [query]
    selected = aliases.filter(entity_id__in=related | {pk for pk, _ in permitted})
    proofs = list(islice((row for row in verified_facts(selected) if (row.extraction_id is None and row.entity_id in related)
                          or (row.entity_id, row.source_version_id) in permitted), _LIMIT))
    selected_ids = {item.pk for item in proofs}
    late = [hit for hit in matched if hit.pk not in selected_ids]
    # Keep the proven target itself even when an entity has hundreds of aliases.
    for alias in (late + proofs)[:_LIMIT]:
        terms.append(alias.name)
        if versions is None and alias.extraction_id is None:
            terms.append(alias.entity.canonical_name)
    return list(dict.fromkeys(terms))
