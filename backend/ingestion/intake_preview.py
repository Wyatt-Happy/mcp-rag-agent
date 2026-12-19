"""Bounded private snapshots and an independently decoded intake protocol."""
import hashlib
import json
import sys
import tempfile
import time
from dataclasses import asdict
from pathlib import Path

from django.conf import settings

from operations.disk_space import VolumeWriteBudget
from .sandbox import run_bounded_command
from .source_fragments import IntakeSource


PREVIEW_LIMITS = {'input_bytes': 8 * 1024 * 1024, 'output_bytes': 256 * 1024,
                  'wall_seconds': 30}
PREVIEW_PARSERS = {'text', 'docx', 'xlsx', 'xls', 'pdf', 'unsupported'}
REVIEW_REASONS = {'unsupported_format', 'input_limit', 'archive_limit', 'pdf_limit',
                  'quality_review', 'empty_content', 'parser_unavailable',
                  'parser_timeout', 'output_limit', 'parse_failed'}
PREVIEW_SETTINGS = {'MCP_RAG_MAX_ARCHIVE_ENTRIES': 256,
                    'MCP_RAG_MAX_ARCHIVE_EXPANDED_BYTES': 32 * 1024 * 1024,
                    'MCP_RAG_MAX_ARCHIVE_RATIO': 100, 'MCP_RAG_MAX_PDF_PAGES': 12,
                    'MCP_RAG_MAX_PDF_PIXELS': 2_000_000}


def _review_result(source, parser, reason, flags=()):
    return {'schema_version': 'intake-preview/v1', 'source': asdict(source),
            'parser': parser, 'status': 'needs_admin_review', 'reason_code': reason,
            'fragments': [], 'risk_flags': list(flags), 'sample_truncated': False}


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate_key')
        result[key] = value
    return result


def _reject_constant(value):
    raise ValueError('invalid_constant')


def _decode_preview(raw, source, parser, output_limit, max_pages):
    try:
        if type(raw) is not str or not raw.isascii() or len(raw) > output_limit:
            raise ValueError('encoding_or_output_limit')
        result = json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        if (type(result) is not dict or set(result) != {'schema_version', 'source', 'parser',
                'status', 'reason_code', 'fragments', 'risk_flags', 'sample_truncated'}
                or result['schema_version'] != 'intake-preview/v1'
                or result['parser'] != parser or type(result['source']) is not dict
                or IntakeSource(**result['source']) != source
                or type(result['sample_truncated']) is not bool):
            raise ValueError('binding')
        flags, fragments = result['risk_flags'], result['fragments']
        if (type(flags) is not list or len(flags) > 32
                or any(type(flag) is not str or not flag.isascii() or not 0 < len(flag) <= 64 for flag in flags)
                or type(fragments) is not list or len(fragments) > 16):
            raise ValueError('limits')
        total = 0
        for fragment in fragments:
            if (type(fragment) is not dict or set(fragment) != {'text', 'locator'}
                    or type(fragment['text']) is not str or not fragment['text'].strip()
                    or len(fragment['text']) > 1024 or type(fragment['locator']) is not dict
                    or not fragment['locator'] or set(fragment['locator']) - {'page', 'section', 'sheet', 'cell'}):
                raise ValueError('fragment')
            total += len(fragment['text'])
            fragment['text'].encode('utf-8')
            if total > 8192 or len(json.dumps(fragment['locator'], ensure_ascii=False).encode('utf-8')) > 2048:
                raise ValueError('fragment_limit')
            for key, value in fragment['locator'].items():
                invalid = (type(value) is not int or not 1 <= value <= max_pages) if key == 'page' else (
                    type(value) is not str or not value.strip())
                if invalid:
                    raise ValueError('locator')
        if result['status'] == 'sampled':
            if not fragments or flags or result['reason_code'] is not None or parser == 'unsupported':
                raise ValueError('sampled')
        elif result['status'] == 'needs_admin_review':
            if (type(result['reason_code']) is not str or result['reason_code'] not in REVIEW_REASONS
                    or fragments or result['sample_truncated']):
                raise ValueError('review')
        else:
            raise ValueError('status')
        return result
    except (ValueError, TypeError, KeyError, RecursionError, UnicodeError) as error:
        raise ValueError('intake_preview_invalid') from error


def _remaining_seconds(deadline):
    remaining = int(deadline - time.monotonic())
    if remaining < 1:
        raise TimeoutError('intake_preview_timeout')
    return remaining


def _file_identity(path):
    try:
        if path.is_symlink() or not path.is_file():
            raise ValueError('intake_source_changed')
        status = path.stat()
        return (status.st_dev, status.st_ino, status.st_size, status.st_mtime_ns, status.st_ctime_ns)
    except OSError as error:
        raise ValueError('intake_source_changed') from error


def preextract_source(input_path, source, *, parser, allowed=None, limits=None):
    if (type(source) is not IntakeSource or type(parser) is not str or parser not in PREVIEW_PARSERS
            or allowed is not None and not callable(allowed)
            or limits is not None and type(limits) is not dict):
        raise ValueError('Invalid intake preview input')
    limits = {} if limits is None else limits
    if (set(limits) - PREVIEW_LIMITS.keys() or any(type(value) is not int
            or not 0 < value <= PREVIEW_LIMITS[key] for key, value in limits.items())):
        raise ValueError('Invalid intake preview limits')
    effective = {**PREVIEW_LIMITS, **limits}
    for key, setting in [('input_bytes', 'MCP_RAG_PARSE_INPUT_BYTES'),
                         ('output_bytes', 'MCP_RAG_PARSE_OUTPUT_BYTES'),
                         ('wall_seconds', 'MCP_RAG_PARSE_TIMEOUT_SECONDS')]:
        value = getattr(settings, setting, effective[key])
        if type(value) is not int or value < 1:
            raise ValueError('Invalid intake deployment limits')
        effective[key] = min(effective[key], value)
    safe_settings = {}
    for key, maximum in PREVIEW_SETTINGS.items():
        value = getattr(settings, key, maximum)
        if type(value) is not int or value < 1:
            raise ValueError('Invalid intake deployment limits')
        safe_settings[key] = min(value, maximum)
    deadline = time.monotonic() + effective['wall_seconds']
    path = Path(input_path)
    identity = _file_identity(path)

    def require_allowed():
        if allowed is not None and allowed() is not True:
            raise PermissionError('Upload pre-extraction no longer permitted')
        if _file_identity(path) != identity:
            raise ValueError('intake_source_changed')
        return True

    require_allowed()
    if identity[2] != source.byte_size:
        raise ValueError('intake_source_changed')
    if source.byte_size > effective['input_bytes']:
        return _review_result(source, parser, 'input_limit')
    request = {'source': asdict(source), 'parser': parser, 'settings': safe_settings}
    request_json = json.dumps(request, ensure_ascii=True, allow_nan=False)
    maximum = source.byte_size + effective['output_bytes'] + 8192
    try:
        with VolumeWriteBudget(path.parent, maximum) as budget, \
                tempfile.TemporaryDirectory(prefix='intake-preview-', dir=path.parent) as directory:
            root = Path(directory)
            snapshot = root / 'source'
            digest = hashlib.sha256()
            copied = 0
            with path.open('rb') as original, snapshot.open('xb') as target:
                while data := original.read(64 * 1024):
                    _remaining_seconds(deadline)
                    require_allowed()
                    copied += len(data)
                    if copied > source.byte_size:
                        raise ValueError('intake_source_changed')
                    budget.write(target, data)
                    digest.update(data)
            if copied != source.byte_size or digest.hexdigest() != source.source_sha256:
                raise ValueError('intake_source_changed')
            snapshot.chmod(0o400)
            require_allowed()
            if parser == 'unsupported':
                _remaining_seconds(deadline)
                return _review_result(source, parser, 'unsupported_format')
            child_limits = {**effective, 'wall_seconds': _remaining_seconds(deadline)}
            result = run_bounded_command(
                [sys.executable, '-I', str(Path(__file__).with_name('intake_preview_child.py')), request_json],
                input_path=snapshot, output_dir=root / 'output', limits=child_limits,
                allowed=require_allowed, space_budget=budget)
            require_allowed()
            if result.cancelled:
                raise PermissionError('Upload pre-extraction cancelled')
            if result.output_limited:
                return _review_result(source, parser, 'output_limit')
            if result.timed_out:
                return _review_result(source, parser, 'parser_timeout')
            _remaining_seconds(deadline)
            # Recheck the copy: a child process alone is not an OS read-only mount.
            digest = hashlib.sha256()
            copied = 0
            with snapshot.open('rb') as target:
                while data := target.read(64 * 1024):
                    _remaining_seconds(deadline)
                    require_allowed()
                    copied += len(data)
                    if copied > source.byte_size:
                        raise ValueError('intake_source_changed')
                    digest.update(data)
            if copied != source.byte_size or digest.hexdigest() != source.source_sha256:
                raise ValueError('intake_source_changed')
            product = (_review_result(source, parser, 'parse_failed') if result.returncode != 0
                       else _decode_preview(result.stdout, source, parser, effective['output_bytes'],
                                            safe_settings['MCP_RAG_MAX_PDF_PAGES']))
            require_allowed()
            _remaining_seconds(deadline)
            return product
    except TimeoutError:
        require_allowed()
        return _review_result(source, parser, 'parser_timeout')
    except PermissionError:
        raise
    except OSError:
        raise ValueError('intake_source_changed') from None
