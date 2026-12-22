"""Reuse document vectors across retries and index generations."""
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import ExitStack
from threading import Event

from django.conf import settings
from django.db import IntegrityError, connection, connections, transaction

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


def _warm_windows(chunk_ids, version):
    """Prepare the exact publication text on the caller's database connection."""
    from ingestion.models import ContentChunk
    from .services import _context_projection, _source_parent_rows

    prepared = 0
    for offset in range(0, len(chunk_ids), _WARM_WINDOW):
        chunks = list(ContentChunk.objects.filter(
            pk__in=chunk_ids[offset:offset + _WARM_WINDOW],
        ).select_related('version__document').only(
            'version_id', 'version__version', 'version__standard_number',
            'version__document__name', 'version__document__standard_number',
            'version__document__knowledge_base_id', 'parse_artifact_id',
            'parser_version', 'chunk_id', 'parent_id', 'text', 'locator', 'is_current',
            'section_path', 'table_data', 'context_header',
        ).order_by('pk'))
        staged = {c.parse_artifact_id for c in chunks if not c.is_current and c.parse_artifact_id}
        parents = _source_parent_rows(chunks, staged_artifacts=staged)
        inputs = {}
        for chunk in chunks:
            context_text, _sources, _metadata = _context_projection(chunk, None, parent_rows=parents)
            text = context_text + '\n' + chunk.text
            inputs.setdefault(EmbeddingCache.digest(text), text)
        cached_digests = set(EmbeddingCache.objects.filter(
            embedding_version=version, text_sha256__in=inputs,
        ).values_list('text_sha256', flat=True))
        prepared += len(chunks)
        yield prepared, {key: text for key, text in inputs.items() if key not in cached_digests}


def _infer_window(embedder, version, missing, rows, batch_size, execution_guard, stopped):
    from .services import _normalized_embedding, _safe_embedding

    items = list(missing.items())
    for offset in range(0, len(items), batch_size or 1):
        if stopped.is_set():
            return
        if execution_guard is not None:
            execution_guard()
        if batch_size:
            group = items[offset:offset + batch_size]
            outputs = embedder.batch([text for _, text in group])
            for (digest, _), output in zip(group, outputs, strict=True):
                rows.append(EmbeddingCache(embedding_version=version, text_sha256=digest,
                                           vector=_normalized_embedding(output)))
        else:
            digest, text = items[offset]
            rows.append(EmbeddingCache(embedding_version=version, text_sha256=digest,
                                       vector=_safe_embedding(embedder, text)))


def _store_window(rows):
    if rows:
        EmbeddingCache.objects.bulk_create(rows, ignore_conflicts=True)


def _close_worker_connections(worker):
    # The model dependency check uses the inference thread's own connection.
    worker.submit(connections.close_all).result()


def warm_chunks(chunk_ids, *, deadline=None, expected_embedding_version=None, execution_guard=None,
                window_committed=None):
    """Warm one window ahead, with at most one document batch in flight."""
    from ingestion.pipeline_pressure import interactive_busy
    from .embedding_pipeline import EmbeddingPipelineError, generation_embedder, index_embedding_configuration
    from .models import IndexGeneration

    configuration, version = index_embedding_configuration(for_write=True)
    if expected_embedding_version is not None and version != expected_embedding_version:
        raise EmbeddingPipelineError('embedding_rebuild_required')
    if not configuration:
        return 0
    ids = sorted(set(chunk_ids))
    overlap = (len(ids) > _WARM_WINDOW and execution_guard is None
               and configuration.get('selection_mode') == 'embedding_write'
               and connection.vendor == 'postgresql' and not connection.in_atomic_block
               and connection.get_autocommit() and not settings.MCP_RAG_DOCUMENT_RLS_ENABLED
               and getattr(settings, 'MCP_RAG_NATIVE_TEXT_EXECUTION_DATABASE_BINDING', None) is None)
    stopped = Event()
    generation = IndexGeneration(embedding_configuration=configuration, embedding_version=version)
    embedder = generation_embedder(generation, input_type='document', deadline=deadline,
                                   **({'cancelled': stopped} if overlap else {}))
    batch_size = getattr(embedder, 'batch_size', None)
    if type(batch_size) is not int or batch_size < 1 or not callable(getattr(embedder, 'batch', None)):
        batch_size = None

    def commit(done, rows):
        _store_window(rows)
        if window_committed is not None:
            window_committed(done, len(ids))

    windows = _warm_windows(ids, version)
    current = next(windows, None)
    previous = worker = None
    filled = 0
    with ExitStack() as stack:
        while current is not None:
            done, missing = current
            rows = []
            args = (embedder, version, missing, rows, batch_size, execution_guard, stopped)
            if overlap and batch_size and missing and not interactive_busy():
                if worker is None:
                    worker = stack.enter_context(ThreadPoolExecutor(max_workers=1, thread_name_prefix='mra-warm'))
                    stack.callback(_close_worker_connections, worker)
                future = worker.submit(_infer_window, *args)
                try:
                    if previous is not None:
                        commit(*previous)
                    current = next(windows, None)
                    future.result()
                except BaseException:
                    stopped.set()
                    wait([future])
                    _store_window(rows)
                    raise
                # The lookahead can see an earlier cache snapshot. Carry over
                # only successfully computed keys from this exact model.
                if current is not None:
                    for row in rows:
                        current[1].pop(row.text_sha256, None)
                previous = done, rows
            else:
                if previous is not None:
                    commit(*previous)
                    previous = None
                try:
                    _infer_window(*args)
                except BaseException:
                    _store_window(rows)
                    raise
                commit(done, rows)
                current = next(windows, None)
            filled += len(rows)
        if previous is not None:
            commit(*previous)
    return filled
