"""Reuse document vectors across retries and index generations."""
from django.db import IntegrityError, transaction

from .models import EmbeddingCache

_WARM_WINDOW = 64


def cached_vector(embedding_version, text):
    return (EmbeddingCache.objects.filter(embedding_version=embedding_version,
                                          text_sha256=EmbeddingCache.digest(text))
            .values_list('vector', flat=True).first())


def cached_vectors(embedding_version, digests):
    return dict(EmbeddingCache.objects.filter(
        embedding_version=embedding_version, text_sha256__in=digests,
    ).values_list('text_sha256', 'vector'))


def remember(embedding_version, text, vector):
    try:
        with transaction.atomic():
            EmbeddingCache.objects.create(embedding_version=embedding_version,
                                          text_sha256=EmbeddingCache.digest(text), vector=vector)
    except IntegrityError:
        pass  # A concurrent warm-up stored the same deterministic vector.


def warm_chunks(chunk_ids, *, deadline=None, expected_embedding_version=None, execution_guard=None,
                window_committed=None):
    """Embed the given chunks under the current configuration; returns how many were missing."""
    from ingestion.models import ContentChunk
    from .embedding_pipeline import EmbeddingPipelineError, generation_embedder, index_embedding_configuration
    from .models import IndexGeneration
    from .services import _context_projection, _normalized_embedding, _safe_embedding, _source_parent_rows
    configuration, version = index_embedding_configuration(for_write=True)
    if expected_embedding_version is not None and version != expected_embedding_version:
        raise EmbeddingPipelineError('embedding_rebuild_required')
    if not configuration:
        return 0
    embedder = generation_embedder(IndexGeneration(embedding_configuration=configuration,
                                                   embedding_version=version),
                                   input_type='document', deadline=deadline)
    chunk_ids = sorted(set(chunk_ids))
    filled = 0
    prepared = 0
    for offset in range(0, len(chunk_ids), _WARM_WINDOW):
        chunks = list(ContentChunk.objects.filter(
            pk__in=chunk_ids[offset:offset + _WARM_WINDOW],
        ).select_related('version__document').only(
            'version_id', 'version__version', 'version__standard_number',
            'version__document__name', 'version__document__standard_number',
            'version__document__knowledge_base_id', 'parse_artifact_id',
            'parser_version', 'chunk_id', 'parent_id', 'text', 'locator',
            'section_path', 'table_data', 'context_header',
        ).order_by('pk'))
        parents = _source_parent_rows(chunks)
        inputs = {}
        for chunk in chunks:
            context_text, _sources, _metadata = _context_projection(chunk, None, parent_rows=parents)
            text = context_text + '\n' + chunk.text
            inputs.setdefault(EmbeddingCache.digest(text), text)
        cached_digests = set(EmbeddingCache.objects.filter(
            embedding_version=version, text_sha256__in=inputs,
        ).values_list('text_sha256', flat=True))
        missing = [(digest, text) for digest, text in inputs.items() if digest not in cached_digests]
        pending = []
        try:
            batch = getattr(embedder, 'batch', None)
            batch_size = getattr(embedder, 'batch_size', None)
            if callable(batch) and type(batch_size) is int and batch_size > 0:
                for offset in range(0, len(missing), batch_size):
                    window = missing[offset:offset + batch_size]
                    if execution_guard is not None:
                        execution_guard()
                    outputs = batch([text for _, text in window])
                    for (digest, _text), output in zip(window, outputs, strict=True):
                        pending.append(EmbeddingCache(embedding_version=version, text_sha256=digest,
                                                      vector=_normalized_embedding(output)))
            else:
                for digest, text in missing:
                    if execution_guard is not None:
                        execution_guard()
                    pending.append(EmbeddingCache(embedding_version=version, text_sha256=digest,
                                                  vector=_safe_embedding(embedder, text)))
        finally:
            # Commit any successful prefix when an upstream request fails.
            # A retry can then skip work just as it does after a full window.
            if pending:
                EmbeddingCache.objects.bulk_create(pending, ignore_conflicts=True)
            if window_committed is not None:
                ready = cached_digests | {entry.text_sha256 for entry in pending}
                if ready == inputs.keys():
                    prepared += len(chunks)
                    window_committed(prepared, len(chunk_ids))
        filled += len(pending)
    return filled
