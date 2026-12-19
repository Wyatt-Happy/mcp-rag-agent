"""Write one complete pass in source order, under the library's existing mutation lock."""
import hashlib
import json
import math
from collections import defaultdict

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from knowledge_bases.models import KnowledgeBase
from .clause_identity import clause_identifier
from .frequency import frequent_names as _frequent_names, normalize
from .models import Alias, Entity, GraphExtraction, RelationEvidence, ReviewStatus
from .name_index import name_key

GENERIC_SHARE = 0.15
GENERIC_MIN_CHUNKS = 5
BULK_SIZE = 400


def _locator(chunk):
    return {**chunk.locator, 'chunk_id': chunk.evidence_reference, 'parse_artifact_id': chunk.parse_artifact_id,
            'evidence_sha256': hashlib.sha256(chunk.text.encode()).hexdigest()}


def _scoped_mentions(entities, version_id):
    """Keep distinct, source-backed label sets separate even inside one document.

    Names may arrive in either order. A shared label cannot join two different
    sets. An unqualified mention of that label is local to its own snippet.
    """
    mentions, labels = [], defaultdict(set)
    for item in entities:
        name = normalize(item['name'])
        alts = [(alias, normalize(alias)) for alias in item['aliases']]
        identity = ()
        if item['type'] == 'equipment':
            identity = tuple(sorted({name, *(alt for _, alt in alts)}))
            if len(identity) > 1:
                for word in identity:
                    labels[word].add(identity)
        mentions.append((item, name, alts, identity))
    ambiguous = {label for label, values in labels.items() if len(values) > 1}
    for item, name, alts, identity in mentions:
        scope = ''
        if item['type'] == 'clause':
            scope = clause_identifier(version_id, item['name'], item['chunk'].section_path)
        elif identity:
            scope = f'equipment:v1:{version_id}'
            if ambiguous.intersection(identity):
                key = identity if len(identity) > 1 else (name, item['chunk'].pk)
                scope += ':' + hashlib.sha256(json.dumps(key).encode()).hexdigest()
            elif len(identity) == 1 and name in labels:
                # A unique code-only mention belongs to the same scoped asset.
                group, = labels[name]
                if ambiguous.intersection(group):
                    scope += ':' + hashlib.sha256(json.dumps(group).encode()).hexdigest()
        yield item, name, alts, scope


def _shortlist(rows, digests, fields):
    # Old writers and pre-upgrade data have no key. Read such rows exactly
    # once. Keep batches below the parameter limit of either database.
    for start in range(0, len(digests), 500):
        matches = Q(lookup_digest__in=digests[start:start+500])
        if start == 0:
            matches |= Q(lookup_digest__isnull=True)
        yield from rows.filter(matches).values_list(*fields).iterator()


def _existing_names(library_id, version_id, wanted):
    """Prefer canonical names, then confirmed aliases in their original insertion order."""
    names, existing = {}, set()
    kinds = {kind for kind, _, _ in wanted}
    scopes = Q(entity_type__in=kinds - {'equipment', 'clause'})
    if 'clause' in kinds:
        scopes |= Q(entity_type='clause', canonical_identifier__startswith=f'clause:v1:{version_id}:')
    if 'equipment' in kinds:
        source = f'equipment:v1:{version_id}'
        scopes |= Q(entity_type='equipment', canonical_identifier=source)
        scopes |= Q(entity_type='equipment', canonical_identifier__startswith=source + ':')
    current = Entity.objects.filter(scopes, knowledge_base_id=library_id, content_retired_at__isnull=True,
                                    redirect_to__isnull=True).order_by('pk')
    digests = sorted({name_key(label) for _, label, _ in wanted if label})
    for pk, kind, identifier, name in _shortlist(current, digests, (
            'pk', 'entity_type', 'canonical_identifier', 'canonical_name')):
        key = (kind, normalize(name), identifier if kind in ('clause', 'equipment') else '')
        if key in wanted and (key not in names or pk < names[key].pk):
            names[key] = Entity(pk=pk, entity_type=kind, canonical_identifier=identifier)
    aliases = Alias.objects.filter(entity__in=current, content_retired_at__isnull=True).order_by('pk')
    canonical = set(names)
    first = {}
    for alias_id, pk, kind, identifier, name, source, status in _shortlist(aliases, digests, (
            'pk', 'entity_id', 'entity__entity_type', 'entity__canonical_identifier',
            'name', 'source_version_id', 'status')):
        if source == version_id:
            existing.add((pk, name))
        if status == ReviewStatus.CONFIRMED:
            key = (kind, normalize(name), identifier if kind in ('clause', 'equipment') else '')
            if key in wanted and key not in canonical and (key not in first or alias_id < first[key]):
                first[key] = alias_id
                names[key] = Entity(pk=pk, entity_type=kind, canonical_identifier=identifier)
    return names, existing


@transaction.atomic
def publish_facts(record, version, chunks, entities, relations):
    """One library writer at a time. An integrity error rolls back retirement and all new facts."""
    library_id = version.document.knowledge_base_id
    KnowledgeBase.objects.select_for_update().only('pk').get(pk=library_id)
    now = timezone.now()
    older = GraphExtraction.objects.filter(version=version, status=GraphExtraction.Status.SUCCEEDED).exclude(pk=record.pk)
    for model in (Alias, RelationEvidence):
        model.objects.filter(extraction__in=older, content_retired_at__isnull=True).update(content_retired_at=now)
    older.update(status=GraphExtraction.Status.SUPERSEDED)
    if not entities:
        return {'entity': 0, 'alias': 0, 'relation': 0}

    mentions = list(_scoped_mentions(entities, version.pk))
    wanted = {(item['type'], label, scope) for item, name, alts, scope in mentions
              for label in (name, *(alt for _, alt in alts))}
    known, existing = _existing_names(library_id, version.pk, wanted)
    new_entities, aliases = [], []
    by_name, local, locators = defaultdict(dict), defaultdict(dict), {}
    threshold = max(GENERIC_MIN_CHUNKS, math.floor(GENERIC_SHARE * len(chunks)) + 1)
    # Equipment aliases are literal identifiers checked against the snippet at
    # extraction time. An often repeated display name must not erase them.
    generic = _frequent_names({name for item, name, alts, _ in mentions
                               if alts and item['type'] != 'equipment'}, chunks, threshold)

    def locator(chunk):
        if chunk.pk not in locators:
            locators[chunk.pk] = _locator(chunk)
        return locators[chunk.pk]

    for item, normalized, alternatives, scope in mentions:
        kind, name, chunk = item['type'], item['name'], item['chunk']
        key = kind, normalized, scope
        entity = known.get(key)
        if entity is None and kind != 'clause':
            matches = [known[kind, alt, scope] for _, alt in alternatives if (kind, alt, scope) in known]
            if len({other.pk or id(other) for other in matches}) == 1:
                entity = matches[0]
        if entity is None:
            entity = Entity(knowledge_base_id=library_id, entity_type=kind, canonical_name=name,
                            canonical_identifier=scope)
            new_entities.append(entity)
        known.setdefault(key, entity)
        aliases.append((entity, name, chunk))
        if kind == 'equipment' or normalized not in generic:
            for alias, alt in alternatives:
                if alt != normalized:
                    known.setdefault((kind, alt, scope), entity)
                    aliases.append((entity, alias, chunk))
        by_name[normalized][id(entity)] = entity
        local[normalized, chunk.pk][id(entity)] = entity

    Entity.objects.bulk_create(new_entities, batch_size=BULK_SIZE)
    new_aliases = []
    for entity, name, chunk in aliases:
        if (entity.pk, name) not in existing:
            existing.add((entity.pk, name))
            new_aliases.append(Alias(entity=entity, name=name, source_version=version, locator=locator(chunk),
                                     status=ReviewStatus.CONFIRMED, reviewed_at=now, extraction=record))
    Alias.objects.bulk_create(new_aliases, batch_size=BULK_SIZE)

    def endpoint(name, chunk):
        word = normalize(name)
        matches = local.get((word, chunk.pk)) or by_name.get(word, {})
        distinct = {e.pk: e for e in matches.values() if e.entity_type != 'clause'
                    or e.canonical_identifier == clause_identifier(version.pk, name, chunk.section_path)}
        return next(iter(distinct.values())) if len(distinct) == 1 else None

    seen, edges = set(), []
    for item in relations:
        chunk = item['chunk']
        subject, target = endpoint(item['subject'], chunk), endpoint(item['object'], chunk)
        if subject is None or target is None or subject.pk == target.pk:
            continue
        triple = subject.pk, item['predicate'], target.pk
        if triple not in seen:
            seen.add(triple)
            edges.append(RelationEvidence(subject=subject, predicate=item['predicate'], object=target,
                source_version=version, locator=locator(chunk), status=ReviewStatus.CONFIRMED,
                reviewed_at=now, extraction=record))
    RelationEvidence.objects.bulk_create(edges, batch_size=BULK_SIZE)
    return {'entity': len(new_entities), 'alias': len(new_aliases), 'relation': len(edges)}
