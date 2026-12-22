"""Nightly entity linking by the 'graph' model: merge duplicates across files.

Extraction resolves names only within exact spelling. Here the stronger model
sees each library's current entities (type and names) and groups those that
are the same thing (abbreviation, translation, spelling). A merge moves the
duplicates' evidenced aliases and relations onto the kept entity and retires
the duplicates; no source text is sent, only names.
"""
import hashlib
import json
import logging
import re
from concurrent.futures import wait

from django.core.cache import caches
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from redis.exceptions import RedisError

from agent_runtime.diagnostics import Fault, report_failure
from documents.models import DocumentVersion
from knowledge_bases.models import KnowledgeBase
from . import priority, window
from .admission import Invalidated
from .candidates import facts_with_current_source
from .extraction import SYSTEM, _call_model, _no_duplicates
from .models import Alias, Entity, GraphLinking, RelationEvidence, ReviewStatus
from .clause_identity import same_clause_scope
from .proofs import verified_facts
from .workers import BatchWorkers

PROMPT_VERSION = 'graph-link-v1'
BATCH_ENTITIES = 150
MAX_ENTITIES = 600
MAX_NAMES = 6
_NEGATIVE_TTL = 36 * 60 * 60
logger = logging.getLogger(__name__)


def _unchanged(key, *, remember=False):
    # A cache outage can only cause an extra model call. Never cache a merge or any entity names.
    try:
        cache = caches['task_status']
        if remember:
            cache.set(key, True, timeout=_NEGATIVE_TTL)
        else:
            return cache.get(key) is True
    except (RedisError, OSError):
        logger.warning('graph linking cache unavailable')
    return False


def _entities(library_id, ids=None, *, sources=None):
    aliases = facts_with_current_source(Alias.objects).filter(
        entity__knowledge_base_id=library_id, entity__redirect_to__isnull=True,
        source_version__document__knowledge_base_id=F('entity__knowledge_base_id'),
        source_version__status='searchable', status=ReviewStatus.CONFIRMED,
    ).exclude(entity__entity_type='clause').exclude(locator={}).select_related('entity', 'extraction')
    if ids is not None:
        aliases = aliases.filter(entity_id__in=ids)
    entries = {}
    for item in verified_facts(aliases, page_size=500):
        _, _, names = entries.setdefault(item.entity_id, (item.entity_id, item.entity.entity_type, []))
        if item.name not in names and len(names) < MAX_NAMES:
            names.append(item.name)
            if sources is not None:
                sources.add(item.source_version_id)
    return sorted(entries.values(), key=lambda row: (row[1], row[2][0].casefold(), row[0]))[:MAX_ENTITIES]


def _prompt(batch):
    lines = '\n'.join(f'e{pk} | {kind} | ' + ' / '.join(names) for pk, kind, names in batch)
    return ('下面是知识图谱中的实体（编号 | 类型 | 名称/别名）。找出指同一个真实对象的实体'
            '（缩写与全称、中英文译名、不同写法、单复数）。只合并确定相同的；同名但可能不同的对象不要合并。'
            '只输出一个 JSON：{"groups":[{"keep":"e1","merge":["e2"]}]}，keep 选名称最规范的一个；没有就输出 {"groups":[]}。\n\n'
            + lines)


def _proposal(text):
    raw = text.strip()
    if raw.startswith('```'):
        raw = re.sub(r'^```(?:json)?\s*|\s*```$', '', raw)
    body = json.loads(raw, object_pairs_hook=_no_duplicates)
    if not isinstance(body, dict) or set(body) != {'groups'} or not isinstance(body['groups'], list):
        raise ValueError('invalid schema')
    return body['groups']


def parse_groups(text, batch):
    return _groups(_proposal(text), batch)


def _groups(proposals, batch):
    kinds = {f'e{pk}': kind for pk, kind, _ in batch}
    used, groups = set(), []
    for group in proposals:
        if (not isinstance(group, dict) or set(group) != {'keep', 'merge'} or not isinstance(group['merge'], list)
                or group['keep'] not in kinds):
            raise ValueError('invalid group')
        merge = [ref for ref in group['merge'] if ref in kinds and ref != group['keep']
                 and kinds[ref] == kinds[group['keep']]]
        refs = {group['keep'], *merge}
        if not merge or refs & used:
            continue  # A thing may sit in one group only; ambiguous answers are skipped.
        used |= refs
        groups.append((int(group['keep'][1:]), [int(ref[1:]) for ref in merge]))
    return groups


@transaction.atomic
def merge_entities(keep_id, duplicate_ids):
    library_id = Entity.objects.values_list('knowledge_base_id', flat=True).get(pk=keep_id)
    KnowledgeBase.objects.select_for_update().only('pk').get(pk=library_id)
    return _merge_locked(library_id, keep_id, duplicate_ids)


def _merge_locked(library_id, keep_id, duplicate_ids):
    now = timezone.now()
    items = {entity.pk: entity for entity in Entity.objects.select_for_update().filter(
        pk__in=[keep_id, *duplicate_ids], knowledge_base_id=library_id, content_retired_at__isnull=True,
        redirect_to__isnull=True).order_by('pk')}
    keep = items.pop(keep_id, None)
    if keep is None:
        return 0
    duplicates = [entity.pk for entity in items.values()
                  if entity.entity_type == keep.entity_type and same_clause_scope(keep, entity)
                  and (keep.entity_type != 'equipment' or
                       keep.canonical_identifier == entity.canonical_identifier != '')]
    if not duplicates:
        return 0
    # Keep existing evidence first, then the oldest duplicate per version.
    active = Alias.objects.filter(content_retired_at__isnull=True)
    kept = set(active.filter(entity=keep).values_list('name', 'source_version_id'))
    collisions = []
    incoming = active.filter(entity_id__in=duplicates)
    for pk, name, source in incoming.select_for_update().order_by('pk').values_list('pk', 'name', 'source_version_id'):
        if (name, source) in kept:
            collisions.append(pk)
        else:
            kept.add((name, source))
    for i in range(0, len(collisions), 500):
        incoming.filter(pk__in=collisions[i:i+500]).update(content_retired_at=now)
    incoming.update(entity=keep)
    relations = RelationEvidence.objects.filter(content_retired_at__isnull=True)
    relations.filter(subject_id__in=duplicates).update(subject=keep)
    relations.filter(object_id__in=duplicates).update(object=keep)
    relations.filter(subject=keep, object=keep).update(content_retired_at=now)
    Entity.objects.filter(pk__in=duplicates).update(content_retired_at=now)
    return len(duplicates)


def _apply(library_id, batch, groups, *, access=None):
    if not groups:
        return 0
    with transaction.atomic():
        if access is not None:
            access.check(lock=True)
        KnowledgeBase.objects.select_for_update().only('pk').get(pk=library_id)
        window.require_open()
        if _entities(library_id, [entry[0] for entry in batch]) != batch:
            return 0
        merged = 0
        for keep, duplicates in groups:
            window.require_open()
            merged += _merge_locked(library_id, keep, duplicates)
        window.require_open()
        return merged


def _link_request(client, prompt, access, sources):
    """Keep the polling connection in the coordinator, never in the HTTP reader."""
    gate = priority.GraphGate(access=access)

    def request():
        with gate.stop.bind():
            window.require_open()
            return _call_model(client, prompt)

    def check():
        window.require_open()
        access.check()
        visible = DocumentVersion.objects.filter(pk__in=sources, status='searchable', deletion_request__isnull=True,
            document__globally_blocked=False, document__workspace_deleted_at__isnull=True)
        if not sources or visible.count() != len(sources):
            raise Invalidated('source_changed')

    check()
    with BatchWorkers(1, gate.stop) as pool:
        future = pool.submit(request)
        while True:
            done, _ = wait([future], timeout=priority.POLL_SECONDS)
            check()
            if done:
                return future.result()


def link_entities(client, *, profile_id, model_name, library_ids, access=None):
    record = GraphLinking.objects.create(model_profile_id=profile_id, model_name=model_name[:255],
                                         prompt_version=PROMPT_VERSION)
    merged = 0
    try:
        for library_id in library_ids:
            window.require_open()
            entities = _entities(library_id)
            for start in range(0, len(entities), BATCH_ENTITIES):
                window.require_open()
                batch = entities[start:start + BATCH_ENTITIES]
                if len(batch) < 2:
                    continue
                prompt = _prompt(batch)
                identity = json.dumps([library_id, profile_id, model_name, PROMPT_VERSION, SYSTEM, batch, prompt])
                key = 'graph:empty-links:' + hashlib.sha256(identity.encode()).hexdigest()
                if _unchanged(key):
                    continue
                priority.wait_for_foreground()
                sources = set()
                if _entities(library_id, [entry[0] for entry in batch], sources=sources) != batch:
                    continue
                window.require_open()
                if access is not None:
                    text, _ = _link_request(client, prompt, access, sources)
                else:
                    text, _ = _call_model(client, prompt)
                window.require_open()
                proposed = _proposal(text)
                if not proposed:
                    _unchanged(key, remember=True)
                merged += _apply(library_id, batch, _groups(proposed, batch), access=access)
    except (priority.Deferred, Invalidated) as error:
        record.status, record.error = GraphLinking.Status.FAILED, str(error)
    except (ValueError, TypeError, RecursionError):
        record.status, record.error = GraphLinking.Status.FAILED, 'invalid_model_response'
    except Exception as error:
        report_failure(Fault.GRAPH, error, run=record.pk, logger=logger)
        record.status, record.error = GraphLinking.Status.FAILED, 'model_unavailable'
    else:
        record.status = GraphLinking.Status.SUCCEEDED
    record.merged_count, record.finished_at = merged, timezone.now()
    record.save()
    return record
