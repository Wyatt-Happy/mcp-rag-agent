"""Frozen internal embedding contracts for build and query of one index generation."""
import math
import re
from threading import Lock, current_thread
from time import monotonic

from django.conf import settings


class EmbeddingPipelineError(ValueError):
    pass


class _EmbeddingDependencyCancellation:
    _DB_CHECK_INTERVAL = 0.5

    def __init__(self, snapshot, cancelled):
        self.snapshot, self.cancelled = snapshot, cancelled
        self._lock = Lock()
        self._last_db_check = 0.0
        self._snapshot_stale = False

    def is_set(self):
        # Always observe in-memory cancellation immediately with zero DB overhead.
        if self.cancelled is not None and self.cancelled.is_set():
            return True
        now = monotonic()
        with self._lock:
            if self._snapshot_stale:
                return True
            # Throttle heavyweight DB connect/Fernet/HMAC polling from 50ms to 500ms
            # while embed() still validates synchronously before and after each call.
            if self._last_db_check and now - self._last_db_check < self._DB_CHECK_INTERVAL:
                return False
            self._last_db_check = now
        from django.db import connections, DatabaseError
        from model_gateway.configuration import snapshot_is_current
        try:
            connections['default'].ensure_connection()
            if current_thread().name == 'mra-embedding-transport' and connections['default'].vendor == 'postgresql':
                with connections['default'].cursor() as cursor:
                    cursor.execute("SET statement_timeout = '250ms'")
            stale = not snapshot_is_current(self.snapshot, 'embedding')
            if stale:
                with self._lock:
                    self._snapshot_stale = True
            return stale
        except (DatabaseError, ValueError, TypeError):
            with self._lock:
                self._snapshot_stale = True
            return True
        finally:
            # The original transport watcher has its own thread-local ORM
            # connection; do not retain it after this bounded observation.
            if current_thread().name == 'mra-embedding-transport':
                connections['default'].close()


def index_embedding_configuration(*, for_write=False):
    from model_gateway.configuration import configuration_snapshot
    from model_gateway.dependencies import embedding_write_snapshot
    configuration = embedding_write_snapshot() if for_write else configuration_snapshot('embedding')
    if configuration.get('disabled'):
        return {}, ''
    from model_gateway.embeddings import embedding_configuration_fingerprint
    snapshot = {key: value for key, value in configuration.items() if key != 'secret_ref'}
    return snapshot, embedding_configuration_fingerprint(snapshot)


def validate_generation_configuration(generation, *, lock=False):
    from model_gateway.configuration import snapshot_is_current
    if generation.error == 'embedding_rebuild_required':
        raise EmbeddingPipelineError('embedding_rebuild_required')
    if not isinstance(generation.embedding_configuration, dict):
        raise EmbeddingPipelineError('Index embedding configuration unavailable')
    if not generation.embedding_configuration:
        if generation.embedding_version in {'local-hash-v1', 'lexical-only-v1'}:
            raise EmbeddingPipelineError('embedding_rebuild_required')
        if re.fullmatch(r'[0-9a-f]{64}', generation.embedding_version):
            raise EmbeddingPipelineError('Index embedding configuration unavailable')
        current, _ = index_embedding_configuration()
        if current:
            raise EmbeddingPipelineError('embedding_rebuild_required')
        return None
    if not snapshot_is_current(generation.embedding_configuration, 'embedding', lock=lock):
        raise EmbeddingPipelineError('embedding_rebuild_required')
    from model_gateway.embeddings import embedding_configuration_fingerprint
    try:
        if embedding_configuration_fingerprint(generation.embedding_configuration) != generation.embedding_version:
            raise EmbeddingPipelineError('Index embedding configuration changed')
        if generation.embedding_configuration.get('provider') == 'sentence_transformers':
            from model_gateway.configuration import EMBEDDING_GEMMA_DIMENSION
            if (type(generation.embedding_dimension) is not int
                    or generation.embedding_dimension != EMBEDDING_GEMMA_DIMENSION
                    and not (generation.embedding_dimension == 0 and generation.status == 'building'
                             and generation.build_finished_at is None)):
                raise EmbeddingPipelineError('Index embedding dimension changed')
    except (ValueError, KeyError, TypeError):
        raise EmbeddingPipelineError('Index embedding configuration unavailable') from None


def generation_embedder(generation, *, input_type=None, deadline=None, cancelled=None):
    validate_generation_configuration(generation)
    if input_type is not None and input_type not in ('query', 'document'):
        raise EmbeddingPipelineError('Index embedding role unavailable')
    if not generation.embedding_configuration:
        return None
    from model_gateway.embeddings import embedding_client_from_configuration
    try:
        client = embedding_client_from_configuration(generation.embedding_configuration)
        if input_type == 'query':
            # The per-invocation client may wait for retrieval without changing
            # the frozen generation fingerprint or document/probe timeouts.
            client.timeout = settings.MCP_RAG_EXECUTION_TIMEOUT_SECONDS
        provider = generation.embedding_configuration['provider']
        dependency_cancelled = _EmbeddingDependencyCancellation(generation.embedding_configuration, cancelled)

        def embed(text, *, title=None):
            validate_generation_configuration(generation)
            if provider == 'sentence_transformers':
                vector = client(text, input_type=input_type, title=title, deadline=deadline, cancelled=dependency_cancelled)
            else:
                # Keep the original injected-callable signature intact.
                vector = client(text, deadline=deadline, cancelled=dependency_cancelled)
            validate_generation_configuration(generation)
            return vector

        if input_type == 'document' and generation.embedding_configuration.get('selection_mode') == 'embedding_write':
            from model_gateway.gpu_document_batch import (
                GPU_DOCUMENT_BATCH_CONTRACT_SHA256, MAX_BATCH_ITEMS, document_batch,
            )
            if (GPU_DOCUMENT_BATCH_CONTRACT_SHA256 and
                    generation.embedding_configuration.get('contract_sha256') == GPU_DOCUMENT_BATCH_CONTRACT_SHA256):
                def embed_batch(texts):
                    validate_generation_configuration(generation)
                    vectors = document_batch(client, texts, deadline=deadline, cancelled=dependency_cancelled)
                    validate_generation_configuration(generation)
                    return vectors

                embed.batch = embed_batch
                embed.batch_size = MAX_BATCH_ITEMS

        return embed
    except (ValueError, KeyError, TypeError):
        raise EmbeddingPipelineError('Index embedding configuration unavailable') from None


def checked_vector(vector, dimension):
    try:
        valid = (isinstance(vector, list) and type(dimension) is int and len(vector) == dimension
                 and 0 < dimension <= 4096
                 and all(type(value) in (int, float) and math.isfinite(value) for value in vector)
                 and 0 < math.hypot(*vector) < math.inf)
    except (TypeError, ValueError, OverflowError):
        valid = False
    if not valid:
        raise EmbeddingPipelineError('Index embedding dimension or values changed')
    return vector
