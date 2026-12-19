"""Recheck source-bound model output before using it as a graph hint.

Callers supply a queryset already restricted to the current operation's scope
and facts_with_current_source(). The latter checks reviewed manual candidates.
"""
from .candidates import current_sources
from .models import Alias, GraphExtraction
from .publication import _locator


def chunk_key(fact):
    locator = fact.locator
    if not isinstance(locator, dict):
        return None
    raw = locator.get('chunk_id')
    if not isinstance(raw, str) or not raw.startswith('evidence:'):
        return None
    key = raw.removeprefix('evidence:')
    return int(key) if key.isascii() and key.isdigit() and 0 < len(key) <= 19 and 0 < int(key) < 2**63 else None


def _grounded(row, chunk):
    if isinstance(row, Alias):
        # Legacy bilingual translations are lexical hints for these two kinds.
        # Their canonical name must be present. Other identifiers must be literal.
        return row.name in chunk.text or (row.entity.entity_type in ('term', 'standard')
                                          and row.entity.canonical_name in chunk.text)
    return row.subject.canonical_name in chunk.text and row.object.canonical_name in chunk.text


def verify_page(rows):
    """One bounded read of the relevant source chunks. Never one query per fact."""
    rows = list(rows)
    ids = {chunk_key(row) for row in rows if row.extraction_id}
    ids.discard(None)
    sources = current_sources().filter(pk__in=ids).only('pk', 'text', 'locator', 'version_id', 'parse_artifact_id')
    chunks = {c.pk: (c, _locator(c)) for c in sources} if ids else {}
    for row in rows:
        if row.extraction_id is None:
            yield row
            continue
        source = chunks.get(chunk_key(row))
        if source is None:
            continue
        chunk, locator = source
        if (row.source_version_id == chunk.version_id == row.extraction.version_id
                and row.extraction.status == GraphExtraction.Status.SUCCEEDED
                and row.extraction.parse_artifact_id == chunk.parse_artifact_id
                and row.locator == locator and _grounded(row, chunk)):
            yield row


def verified_facts(query, *, page_size=200):
    """Advance by primary key even when every proof on a page has expired."""
    query = query.select_related('extraction', *(
        ('entity',) if query.model is Alias else ('subject', 'object')))
    last = 0
    while True:
        page = list(query.filter(pk__gt=last).order_by('pk')[:page_size])
        yield from verify_page(page)
        if len(page) < page_size:
            return
        last = page[-1].pk


def first_names(aliases, entity_ids):
    """Choose the first *valid* name per requested entity, paging past stale proofs."""
    pending = set(entity_ids)
    names = {}
    last = 0
    while pending:
        rows = list(aliases.filter(entity_id__in=pending, pk__gt=last).order_by('pk')
                    .select_related('entity', 'extraction')[:256])
        for row in verify_page(rows):
            names.setdefault(row.entity_id, row)
            pending.discard(row.entity_id)
        if len(rows) < 256:
            break
        last = rows[-1].pk
    return names


def directory_page(entities, aliases, name):
    """Keep both a current matching alias and a current display name on this page."""
    rows = list(entities)
    ids = {row.pk for row in rows}
    if name.strip():
        ids = set(first_names(aliases.filter(name__icontains=name.strip()), ids))
    names = first_names(aliases, ids)
    for row in rows:
        if row.pk in names:
            row.workspace_name = names[row.pk].name
            row.workspace_name_id = names[row.pk].pk
            yield row
