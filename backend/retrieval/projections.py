"""Read actual current projections for a bounded authorized evidence page."""
from knowledge_bases.services import visible_to
from .services import _active_index_entries, _source_fingerprint


def projection_details(user, chunks):
    if len(chunks) > 100:
        raise ValueError('Projection page exceeds limit')
    if not chunks:
        return {}
    libraries = {chunk.version.document.knowledge_base_id for chunk in chunks}
    allowed = set(visible_to(user, 'read').filter(pk__in=libraries).values_list('pk', flat=True))
    if allowed != libraries:
        raise PermissionError('Projection scope unavailable')
    sources = {chunk.pk: chunk for chunk in chunks}
    _, entries = _active_index_entries(allowed, chunk_ids=sources)
    result = {}
    for entry in entries:
        # The caller's evidence and the current index must describe the same
        # source snapshot; never attach a new projection to an old response.
        if entry.context_metadata.get('source_fingerprint') != _source_fingerprint(sources[entry.chunk_id]):
            continue
        result[entry.chunk_id] = {
            'generation_id': entry.generation_id, 'generation': entry.generation.generation,
            'context_text': entry.context_text, 'search_text': entry.search_text,
            'context_source_ids': entry.context_source_ids,
            'model_context_status': entry.context_metadata.get('model_context_status', 'unknown'),
        }
    # A publication switch or source edit during serialization invalidates
    # the assembled projection; do not label an earlier index as current.
    _, entries = _active_index_entries(allowed, chunk_ids=result)
    result = {entry.chunk_id: result[entry.chunk_id] for entry in entries
              if entry.generation_id == result[entry.chunk_id]['generation_id']
              and entry.search_text == result[entry.chunk_id]['search_text']
              and entry.context_text == result[entry.chunk_id]['context_text']}
    if set(visible_to(user, 'read').filter(pk__in=libraries).values_list('pk', flat=True)) != libraries:
        raise PermissionError('Projection scope unavailable')
    return result
