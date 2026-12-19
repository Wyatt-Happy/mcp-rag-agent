"""Overlap DOCX native and per-part projections with OCR. Never publish provisional chunks."""
from array import array
from contextlib import contextmanager
from ipaddress import ip_address
from itertools import islice
import logging
from queue import Empty
from threading import BoundedSemaphore, Event, Lock, Thread
from time import monotonic
from types import SimpleNamespace
from urllib.parse import urlsplit

from celery.exceptions import SoftTimeLimitExceeded
from django.db import connections, transaction

from model_gateway.configuration import EMBEDDING_GEMMA_DIMENSION
from model_gateway.gpu_document_batch import GPU_DOCUMENT_BATCH_CONTRACT_SHA256, MAX_BATCH_ITEMS
from operations.resource_pressure import require_resource_capacity
from retrieval import embedding_pipeline
from retrieval.models import EmbeddingCache, IndexGeneration

from .models import ContentChunk
from .docx_part_warm import PartWorker
from .pipeline_pressure import interactive_busy

logger = logging.getLogger(__name__)
_SLOT = BoundedSemaphore(1)
_MAX_ROWS = 30_000
_MAX_BYTES = 256 * 1024 * 1024
_WINDOW = 64


def _local_gpu(config):
    return (bool(GPU_DOCUMENT_BATCH_CONTRACT_SHA256) and config.get('selection_mode') == 'embedding_write'
            and config.get('provider') == 'sentence_transformers'
            and config.get('contract_sha256') == GPU_DOCUMENT_BATCH_CONTRACT_SHA256
            and ip_address(urlsplit(config['endpoint']).hostname).is_loopback)


def _inputs(rows):
    from retrieval.services import _context_projection
    parents = {(row.version_id, row.parse_artifact_id, row.parser_version, row.chunk_id): row
               for row in rows}
    for row in rows:
        context, _, _ = _context_projection(row, None, parent_rows=parents)
        text = context + '\n' + row.text
        # Even 16 fully escaped inputs fit in the gateway's 1 MiB envelope.
        if len(text) <= 8192:
            yield EmbeddingCache.digest(text), text


def _groups(chunks, version, stop, deadline):
    rows = []
    for item in chunks[:_MAX_ROWS]:
        if stop.is_set() or monotonic() >= deadline or item.version_id != version.pk:
            return
        rows.append(SimpleNamespace(
            pk=None, version=version, version_id=item.version_id, parse_artifact_id=None,
            parser_version=None, chunk_id=item.chunk_id, parent_id=item.parent_id, text=item.text,
            section_path=item.section_path, locator=item.locator, table_data=item.table_data,
            context_header=item.context_header))
    generated = _inputs(rows)
    while group := list(islice(generated, _WINDOW)):
        yield group


class DocxWarm:
    """Single parse attempt. Only the main transaction can consume this private buffer."""

    def __init__(self, version):
        self.version = version
        self.abandoned = False
        self.snapshot = None
        self.vectors = {}
        self.parts = None
        self._vector_lock = Lock()

    def offer_part(self, *, part, source, result_bytes, request, allowed):
        parts = self.parts
        if (parts is None or request.get('version_id') != self.version.pk
                or request.get('docx_source_sha256') != self.version.sha256):
            return False
        return parts.offer(part=part, source=source, result_bytes=result_bytes,
                           request=request, allowed=allowed)

    @contextmanager
    def during_ocr(self, chunks, *, allowed, deadline, manifest=None):
        if (not chunks and not manifest) or not _SLOT.acquire(blocking=False):
            yield
            return
        self.deadline = deadline
        stop = Event()
        parts = PartWorker(manifest, stop, deadline) if manifest else None
        self.parts = parts
        worker = Thread(target=self._run, args=(chunks, allowed, stop, parts),
                        name='docx-embedding', daemon=True)
        try:
            worker.start()
        except RuntimeError:
            self.parts = None
            _SLOT.release()
            yield
            return
        try:
            yield
        finally:
            self.parts = None
            # Seal only completed batches. No transport or permission query ever
            # holds this lock, so publication never waits for an in-flight RPC.
            with self._vector_lock:
                stop.set()
            worker.join(timeout=0.35)

    def _run(self, chunks, allowed, stop, parts):
        try:
            if not allowed() or ContentChunk.objects.filter(version_id=self.version.pk).exists():
                return
            snapshot = embedding_pipeline.index_embedding_configuration(for_write=True)
            config, fingerprint = snapshot
            if not fingerprint or not _local_gpu(config):
                return
            require_resource_capacity('publish')
            embedder = embedding_pipeline.generation_embedder(
                IndexGeneration(embedding_configuration=config, embedding_version=fingerprint),
                input_type='document', deadline=self.deadline, cancelled=stop)
            with self._vector_lock:
                if stop.is_set():
                    return
                self.snapshot = snapshot
            if getattr(self.version, 'source_upload_id', None):
                from documents.docx_prefix import take_prefix_vectors
                prefix = take_prefix_vectors(self.version, snapshot, allowed)
                with self._vector_lock:
                    if stop.is_set():
                        return
                    self.vectors.update(prefix)
                del prefix
            if parts:
                parts.thread.start()
            self._collect(chunks, allowed, stop, embedder, fingerprint, self.vectors, parts)
        except Exception as exc:
            # No retry here. Normal publication fills any missing inputs.
            if not stop.is_set():
                logger.info('DOCX optional pre-embedding stopped (%s)', type(exc).__name__)
        finally:
            # The part parser cannot touch vectors. Its clean-up must not invalidate
            # a completed prefix or release the slot before the child is reaped.
            stop.set()
            if parts and parts.thread.is_alive():
                parts.thread.join()
            _SLOT.release()
            connections.close_all()

    def _windows(self, chunks, stop, parts):
        # A finished OCR batch takes the next window, even when native text is still queued.
        native = _groups(chunks, self.version, stop, self.deadline)
        while not stop.is_set() and monotonic() < self.deadline:
            if parts:
                try:
                    images, guard = parts.ready.get(timeout=.1 if native is None else 0)
                except Empty:
                    if native is None:
                        continue
                else:
                    for group in _groups(images, self.version, stop, self.deadline):
                        yield group, guard
                    del images
                    continue
            group = next(native, None)
            if group:
                yield group, None
            elif parts:
                native = None
            else:
                return

    def _collect(self, chunks, allowed, stop, embedder, fingerprint, vectors, parts):
        from retrieval.services import _normalized_embedding
        seen = set(vectors)
        batch_size = min(MAX_BATCH_ITEMS, embedder.batch_size)
        capacity = _MAX_BYTES // (EMBEDDING_GEMMA_DIMENSION * array('d').itemsize + 256)
        for group, guard in self._windows(chunks, stop, parts):
            if stop.is_set() or monotonic() >= self.deadline:
                return
            inputs = {digest: text for digest, text in group if digest not in seen}
            if not inputs:
                continue
            if len(seen) + len(inputs) > 2 * _MAX_ROWS:
                return
            seen.update(inputs)
            cached = set(EmbeddingCache.objects.filter(
                embedding_version=fingerprint, text_sha256__in=inputs
            ).values_list('text_sha256', flat=True))
            missing = [(key, value) for key, value in inputs.items() if key not in cached]
            for offset in range(0, len(missing), batch_size):
                while interactive_busy():
                    if stop.wait(.25) or monotonic() >= self.deadline:
                        return
                if stop.is_set() or monotonic() >= self.deadline or len(vectors) >= capacity:
                    return
                if not allowed() or (guard is not None and not guard()):
                    with self._vector_lock:
                        if not stop.is_set():
                            self.abandoned = True
                            vectors.clear()
                    return
                window = missing[offset:offset + min(batch_size, capacity - len(vectors))]
                outputs = embedder.batch([value for _, value in window])
                ready = {key: array('d', _normalized_embedding(output))
                         for (key, _), output in zip(window, outputs, strict=True)}
                if any(len(vector) != EMBEDDING_GEMMA_DIMENSION for vector in ready.values()):
                    raise ValueError('embedding_dimension_mismatch')
                with self._vector_lock:
                    if stop.is_set() or monotonic() >= self.deadline:
                        return
                    vectors.update(ready)

    def seed(self, rows, version):
        """Run after task/source readmission, within the locked parse transaction."""
        if (self.abandoned or not self.snapshot or not self.vectors or self.version.pk != version.pk
                or self.version.sha256 != version.sha256):
            return 0
        inserted = 0
        try:
            with transaction.atomic():
                require_resource_capacity('publish')
                if self.snapshot != embedding_pipeline.index_embedding_configuration(for_write=True):
                    return 0
                for row in rows:
                    if row.version_id != version.pk:
                        return 0
                    row.version = version
                pending = []
                for digest, _ in _inputs(rows):
                    vector = self.vectors.pop(digest, None)
                    if vector is None:
                        continue
                    pending.append(EmbeddingCache(
                        embedding_version=self.snapshot[1], text_sha256=digest, vector=vector.tolist()))
                    if len(pending) == _WINDOW or not self.vectors:
                        if monotonic() >= self.deadline:
                            break
                        EmbeddingCache.objects.bulk_create(pending, ignore_conflicts=True)
                        inserted += len(pending)
                        pending.clear()
                    if not self.vectors:
                        break
                if pending and monotonic() < self.deadline:
                    EmbeddingCache.objects.bulk_create(pending, ignore_conflicts=True)
                    inserted += len(pending)
                if self.snapshot != embedding_pipeline.index_embedding_configuration(for_write=True):
                    raise ValueError('embedding_configuration_changed')
            logger.info('DOCX version %s: %s matching projections reused', version.pk, inserted)
            return inserted
        except SoftTimeLimitExceeded:
            raise
        except Exception as exc:
            logger.info('DOCX optional pre-embedding discarded (%s)', type(exc).__name__)
            return 0
        finally:
            self.vectors.clear()
