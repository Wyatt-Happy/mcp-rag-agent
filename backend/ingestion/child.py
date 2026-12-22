"""Parser child: one immutable input, JSON output, no ORM or service config."""
from __future__ import annotations

import hashlib
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path


def main():
    # -I ignores PYTHONIOENCODING. Keep the JSON wire format UTF-8 explicitly
    # on Windows as well as Linux, including Chinese and control findings.
    sys.stdout.reconfigure(encoding='utf-8', errors='strict')
    request = json.loads(sys.argv[1])
    # Only trusted, non-secret parser settings are supplied by the parent.
    # Deliberately do not load config.settings or call django.setup().
    from django.conf import settings
    settings.configure(**request['settings'])
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from ingestion.parsers import parse_input
    from ingestion.process_config import process_config_digest

    config = request.get('process_config', {})
    if process_config_digest(config) != request['config_digest']:
        raise ValueError('parser_product_invalid')
    txt_batch = request['parser'] == 'text' and request.get('txt_batch') is True
    if txt_batch:
        # Only this short-lived child owns the native thread pool. Never set a
        # process-wide tokenizer parallelism policy in a shared web/Celery worker.
        os.environ['RAYON_NUM_THREADS'] = '2'

    source = Path(os.environ['MCP_RAG_SANDBOX_INPUT'])
    digest = hashlib.sha256()
    with source.open('rb') as handle:
        for data in iter(lambda: handle.read(64 * 1024), b''):
            digest.update(data)
    if digest.hexdigest() != request.get('input_sha256', request['source_sha256']):
        raise ValueError('source_hash_mismatch')
    if request.get('docx_operation') == 'prepare_images' and request['parser'] == 'docx':
        from ingestion.docx_images import prepare_docx_images
        workers = request.get('raster_workers', 0) if request.get('local_raster') else 0
        record = prepare_docx_images(source, Path(os.environ['MCP_RAG_SANDBOX_OUTPUT']), request['source_sha256'],
            reuse_identical=workers > 0, workers=workers or 1)
        chunks, flags = [], record['quality_flags']
    elif request.get('docx_operation') is not None:
        raise ValueError('parser_product_invalid')
    else:
        chunks, flags, record = parse_input(source, request['version_id'], request['parser'], config=config,
            docx_source_sha256=request.get('docx_source_sha256') if request.get('local_raster') else None,
            txt_batch=txt_batch)
    record['process_config_digest'] = request['config_digest']
    if request['parser'] == 'mineru' and record.get('source_sha256') != request['source_sha256']:
        raise ValueError('source_hash_mismatch')
    result = {
        'schema_version': 'parser_result/v1',
        'version_id': request['version_id'],
        'source_sha256': request['source_sha256'],
        'parser': request['parser'],
        'task_id': request['task_id'],
        'attempt': request['attempt'],
        'config_digest': request['config_digest'],
        'chunks': [asdict(chunk) for chunk in chunks],
        'flags': flags, 'processing_record': record,
    }
    sys.stdout.write(json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(',', ':')))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        # No tracebacks/paths/body in durable parent errors. The parent maps
        # this string to its existing allowlist and discards unknown values.
        sys.stdout.write(json.dumps({'error_code': str(error)}, ensure_ascii=True))
        sys.exit(1)
