"""Disposable, source-bound OCR part projections. Only the final parse owns evidence."""
from dataclasses import replace
import hashlib
from io import BytesIO
import json
import logging
from pathlib import Path
from queue import Empty, Full, Queue
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from time import monotonic
from zipfile import ZIP_STORED, ZipFile

from celery.exceptions import SoftTimeLimitExceeded
from django.db import connections

from operations.disk_space import BudgetedWriter, VolumeWriteBudget

from .docx_images import remap_image_chunks
from .mineru_local_client import LocalMineruClient, RESULT_BYTES
from .mineru_local_result import LOCAL_EXTRACTION, LOCAL_PARSER_VERSION
from .mineru_result import DOCX_MAX_OCR_PAGES, DOCX_MAX_OCR_PARTS
from .tokenization import TOKENIZER_MAX_BYTES, copy_tokenizer

logger = logging.getLogger(__name__)
_MAX_RESULT = 16 * 1024**2
_MAX_OUTPUT = 24 * 1024**2


def parse_part(manifest, *, part, source, result_bytes, request, allowed, deadline):
    """Run the normal offline child on one original prepared PDF and its local receipt."""
    from .services import _auxiliary_parser_product

    def current():
        return monotonic() < deadline and allowed()

    start, count = part['page_start'], part['page_count']
    total = manifest.get('pdf_page_count', len(manifest['images']))
    if (not current() or request.get('local_raster') is not True or request['parser'] != 'mineru'
            or request['docx_source_sha256'] != manifest['source_sha256']
            or request['source_sha256'] != manifest['pdf_sha256']
            or not 1 <= start <= start + count - 1 <= total <= DOCX_MAX_OCR_PAGES
            or not 1 <= count <= 200 or not 0 < part['size'] <= 200_000_000
            or not 0 < len(result_bytes) <= _MAX_RESULT
            or source.name != f"part-{part['number']:04d}.pdf"
            or source.is_symlink() or not source.is_file() or source.stat().st_nlink != 1
            or source.stat().st_size != part['size']):
        raise ValueError('mineru_part_manifest_invalid')

    # A separate lease keeps optional bytes out of the authoritative bundle budget.
    # The parent-supplied PDF and model snapshot are read only. Never unpack in the worker.
    tokenizer = request.get('process_config', {}).get('tokenizer_snapshot')
    budget_bytes = part['size'] + len(result_bytes) + 64 * 1024 + _MAX_OUTPUT
    if tokenizer:
        budget_bytes += TOKENIZER_MAX_BYTES
    with TemporaryDirectory(dir=source.parent.parent, prefix='ocr-warm-') as directory, \
            VolumeWriteBudget(directory, budget_bytes) as budget:
        root = Path(directory)
        if tokenizer:
            copy_tokenizer(tokenizer, root, budget=budget)
        bundle = root / 'part.zip'
        single = {'schema': 'mineru-parts/v1', 'parts': [{**part, 'number': 1, 'page_start': 1}]}
        with bundle.open('xb') as stream, ZipFile(BudgetedWriter(stream, budget), 'w', ZIP_STORED) as archive:
            digest = hashlib.sha256()
            with source.open('rb') as pdf, archive.open('source.pdf', 'w') as target:
                while block := pdf.read(1024**2):
                    if not current():
                        raise ValueError('parser_cancelled')
                    digest.update(block)
                    target.write(block)
            if digest.hexdigest() != part['sha256']:
                raise ValueError('source_hash_mismatch')
            archive.writestr('parts.json', json.dumps(single))
            archive.writestr('result-0001.zip', result_bytes)
        with bundle.open('rb') as stream:
            sha = hashlib.file_digest(stream, 'sha256').hexdigest()
        child_request = {**request, 'source_sha256': part['sha256'], 'input_sha256': sha}
        limits = {'input_bytes': bundle.stat().st_size, 'output_bytes': _MAX_OUTPUT}
        chunks, _, record = _auxiliary_parser_product(
            child_request, bundle, root / 'output', limits, current, deadline, budget)
    if (not current() or record.get('parser_version') != LOCAL_PARSER_VERSION
            or record.get('page_count') != count or record.get('source_sha256') != part['sha256']
            or any(c.locator.get('extraction') != LOCAL_EXTRACTION for c in chunks)):
        raise ValueError('parser_product_invalid')
    # The child validates page-local spans. Restore global derived page numbers before
    # the same occurrence fan-out, section binding and parent linking as final OCR.
    rebased = []
    for chunk in chunks:
        spans = [{**span, 'page': span['page'] + start - 1} for span in chunk.source_spans]
        locator = {**chunk.locator, 'page': chunk.locator['page'] + start - 1, 'source_spans': spans}
        rebased.append(replace(chunk, source_spans=spans, locator=locator))
    return remap_image_chunks(rebased, request['version_id'], manifest)[0]


class PartWorker:
    """One child at a time. No caller waits for room; normal publication covers drops."""

    def __init__(self, manifest, stop, deadline):
        self.manifest, self.stop, self.deadline = manifest, stop, deadline
        self.pending, self.ready = Queue(maxsize=2), Queue(maxsize=1)
        self.lock, self.seen = Lock(), set()
        self.thread = Thread(target=self._run, name='docx-ocr-projections', daemon=True)

    def active(self):
        return not self.stop.is_set() and monotonic() < self.deadline

    def offer(self, *, part, source, result_bytes, request, allowed):
        number = part.get('number')
        if (type(number) is not int or not 1 <= number <= DOCX_MAX_OCR_PARTS
                or type(result_bytes) is not bytes or not 0 < len(result_bytes) <= RESULT_BYTES):
            return False
        if len(result_bytes) > _MAX_RESULT:
            if request.get('local_raster') is not True or request.get('parser') != 'mineru':
                return False
            with self.lock:
                if not self.active() or number in self.seen or self.pending.full():
                    return False

            def check():
                if not self.active() or allowed() is not True:
                    raise ValueError('parser_cancelled')

            # Keep the canonical bytes untouched. Do not hold the queue lock across
            # ZIP reads or authorization callbacks; recheck availability below.
            try:
                check()
                with BytesIO(result_bytes) as stream:
                    result_bytes = LocalMineruClient.compact_result(
                        stream, max_result_bytes=_MAX_RESULT, check=check)
            except SoftTimeLimitExceeded:
                raise
            except Exception as exc:
                logger.info('DOCX optional OCR projection skipped (%s)', type(exc).__name__)
                return False
        with self.lock:
            if not self.active() or number in self.seen:
                return False
            try:
                self.pending.put_nowait((dict(part), source, result_bytes, dict(request), allowed))
            except Full:
                return False
            self.seen.add(number)
            return True

    def _run(self):
        try:
            while self.active():
                try:
                    part, source, data, request, allowed = self.pending.get(timeout=.1)
                except Empty:
                    continue
                try:
                    chunks = parse_part(self.manifest, part=part, source=source, result_bytes=data,
                        request=request, allowed=lambda: self.active() and allowed(),
                        deadline=min(self.deadline, monotonic() + 120))
                    while chunks and self.active():
                        try:
                            self.ready.put((chunks, allowed), timeout=.1)
                            break
                        except Full:
                            continue
                except Exception as exc:
                    logger.info('DOCX optional OCR part skipped (%s)', type(exc).__name__)
                finally:
                    data = chunks = None
        finally:
            connections.close_all()
