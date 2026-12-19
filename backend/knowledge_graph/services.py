import hashlib
import json
from itertools import islice

from django.conf import settings
from django.db import connection, models
from django.db import transaction
from django.contrib.auth import get_user_model
from django.utils import timezone
from redis.exceptions import RedisError

from documents.models import DocumentVersion
from knowledge_bases.services import visible_to
from knowledge_bases.models import KnowledgeBase
from .candidates import facts_with_current_source, guard_graph_governance
from .clause_identity import same_clause_scope
from .proofs import directory_page, first_names, verified_facts

from .models import (
    Alias,
    Entity,
    EntityMerge,
    GraphAuditEvent,
    RelationEvidence,
    ReviewStatus,
)


EMPTY_GRAPH = {'nodes': [], 'edges': []}
MAX_GRAPH_NODES = 100
MAX_GRAPH_EDGES = 200
MAX_GRAPH_ALIASES = 200
WORKSPACE_ENTITY_TYPES = ('project', 'pipeline', 'station', 'equipment', 'term', 'standard', 'clause')


def _workspace_aliases(user, purpose='browse'):
    from documents.workspace import visible_file_versions
    functions = {'sqlite': 'json_type', 'postgresql': 'jsonb_typeof'}
    function = functions.get(connection.vendor)
    if function is None:
        return Alias.objects.none()
    return facts_with_current_source(Alias.objects).filter(
        status=ReviewStatus.CONFIRMED,
        source_version__in=visible_file_versions(user, purpose=purpose),
        source_version__status=DocumentVersion.Status.SEARCHABLE,
        source_version__document__knowledge_base_id=models.F('entity__knowledge_base_id'),
        entity__entity_type__in=WORKSPACE_ENTITY_TYPES,
    ).alias(_locator_type=models.Func('locator', function=function,
                                      output_field=models.CharField())).filter(
        _locator_type='object').exclude(locator={})


def _workspace_entities(user, name=''):
    if not isinstance(name, str) or (name.strip() and len(name) > 255):
        return Entity.objects.none()
    aliases = _workspace_aliases(user).filter(entity_id=models.OuterRef('pk'))
    query = facts_with_current_source(Entity.objects).filter(
        entity_type__in=WORKSPACE_ENTITY_TYPES).filter(models.Exists(aliases))
    if name.strip():
        query = query.filter(models.Exists(aliases.filter(name__icontains=name.strip())))
    return query.annotate(
        workspace_name_id=models.Subquery(aliases.order_by('pk').values('pk')[:1]),
        workspace_name=models.Subquery(aliases.order_by('pk').values('name')[:1]),
    ).only('pk', 'entity_type', 'knowledge_base_id').order_by('pk')


def workspace_directory(user, selected, name):
    """The input is the bounded list of selected entity ids, never a grant."""
    return directory_page(_workspace_entities(user, name).filter(pk__in=selected),
                          _workspace_aliases(user), name)


def _workspace_graph_facts(user, entity_id, hops, knowledge_base_id, predicates):
    """Apply file and name proofs in SQL before each bounded graph read."""
    from documents.workspace import visible_file_versions
    entities = _workspace_entities(user)
    root = entities.filter(pk=entity_id).first()
    if root is None or (knowledge_base_id is not None
                        and root.knowledge_base_id != knowledge_base_id):
        return {}, {}, {}, False
    entities = entities.filter(knowledge_base_id=root.knowledge_base_id)
    # A scalar PK lookup keeps each endpoint's proof correlated to this edge.
    # Two IN subqueries let PostgreSQL flatten both full permission graphs
    # into a nested loop over unrelated entities before applying the limit.
    def endpoint(field):
        return models.Subquery(entities.filter(pk=models.OuterRef(field)).order_by().values('pk')[:1])

    function = {'sqlite': 'json_type', 'postgresql': 'jsonb_typeof'}.get(connection.vendor)
    edges = facts_with_current_source(RelationEvidence.objects).filter(
        status=ReviewStatus.CONFIRMED, predicate__in=predicates,
        source_version__in=visible_file_versions(user, purpose='browse'),
        source_version__status=DocumentVersion.Status.SEARCHABLE,
        source_version__document__knowledge_base_id=root.knowledge_base_id,
        subject_id=endpoint('subject_id'), object_id=endpoint('object_id'),
    ).alias(_locator_type=models.Func('locator', function=function,
                                      output_field=models.CharField())).filter(
        _locator_type='object').exclude(locator={})
    seen, frontier, found_edges = {root.pk}, {root.pk}, {}
    truncated = False
    for _ in range(hops):
        remaining = MAX_GRAPH_EDGES - len(found_edges)
        candidates = edges.filter(models.Q(subject_id__in=frontier) | models.Q(object_id__in=frontier))
        candidates = candidates.exclude(pk__in=found_edges).select_related('source_version__document')
        page = list(islice(verified_facts(candidates, page_size=remaining + 1), remaining + 1))
        truncated |= len(page) > remaining
        next_frontier = set()
        for edge in page[:remaining]:
            endpoints = {edge.subject_id, edge.object_id}
            if len(seen | endpoints) > MAX_GRAPH_NODES:
                truncated = True
                continue
            found_edges[edge.pk] = edge
            next_frontier |= endpoints - seen
            seen |= endpoints
        frontier = next_frontier
        if not frontier:
            break
    nodes = {node.pk: node for node in entities.filter(pk__in=seen)}
    # Reserve the minimum-PK name proof for every node before filling extras.
    aliases = _workspace_aliases(user).filter(entity_id__in=nodes).select_related('source_version__document')
    current = first_names(aliases, nodes)
    nodes = {pk: node for pk, node in nodes.items() if pk in current}
    for pk, node in nodes.items():
        node.workspace_name_id = current[pk].pk
    names = list(current.values())
    remaining = MAX_GRAPH_ALIASES - len(names)
    extra = list(islice(verified_facts(aliases.exclude(pk__in=[a.pk for a in names]),
                                      page_size=remaining + 1), remaining + 1))
    truncated |= len(extra) > remaining
    return nodes, found_edges, {alias.pk: alias for alias in names + extra[:remaining]}, truncated


def _workspace_subgraph(user, entity_id, hops, knowledge_base_id, predicates):
    nodes, edges, aliases, _ = _workspace_graph_facts(
        user, entity_id, hops, knowledge_base_id, predicates)
    if entity_id not in nodes:
        return EMPTY_GRAPH
    alias_rows, edge_rows = _project_graph(aliases.values(), edges.values(), include_dates=True)
    # Preview binding can perform reads. Re-read actual facts and all browse
    # sources afterwards; a different lawful file cannot validate an old row.
    current_nodes, current_edges, current_aliases, truncated = _workspace_graph_facts(
        user, entity_id, hops, knowledge_base_id, predicates)
    aliases = {pk: alias for pk, alias in aliases.items() if pk in current_aliases
               and _alias_binding(alias) == _alias_binding(current_aliases[pk])}
    nodes = {pk: node for pk, node in nodes.items() if pk in current_nodes
             and node.entity_type == current_nodes[pk].entity_type
             and node.knowledge_base_id == current_nodes[pk].knowledge_base_id
             and current_nodes[pk].workspace_name_id in aliases}
    if entity_id not in nodes:
        return EMPTY_GRAPH
    rows = [edge_rows[pk] for pk, edge in edges.items() if pk in current_edges
            and edge.subject_id in nodes and edge.object_id in nodes
            and _edge_binding(edge) == _edge_binding(current_edges[pk])]
    reachable = {entity_id}
    for _ in range(hops):
        reachable |= {endpoint for edge in rows
                      if edge['subject_id'] in reachable or edge['object_id'] in reachable
                      for endpoint in (edge['subject_id'], edge['object_id'])}
    return {
        'nodes': [{'id': pk, 'type': node.entity_type,
                   'name': aliases[current_nodes[pk].workspace_name_id].name,
                   'redirect_to_id': None,
                   'aliases': [alias_rows[alias.pk] for alias in sorted(
                       aliases.values(), key=lambda item: item.pk) if alias.entity_id == pk]}
                  for pk, node in sorted(nodes.items()) if pk in reachable],
        'edges': sorted([row for row in rows if row['subject_id'] in reachable
                         and row['object_id'] in reachable], key=lambda row: row['id']),
        'truncated': truncated,
    }


def _personal_sources(user):
    """Cache hits and fresh projections share the same permission and evidence gates."""
    from documents.workspace import visible_file_versions
    aliases = _workspace_aliases(user, 'qa').filter(entity__redirect_to__isnull=True)
    function = {'sqlite': 'json_type', 'postgresql': 'jsonb_typeof'}.get(connection.vendor)
    edges = facts_with_current_source(RelationEvidence.objects).filter(
        status=ReviewStatus.CONFIRMED, source_version__in=visible_file_versions(user, purpose='qa'),
        source_version__status=DocumentVersion.Status.SEARCHABLE,
        subject__knowledge_base_id=models.F('source_version__document__knowledge_base_id'),
        object__knowledge_base_id=models.F('source_version__document__knowledge_base_id'),
    ).exclude(predicate=RelationEvidence.Predicate.UNKNOWN).alias(_locator_type=models.Func(
        'locator', function=function, output_field=models.CharField())).filter(
        _locator_type='object').exclude(locator={}).select_related('source_version__document')
    return aliases.select_related('source_version__document'), edges


def _personal_graph_facts(user):
    """The user's whole graph: every file they see, minus files they excluded or removed."""
    aliases, edges = _personal_sources(user)
    named = aliases.values('entity_id')
    limit = MAX_GRAPH_EDGES * 10
    candidates = edges.filter(subject_id__in=named, object_id__in=named)
    edges = list(islice(verified_facts(candidates, page_size=500), limit))
    degree = {}
    for edge in edges:
        for endpoint in (edge.subject_id, edge.object_id):
            degree[endpoint] = degree.get(endpoint, 0) + 1
    entity_ids = list(aliases.order_by().values_list('entity_id', flat=True).distinct())
    # Best-connected entities first; the canvas stays readable at the cap.
    ranked = sorted(entity_ids, key=lambda pk: (-degree.get(pk, 0), pk))
    names = {}
    for start in range(0, len(ranked), MAX_GRAPH_NODES + 1):
        batch = ranked[start:start + MAX_GRAPH_NODES + 1]
        found = first_names(aliases, batch)
        names.update({pk: found[pk] for pk in batch if pk in found})
        if len(names) > MAX_GRAPH_NODES:
            break
    truncated = len(names) > MAX_GRAPH_NODES
    names = dict(islice(names.items(), MAX_GRAPH_NODES))
    kept_edges = [edge for edge in edges if edge.subject_id in names and edge.object_id in names]
    truncated |= len(kept_edges) > MAX_GRAPH_EDGES
    room = MAX_GRAPH_ALIASES - len(names)
    other = aliases.filter(entity_id__in=names).exclude(pk__in=[a.pk for a in names.values()])
    extra = list(islice(verified_facts(other, page_size=room + 1), room + 1))
    truncated |= len(extra) > room
    types = {pk: row.entity.entity_type for pk, row in names.items()}
    return types, names, extra[:room], kept_edges[:MAX_GRAPH_EDGES], truncated


PERSONAL_GRAPH_CACHE_SECONDS = 60


def _personal_graph_stamp(user):
    """Everything the personal graph depends on, cheap to read: the user's visible files and
    the size/last change of the facts on them. Any change gives a new stamp."""
    from documents.workspace import visible_file_versions
    from ingestion.models import ContentChunk, ParseArtifact, ParseTask
    from .models import GraphExtraction
    versions = sorted(visible_file_versions(user, purpose='qa').values_list('pk', 'status', 'sha256'))
    ids = [row[0] for row in versions]
    facts = []
    for model in (Alias, RelationEvidence):
        facts.append(list(model.objects.filter(source_version_id__in=ids).aggregate(
            total=models.Count('pk'), top=models.Max('pk'), reviewed=models.Max('reviewed_at'),
            retired=models.Count('pk', filter=models.Q(content_retired_at__isnull=False)),
            confirmed=models.Count('pk', filter=models.Q(status=ReviewStatus.CONFIRMED))).values()))
        # Reprocessing can invalidate a fact without changing its row/version.
        facts.append(list(facts_with_current_source(model.objects).filter(
            source_version_id__in=ids, extraction__isnull=False).order_by('pk').values_list('pk', flat=True)))
    facts.append(list(Entity.objects.aggregate(top=models.Max('pk'),
        redirected=models.Count('pk', filter=models.Q(redirect_to__isnull=False))).values()))
    # Parse and graph generations can change while document/fact IDs stay put.
    facts.append(list(ParseTask.objects.filter(version_id__in=ids).order_by('pk').values_list(
        'pk', 'generation', 'status')))
    facts.append(list(ParseArtifact.objects.filter(task__version_id__in=ids).order_by('pk').values_list(
        'pk', 'quality_status', 'source_sha256', 'parser_version')))
    facts.append(list(ContentChunk.objects.filter(version_id__in=ids).values(
        'version_id', 'parse_artifact_id', 'is_current').annotate(
        total=models.Count('pk'), top=models.Max('pk')).order_by('version_id', 'parse_artifact_id', 'is_current')))
    facts.append(list(GraphExtraction.objects.filter(version_id__in=ids).order_by('pk').values_list(
        'pk', 'parse_artifact_id', 'status', 'attempts', 'finished_at')))
    return hashlib.sha256(json.dumps([user.pk, versions, facts], default=str).encode()).hexdigest()


def cached_personal_graph(user):
    """Reuses the last graph while the user's files and their graph facts are unchanged."""
    from django.core.cache import caches
    cache = caches['task_status']
    stamp = _personal_graph_stamp(user)
    key = f'personal-graph:v4:{user.pk}:{stamp}'
    try:
        graph = cache.get(key)
    except (RedisError, OSError):
        return personal_graph(user)
    if graph is not None:
        # A grant or parse generation may have changed during the cache read.
        if _graph_still_current(user, graph) and _personal_graph_stamp(user) == stamp:
            return graph
        return personal_graph(user)
    graph = personal_graph(user)
    if _personal_graph_stamp(user) == stamp:
        try:
            cache.set(key, graph, PERSONAL_GRAPH_CACHE_SECONDS)
        except (RedisError, OSError):
            pass
    return graph


def _project_graph(aliases, edges, *, include_dates=False):
    from documents.evidence_preview import graph_preview_locators
    rows = [*aliases, *edges]
    locators = graph_preview_locators((item.source_version, item.locator) for item in rows)
    names, relations = {}, {}
    for item, locator in zip(rows, locators, strict=True):
        evidence = {'version_id': item.source_version_id,
                    'document_id': item.source_version.document_id, 'locator': locator}
        if isinstance(item, Alias):
            names[item.pk] = {'id': item.pk, 'name': item.name, 'evidence': evidence}
            continue
        edge = {'id': item.pk, 'subject_id': item.subject_id, 'predicate': item.predicate,
                'object_id': item.object_id, 'evidence': evidence}
        if include_dates:
            edge.update(valid_from=item.valid_from.isoformat() if item.valid_from else None,
                        valid_to=item.valid_to.isoformat() if item.valid_to else None)
        relations[item.pk] = edge
    return names, relations


def _graph_still_current(user, graph):
    """Check the displayed proofs only. IDs can survive edits to names, predicates or chunks."""
    aliases, edges = _personal_sources(user)
    labels = {a['id']: a for node in graph['nodes'] for a in node['aliases']}
    owners = {a['id']: (node['id'], node['type']) for node in graph['nodes'] for a in node['aliases']}
    relations = {edge['id']: edge for edge in graph['edges']}
    current = list(verified_facts(aliases.filter(pk__in=labels)))
    if any((a.entity_id, a.entity.entity_type) != owners[a.pk] for a in current):
        return False
    return _project_graph(current, verified_facts(edges.filter(pk__in=relations))) == (labels, relations)


def personal_graph(user):
    types, names, extra, edges, truncated = _personal_graph_facts(user)
    aliases = list(names.values()) + extra
    alias_rows, edge_rows = _project_graph(aliases, edges)
    # Preview binding reads; keep only rows that are still current afterwards.
    now, current_edges = _personal_sources(user)
    current = {a.pk: a for a in verified_facts(now.filter(pk__in=alias_rows))}
    grouped = {}
    for a in aliases:
        row = current.get(a.pk)
        if row is not None and _alias_binding(a) == _alias_binding(row):
            grouped.setdefault(a.entity_id, []).append(alias_rows[a.pk])
    nodes = [{'id': pk, 'type': types[pk], 'name': entries[0]['name'], 'aliases': entries}
             for pk, entries in sorted(grouped.items())]
    visible = {node['id'] for node in nodes}
    prior = {e.pk: e for e in edges}
    rows = [edge_rows[e.pk] for e in verified_facts(current_edges.filter(pk__in=edge_rows))
            if e.subject_id in visible and e.object_id in visible
            and _edge_binding(e) == _edge_binding(prior[e.pk])]
    graph = {'nodes': nodes, 'edges': rows, 'truncated': truncated}
    graph['fingerprint'] = hashlib.sha256(json.dumps(graph, sort_keys=True).encode()).hexdigest()
    return graph


def _proof_binding(fact):
    return (fact.source_version_id, fact.source_version.document_id, fact.source_version.sha256,
            fact.source_version.document.knowledge_base_id, fact.extraction_id, fact.locator)


def _alias_binding(alias):
    return alias.entity_id, alias.entity.entity_type, alias.name, _proof_binding(alias)


def _edge_binding(edge):
    return edge.subject_id, edge.predicate, edge.object_id, edge.valid_from, edge.valid_to, _proof_binding(edge)


def _positive_int(value):
    return type(value) is int and value > 0


def _can_review(actor, knowledge_base_id):
    return visible_to(actor, 'review').filter(pk=knowledge_base_id).exists()


def _lock_graph_scope(actor, knowledge_base_id):
    subject = get_user_model().objects.select_for_update().filter(pk=getattr(actor, 'pk', None)).first()
    library = KnowledgeBase.objects.select_for_update().filter(pk=knowledge_base_id).first()
    if subject is None or not subject.is_active or library is None or not _can_review(actor, library.pk):
        raise PermissionError('Review not permitted')
    return library


def _valid_locator(locator):
    return isinstance(locator, dict) and bool(locator)


def _validate_source(source_version, knowledge_base_id, *, searchable_only=False):
    source_version = DocumentVersion.objects.select_for_update().select_related('document').get(pk=source_version.pk)
    if hasattr(source_version, 'deletion_request'):
        raise ValueError('Evidence source is not usable')
    if source_version.document.knowledge_base_id != knowledge_base_id:
        raise ValueError('Evidence scope mismatch')
    allowed = ({DocumentVersion.Status.SEARCHABLE} if searchable_only else
               {DocumentVersion.Status.REVIEW, DocumentVersion.Status.SEARCHABLE})
    if source_version.status not in allowed:
        raise ValueError('Evidence source is not usable')
    if DocumentVersion.objects.filter(
            document_id=source_version.document_id,
            version__gt=source_version.version,
            status=DocumentVersion.Status.SEARCHABLE, deletion_request__isnull=True).exists():
        raise ValueError('Evidence source is superseded')


def find_entities(user, name):
    if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False):
        return _workspace_entities(user, name)
    if not isinstance(name, str) or not name.strip() or len(name) > 255:
        return Entity.objects.none()
    term = name.strip()
    libraries = visible_to(user).values('pk')
    usable_alias = facts_with_current_source(Alias.objects).filter(
        entity_id=models.OuterRef('pk'),
        name__icontains=term,
        status=ReviewStatus.CONFIRMED,
        source_version__status=DocumentVersion.Status.SEARCHABLE,
        source_version__document__knowledge_base_id=models.OuterRef('knowledge_base_id'),
    ).exclude(locator={}).exclude(locator=[])
    return (facts_with_current_source(Entity.objects).filter(knowledge_base_id__in=libraries)
            .filter(models.Q(canonical_name__icontains=term) | models.Exists(usable_alias))
            .order_by('pk'))


@transaction.atomic
def merge_entities(actor, source_id, target_id, evidence_id):
    guard_graph_governance(actor)
    if not all(_positive_int(value) for value in (source_id, target_id, evidence_id)):
        raise ValueError('Invalid entity merge')
    if source_id == target_id:
        raise ValueError('Merge scope mismatch')
    library_id = Entity.objects.filter(pk=source_id).values_list('knowledge_base_id', flat=True).first()
    _lock_graph_scope(actor, library_id)

    locked = {
        entity.pk: entity
        for entity in facts_with_current_source(Entity.objects).select_for_update(of=('self',)).select_related('knowledge_base')
        .filter(pk__in=sorted((source_id, target_id)))
    }
    source = locked.get(source_id)
    target = locked.get(target_id)
    if not source or not _can_review(actor, source.knowledge_base_id):
        raise PermissionError('Merge not permitted')
    if (not target or source.knowledge_base_id != target.knowledge_base_id
            or source.entity_type != target.entity_type or not same_clause_scope(source, target)):
        raise ValueError('Merge scope mismatch')

    evidence = (facts_with_current_source(RelationEvidence.objects).select_for_update(of=('self',))
                .select_related('source_version__document')
                .filter(pk=evidence_id).first())
    if not evidence:
        raise ValueError('Merge evidence is invalid')
    if (evidence.subject_id != source_id or evidence.object_id != target_id
            or evidence.predicate != RelationEvidence.Predicate.SAME_AS):
        raise ValueError('Merge evidence is invalid')
    if not _valid_locator(evidence.locator):
        raise ValueError('Merge evidence locator is invalid')
    if evidence.status != ReviewStatus.CONFIRMED:
        raise PermissionError('Merge evidence is not confirmed')
    _validate_source(evidence.source_version, source.knowledge_base_id, searchable_only=True)

    active = (EntityMerge.objects.select_for_update()
              .filter(source=source, status=EntityMerge.Status.CONFIRMED).first())
    if active:
        if active.target_id == target_id and active.evidence_id == evidence_id:
            return active
        raise ValueError('Entity already has an active redirect')
    source_is_target = (EntityMerge.objects.select_for_update()
                        .filter(target=source, status=EntityMerge.Status.CONFIRMED)
                        .exists())
    if source.redirect_to_id or target.redirect_to_id or source_is_target:
        raise ValueError('Merged entities cannot form redirect chains')

    merge = EntityMerge.objects.create(
        source=source, target=target, evidence=evidence, created_by=actor,
    )
    source.redirect_to = target
    source.save(update_fields=['redirect_to'])
    GraphAuditEvent.objects.create(
        knowledge_base=source.knowledge_base,
        actor=actor,
        action=GraphAuditEvent.Action.ENTITY_MERGE,
        object_type='entity_merge',
        object_id=merge.pk,
        details={
            'source_id': source.pk,
            'target_id': target.pk,
            'evidence_id': evidence.pk,
            'source_version_id': evidence.source_version_id,
        },
    )
    return merge


@transaction.atomic
def revoke_merge(actor, merge_id):
    guard_graph_governance(actor)
    if not _positive_int(merge_id):
        raise ValueError('Invalid merge')
    library_id = EntityMerge.objects.filter(pk=merge_id).values_list('source__knowledge_base_id', flat=True).first()
    _lock_graph_scope(actor, library_id)
    merge = (EntityMerge.objects.select_for_update(of=('self',))
             .select_related('source__knowledge_base').filter(pk=merge_id).first())
    if not merge or merge.content_retired_at is not None or not _can_review(actor, merge.source.knowledge_base_id):
        raise PermissionError('Merge not permitted')
    if merge.status == EntityMerge.Status.REVOKED:
        return merge

    source = Entity.objects.select_for_update().get(pk=merge.source_id)
    merge.status = EntityMerge.Status.REVOKED
    merge.revoked_by = actor
    merge.revoked_at = timezone.now()
    merge.save(update_fields=['status', 'revoked_by', 'revoked_at'])
    if source.redirect_to_id == merge.target_id:
        source.redirect_to = None
        source.save(update_fields=['redirect_to'])
    GraphAuditEvent.objects.create(
        knowledge_base=merge.source.knowledge_base,
        actor=actor,
        action=GraphAuditEvent.Action.ENTITY_MERGE_REVOKE,
        object_type='entity_merge',
        object_id=merge.pk,
        details={
            'source_id': merge.source_id,
            'target_id': merge.target_id,
            'evidence_id': merge.evidence_id,
        },
    )
    return merge


def _review(actor, item, decision, object_type, confirm_action, reject_action):
    guard_graph_governance(actor)
    if decision not in (ReviewStatus.CONFIRMED, ReviewStatus.REJECTED):
        raise ValueError('Invalid review decision')
    knowledge_base_id = (item.entity.knowledge_base_id if isinstance(item, Alias)
                         else item.subject.knowledge_base_id)
    if not _can_review(actor, knowledge_base_id):
        raise PermissionError('Review not permitted')
    if item.content_retired_at is not None:
        raise PermissionError('Review not permitted')
    if not item.source_version_id:
        raise ValueError('Evidence source is required')
    _validate_source(item.source_version, knowledge_base_id)
    if item.status == decision:
        return item
    if item.status in (ReviewStatus.CONFIRMED, ReviewStatus.REJECTED):
        raise ValueError('Review decision already final')
    if not _valid_locator(item.locator):
        raise ValueError('Evidence locator is required')
    if isinstance(item, RelationEvidence):
        if (item.subject.knowledge_base_id != item.object.knowledge_base_id
                or item.predicate == RelationEvidence.Predicate.UNKNOWN
                or item.predicate not in RelationEvidence.Predicate.values):
            raise ValueError('Relation scope or predicate is invalid')
    elif not isinstance(item.name, str) or not item.name.strip():
        raise ValueError('Alias name is required')

    item.status = decision
    item.reviewed_by = actor
    item.reviewed_at = timezone.now()
    item.save(update_fields=['status', 'reviewed_by', 'reviewed_at'])
    GraphAuditEvent.objects.create(
        knowledge_base_id=knowledge_base_id,
        actor=actor,
        action=confirm_action if decision == ReviewStatus.CONFIRMED else reject_action,
        object_type=object_type,
        object_id=item.pk,
        details={'source_version_id': item.source_version_id},
    )
    return item


@transaction.atomic
def review_alias(actor, alias_id, decision):
    guard_graph_governance(actor)
    if not _positive_int(alias_id):
        raise ValueError('Invalid alias')
    library_id = Alias.objects.filter(pk=alias_id).values_list('entity__knowledge_base_id', flat=True).first()
    _lock_graph_scope(actor, library_id)
    alias = (Alias.objects.select_for_update(of=('self',))
             .select_related('entity', 'source_version__document')
             .filter(pk=alias_id).first())
    if not alias:
        raise PermissionError('Review not permitted')
    return _review(
        actor, alias, decision, 'alias',
        GraphAuditEvent.Action.ALIAS_CONFIRM,
        GraphAuditEvent.Action.ALIAS_REJECT,
    )


@transaction.atomic
def review_relation(actor, evidence_id, decision):
    guard_graph_governance(actor)
    if not _positive_int(evidence_id):
        raise ValueError('Invalid relation evidence')
    library_id = RelationEvidence.objects.filter(pk=evidence_id).values_list('subject__knowledge_base_id', flat=True).first()
    _lock_graph_scope(actor, library_id)
    evidence = (RelationEvidence.objects.select_for_update(of=('self',))
                .select_related('subject', 'object', 'source_version__document')
                .filter(pk=evidence_id).first())
    if not evidence:
        raise PermissionError('Review not permitted')
    return _review(
        actor, evidence, decision, 'relation_evidence',
        GraphAuditEvent.Action.RELATION_CONFIRM,
        GraphAuditEvent.Action.RELATION_REJECT,
    )


def subgraph(user, entity_id, hops=1, *, knowledge_base_id=None, relation_types=None):
    from documents.evidence_preview import graph_preview_locator
    if not _positive_int(entity_id) or type(hops) is not int or hops not in (1, 2):
        raise ValueError('Invalid graph query')
    predicates = [predicate for predicate in RelationEvidence.Predicate.values
                  if predicate != RelationEvidence.Predicate.UNKNOWN]
    if relation_types is not None:
        if (not isinstance(relation_types, list) or len(relation_types) > len(predicates)
                or any(not isinstance(item, str) or item not in predicates for item in relation_types)):
            raise ValueError('Invalid relation types')
        if relation_types:
            predicates = relation_types
    if getattr(settings, 'MCP_RAG_WORKSPACE_GROUPS_ENABLED', False):
        if entity_id >= 2**63:
            raise ValueError('Invalid graph query')
        if knowledge_base_id is not None and not _positive_int(knowledge_base_id):
            return EMPTY_GRAPH
        return _workspace_subgraph(user, entity_id, hops, knowledge_base_id, predicates)
    root = facts_with_current_source(Entity.objects).filter(pk=entity_id).first()
    if knowledge_base_id is not None and (not _positive_int(knowledge_base_id)
                                         or not root or root.knowledge_base_id != knowledge_base_id):
        return EMPTY_GRAPH
    if not root or not visible_to(user).filter(pk=root.knowledge_base_id).exists():
        return {'nodes': [], 'edges': []}

    edge_filter = {
        'status': ReviewStatus.CONFIRMED,
        'predicate__in': predicates,
        'subject__knowledge_base_id': root.knowledge_base_id,
        'object__knowledge_base_id': root.knowledge_base_id,
        'source_version__status': DocumentVersion.Status.SEARCHABLE,
        'source_version__document__knowledge_base_id': root.knowledge_base_id,
    }
    seen, frontier, found_edges = {root.pk}, {root.pk}, {}
    truncated = False
    for _ in range(hops):
        edges = list(
            facts_with_current_source(RelationEvidence.objects).filter(**edge_filter)
            .filter(models.Q(subject_id__in=frontier) | models.Q(object_id__in=frontier))
            .select_related('source_version__document')
            .exclude(pk__in=found_edges)
            .order_by('pk')[:MAX_GRAPH_EDGES + 1]
        )
        truncated |= len(edges) > MAX_GRAPH_EDGES
        next_frontier = set()
        for edge in edges[:MAX_GRAPH_EDGES]:
            if not _valid_locator(edge.locator):
                continue
            endpoints = {edge.subject_id, edge.object_id}
            if (len(seen | endpoints) > MAX_GRAPH_NODES
                    or len(found_edges) >= MAX_GRAPH_EDGES):
                truncated = True
                continue
            found_edges[edge.pk] = edge
            next_frontier |= endpoints - seen
            seen |= endpoints
        frontier = next_frontier
        if not frontier:
            break

    # ACLs can be revoked while the bounded graph is being assembled. Read the
    # authoritative grant again immediately before serializing any evidence.
    if not visible_to(user).filter(pk=root.knowledge_base_id).exists():
        return EMPTY_GRAPH

    aliases = facts_with_current_source(Alias.objects).filter(
        entity_id__in=seen,
        status=ReviewStatus.CONFIRMED,
        source_version__status=DocumentVersion.Status.SEARCHABLE,
        source_version__document__knowledge_base_id=root.knowledge_base_id,
    ).select_related('source_version__document').order_by('pk')[:MAX_GRAPH_ALIASES + 1]
    aliases_by_entity = {entity_id: [] for entity_id in seen}
    for index, alias in enumerate(aliases):
        if index == MAX_GRAPH_ALIASES:
            truncated = True
            break
        if not _valid_locator(alias.locator):
            continue
        aliases_by_entity[alias.entity_id].append({
            'id': alias.pk,
            'name': alias.name,
            'evidence': {
                'version_id': alias.source_version_id,
                'document_id': alias.source_version.document_id,
                'locator': graph_preview_locator(alias.source_version, alias.locator),
            },
        })

    nodes = [
        {
            'id': entity.pk,
            'type': entity.entity_type,
            'name': entity.canonical_name,
            'redirect_to_id': entity.current_redirect_id,
            'aliases': aliases_by_entity[entity.pk],
        }
        for entity in facts_with_current_source(Entity.objects).filter(pk__in=seen).order_by('pk')
    ]
    edges = [
        {
            'id': edge.pk,
            'subject_id': edge.subject_id,
            'predicate': edge.predicate,
            'object_id': edge.object_id,
            'valid_from': edge.valid_from.isoformat() if edge.valid_from else None,
            'valid_to': edge.valid_to.isoformat() if edge.valid_to else None,
            'evidence': {
                'version_id': edge.source_version_id,
                'document_id': edge.source_version.document_id,
                'locator': graph_preview_locator(edge.source_version, edge.locator),
            },
        }
        for edge in sorted(found_edges.values(), key=lambda item: item.pk)
    ]
    valid_edges = set(facts_with_current_source(RelationEvidence.objects).filter(
        pk__in=found_edges, **edge_filter).values_list('pk', flat=True))
    valid_nodes = set(facts_with_current_source(Entity.objects).filter(
        pk__in=seen, knowledge_base_id=root.knowledge_base_id).values_list('pk', flat=True))
    edges = [edge for edge in edges if edge['id'] in valid_edges
             and edge['subject_id'] in valid_nodes and edge['object_id'] in valid_nodes]
    reachable = {root.pk}
    for _ in range(hops):
        reachable |= {endpoint for edge in edges
                      if edge['subject_id'] in reachable or edge['object_id'] in reachable
                      for endpoint in (edge['subject_id'], edge['object_id'])}
    edges = [edge for edge in edges if edge['subject_id'] in reachable
             and edge['object_id'] in reachable]
    valid_aliases = set(facts_with_current_source(Alias.objects).filter(
        pk__in=[alias['id'] for node in nodes for alias in node['aliases']],
        status=ReviewStatus.CONFIRMED,
        source_version__status=DocumentVersion.Status.SEARCHABLE,
        source_version__document__knowledge_base_id=root.knowledge_base_id,
    ).values_list('pk', flat=True))
    nodes = [node for node in nodes if node['id'] in reachable and node['id'] in valid_nodes]
    for node in nodes:
        node['aliases'] = [alias for alias in node['aliases'] if alias['id'] in valid_aliases]
    if (not visible_to(user).filter(pk=root.knowledge_base_id).exists()
            or not facts_with_current_source(Entity.objects).filter(pk=root.pk).exists()):
        return EMPTY_GRAPH
    return {'nodes': nodes, 'edges': edges, 'truncated': truncated}
