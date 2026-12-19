"""Handoff an immutable .doc snapshot to the offline one-document runner."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
import time
from uuid import uuid4

WORD97_SIGNATURE = b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'
MAX_DERIVATIVE_BYTES = 128 * 1024 * 1024
MAX_CONVERSION_SECONDS = 120
CONVERSION_ERRORS = frozenset({'doc_converter_unavailable', 'doc_conversion_failed',
    'doc_conversion_timeout', 'invalid_doc_package', 'doc_conversion_result_invalid'})


def _settings():
    from django.conf import settings
    return (getattr(settings, 'MCP_RAG_DOC_CONVERSION_ROOT', ''),
            getattr(settings, 'MCP_RAG_DOC_CONVERTER_IMAGE', ''))


def conversion_configured():
    root, image = _settings()
    return isinstance(root, str) and Path(root).is_absolute() and bool(
        isinstance(image, str) and re.fullmatch(r'sha256:[a-f0-9]{64}', image))


def write_receipt(path, data):
    temporary = path.with_name('.' + path.name + '.' + uuid4().hex)
    try:
        with temporary.open('x', encoding='utf8') as output:
            json.dump(data, output, separators=(',', ':'), allow_nan=False)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def read_receipt(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError('doc_conversion_result_invalid')
        raw = stream.read(4097)
        if len(raw) > 4096:
            raise ValueError('doc_conversion_result_invalid')
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError('doc_conversion_result_invalid')
    return data


def _validate_directory(path):
    return path.is_absolute() and path.resolve(strict=True) == path and path.is_dir()


def _guard(deadline, allowed):
    if time.monotonic() >= deadline:
        raise ValueError('doc_conversion_timeout')
    if allowed is not None and allowed() is not True:
        raise ValueError('parser_cancelled')


def _copy(source, destination, size, digest, deadline, allowed, budget):
    actual = sha256()
    count = 0
    descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, 'rb') as incoming, destination.open('xb') as output:
        attrs = os.fstat(incoming.fileno())
        if not stat.S_ISREG(attrs.st_mode) or attrs.st_nlink != 1 or attrs.st_size != size:
            raise ValueError('doc_conversion_result_invalid')
        while data := incoming.read(1024 * 1024):
            _guard(deadline, allowed)
            count += len(data)
            if count > size:
                raise ValueError('doc_conversion_result_invalid')
            budget.write(output, data)
            actual.update(data)
    if count != size or actual.hexdigest() != digest:
        raise ValueError('source_hash_mismatch')


def convert_doc_snapshot(source, destination, source_sha256, *, deadline, allowed, budget):
    if not conversion_configured():
        raise ValueError('doc_converter_unavailable')
    root, image = _settings()
    root = Path(root)
    try:
        ready = read_receipt(root / 'ready.json')
        age = time.time() - ready['heartbeat']
        if not _validate_directory(root) or ready['image'] != image or not 0 <= age < 15:
            raise ValueError
    except (OSError, KeyError, TypeError, ValueError):
        raise ValueError('doc_converter_unavailable') from None
    with source.open('rb') as stream:
        if stream.read(len(WORD97_SIGNATURE)) != WORD97_SIGNATURE:
            raise ValueError('invalid_doc_package')
    size = source.stat().st_size
    deadline = min(deadline, time.monotonic() + MAX_CONVERSION_SECONDS)
    stage = root / ('doc-' + uuid4().hex)
    stage.mkdir(mode=0o700)
    try:
        output_dir = stage / 'output'
        output_dir.mkdir(mode=0o700)
        _copy(source, stage / 'source.doc', size, source_sha256, deadline, allowed, budget)
        write_receipt(stage / 'request.json', {'source_size':size, 'source_sha256':source_sha256,
            'image':image, 'expires_at':time.time() + max(0, deadline-time.monotonic())})
        while True:
            _guard(deadline, allowed)
            try:
                receipt = read_receipt(stage / 'result.json')
                break
            except FileNotFoundError:
                time.sleep(.1)
        if receipt.get('source_sha256') != source_sha256 or receipt.get('image') != image:
            raise ValueError('doc_conversion_result_invalid')
        if receipt.get('status') != 'converted':
            code = receipt.get('error_code')
            raise ValueError(code if code in CONVERSION_ERRORS else 'doc_conversion_failed')
        digest, count = receipt.get('derived_sha256'), receipt.get('derived_size')
        if (not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{64}', digest)
                or type(count) is not int or not 0 < count <= MAX_DERIVATIVE_BYTES):
            raise ValueError('doc_conversion_result_invalid')
        _copy(output_dir / 'converted.docx', destination, count, digest, deadline, allowed, budget)
        destination.chmod(0o400)
        return {'original_format':'word97-doc', 'source_sha256':source_sha256, 'source_size':size,
                'derived_format':'docx', 'derived_sha256':digest, 'derived_size':count,
                'converter_image':image, 'network_boundary':'container_network_none',
                'locator_basis':'converted_docx_structure'}
    finally:
        # The owning runner reaps its container and stage files. Never remove a running job's mounts.
        write_receipt(stage / 'released.json', {'released_at':time.time()})
