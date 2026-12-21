"""Fetch one source-backed introduction per current QA version, independently of top-K."""
from __future__ import annotations

import re
from itertools import islice

from django.db.models import Q, Window
from django.db.models.functions import RowNumber

from documents.read_binding import bind_read_service
from ingestion.models import ContentChunk

from . import services as search


# These are cues for ranking passages *within* a document, never for routing a question.
_SCOPE = re.compile(
    r'本(?:文件|标准|规范|部分|规程|指南|项目|报告|办法|合同|协议|手册|工程|次招标)'
    r'(?:是为|主要|的主要|旨在|适用于|规定了?|用于|包括|提供了?|给出了?|描述了?|的目的|的范围|的建设内容)|'
    r'为(?:了|规范|贯彻|加强|提高|指导|确保|保证).{4,100}(?:制定|编制)|'
    r'(?i:\bthis (?:document|standard|part) (?:specifies|applies|describes|covers))')
_TOPIC = re.compile(r'适用范围|项目概[述况]|工作范围|建设内容|项目背景|服务内容|项目目标|总则|目的与|工程概况')
_FRONT_MATTER = re.compile(
    r'目\s*录|前\s*言|起草|归口|代替了|涉及专利|修订说明|\.{4,}|…{2,}|下列文件中的内容|'
    r'出版发行|联系电话|印刷厂|文本的发布机构|邮政编码|版权声明')


def _priority(candidate):
    pk, version_id, ordinal, kind, text, path = candidate
    title = ' '.join(map(str, path or ()))
    text = text.strip()
    if not text or kind in {'header', 'footer', 'page_number'}:
        return 9, ordinal, pk
    if _FRONT_MATTER.search(text):
        rank = 7
    elif len(text) >= 16 and _SCOPE.search(text):
        rank = 0
    elif len(text) >= 26 and (_TOPIC.search(text) or _TOPIC.search(title)):
        rank = 1
    elif kind == 'paragraph' and len(text) >= 42:
        rank = 2
    elif kind in {'table', 'table_row_group'} and len(text) >= 40:
        rank = 3
    elif kind == 'paragraph' and len(text) >= 16:
        rank = 4
    elif kind in {'heading', 'paragraph', 'table', 'table_row_group'}:
        rank = 5
    else:
        rank = 6
    return rank, ordinal, pk


def _introductions(versions):
    # Keep an introductory window even for unstructured books. Also look for
    # scope clauses anywhere in each file (e.g. after a long table of contents).
    window = Window(RowNumber(), partition_by='version_id', order_by=['ordinal', 'pk'])
    leading_ids = (ContentChunk.objects.filter(is_current=True, version_id__in=versions)
                   .exclude(content_kind='parent').annotate(position=window)
                   .filter(position__lte=128).values('pk'))
    scope = Q(text__startswith='本文件') | Q(text__startswith='本标准') | Q(text__startswith='本规范')
    rows = ContentChunk.objects.filter(is_current=True, version_id__in=versions).exclude(
        content_kind='parent').filter(Q(pk__in=leading_ids) | scope).values_list(
        'pk', 'version_id', 'ordinal', 'content_kind', 'text', 'section_path')
    first = {}
    for row in rows.iterator(chunk_size=128):
        priority = _priority(row)
        if priority[0] < 9 and (row[1] not in first or priority < first[row[1]]):
            first[row[1]] = priority
    return [first[version][2] for version in versions if version in first]


@bind_read_service('read')
def inventory_sources(user, knowledge_base_ids, *, version_ids, as_of, cancelled=None,
                      applicable_project_ids=None, region_code=None, purpose_code=None):
    """Return verified originals and a flag for gaps, without projecting unverified titles."""
    version_ids = search._version_scope(version_ids)
    allowed = search._authorized_kb_ids(user, knowledge_base_ids, None)
    registry = search._version_registry(user, allowed, version_ids)
    pending = iter(row['version_id'] for row in registry)
    sources = []
    while versions := list(islice(pending, 32)):
        search._check_retrieval_deadline(None, cancelled)
        chunk_ids = _introductions(versions)
        _, entries = search._active_index_entries(
            allowed, chunk_ids=chunk_ids, user=user, version_ids=versions)
        indexed = {entry.chunk_id: entry for entry in entries}
        fresh = search._fresh_search_candidates(
            user, allowed, list(indexed), version=None, filters={}, as_of=as_of,
            applicable_project_ids=applicable_project_ids, region_code=region_code,
            purpose_code=purpose_code, index_by_chunk=indexed,
            cancelled=cancelled, version_ids=versions)
        for pk in chunk_ids:
            if pk in fresh:
                chunk = fresh[pk]
                chunk.retrieval_mode = 'inventory'
                chunk.replay_index = search._index_proof(indexed[pk])
                sources.append(chunk)
        search._check_retrieval_deadline(None, cancelled)
    return sources, len(sources) != len(registry)
