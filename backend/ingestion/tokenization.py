"""Offline, hash-bound tokenizer assets and source-preserving token windows."""
from __future__ import annotations

import hashlib
import re
from bisect import bisect_left, bisect_right
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from django.conf import settings

TOKENIZER_LIBRARY_VERSION = '0.23.2'
TOKENIZER_MAX_BYTES = 32 * 1024 * 1024


def validate_tokenizer_snapshot(value):
    if (not isinstance(value, dict) or set(value) != {'source', 'revision', 'sha256', 'library_version'}
            or any(not isinstance(item, str) for item in value.values())
            or not re.fullmatch(r'[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}', value['source'])
            or not re.fullmatch(r'[0-9a-f]{40}', value['revision'])
            or not re.fullmatch(r'[0-9a-f]{64}', value['sha256'])
            or value['library_version'] != TOKENIZER_LIBRARY_VERSION):
        raise ValueError('tokenizer_snapshot_invalid')
    return dict(value)


def _tokenizer_bytes(path, snapshot):
    snapshot = validate_tokenizer_snapshot(snapshot)
    try:
        with Path(path).open('rb') as stream:
            data = stream.read(TOKENIZER_MAX_BYTES + 1)
    except OSError as error:
        raise ValueError('tokenizer_unavailable') from error
    if not data or len(data) > TOKENIZER_MAX_BYTES or hashlib.sha256(data).hexdigest() != snapshot['sha256']:
        raise ValueError('tokenizer_artifact_changed')
    return data


def freeze_tokenizer():
    path = getattr(settings, 'MCP_RAG_INGESTION_TOKENIZER_FILE', '')
    if not path:
        return None
    snapshot = validate_tokenizer_snapshot({
        'source': settings.MCP_RAG_INGESTION_TOKENIZER_SOURCE,
        'revision': settings.MCP_RAG_INGESTION_TOKENIZER_REVISION,
        'sha256': settings.MCP_RAG_INGESTION_TOKENIZER_SHA256,
        'library_version': TOKENIZER_LIBRARY_VERSION})
    _tokenizer_bytes(path, snapshot)
    return snapshot


def copy_tokenizer(snapshot, directory, *, budget=None):
    data = _tokenizer_bytes(getattr(settings, 'MCP_RAG_INGESTION_TOKENIZER_FILE', ''), snapshot)
    target = Path(directory) / 'tokenizer.json'
    with target.open('xb') as stream:
        if budget is None:
            from operations.disk_space import VolumeWriteBudget
            with VolumeWriteBudget(directory, len(data)) as reservation:
                reservation.write(stream, data)
        else:
            budget.write(stream, data)
    target.chmod(0o400)


class PinnedTokenizer:
    def __init__(self, path, snapshot):
        self.snapshot = validate_tokenizer_snapshot(snapshot)
        data = _tokenizer_bytes(path, self.snapshot)
        try:
            if version('tokenizers') != TOKENIZER_LIBRARY_VERSION:
                raise ValueError('tokenizer_library_invalid')
            from tokenizers import Tokenizer
        except (ImportError, PackageNotFoundError) as error:
            raise ValueError('tokenizer_library_invalid') from error
        try:
            self.encoder = Tokenizer.from_str(data.decode('utf-8'))
            self.encoder.no_padding()
            self.encoder.no_truncation()
        except Exception as error:
            raise ValueError('tokenizer_artifact_invalid') from error

    def __call__(self, text):
        return self.encoder.encode(text, add_special_tokens=False).ids

    def source_windows(self, text, maximum, overlap):
        return [text[start:end] for start, end in self.source_spans(text, maximum, overlap)]

    def source_spans(self, text, maximum, overlap):
        if type(maximum) is not int or maximum < 1 or type(overlap) is not int or not 0 <= overlap < maximum:
            raise ValueError('tokenizer_window_invalid')
        encoding = self.encoder.encode(text, add_special_tokens=False)
        units = []
        for start, end in encoding.offsets:
            if not 0 <= start < end <= len(text):
                raise ValueError('tokenizer_offsets_invalid')
            # Several byte tokens can describe one Unicode character, or
            # overlap a preceding token. Keep that source span indivisible.
            if units and start < units[-1][1]:
                units[-1][1] = max(end, units[-1][1])
                units[-1][2] += 1
            else:
                units.append([start, end, 1])
        if not units:
            return [(0, len(text))] if text else []
        counts = [0]
        for _, _, count in units:
            counts.append(counts[-1] + count)
        windows, position, source_start = [], 0, 0
        while position < len(units):
            end_position = max(position + 1, bisect_right(counts, counts[position] + maximum) - 1)
            source_end = len(text) if end_position == len(units) else units[end_position - 1][1]
            # BPE counts can change at a new boundary. Measure the actual
            # substring; never rely on monotonic counts or decode token IDs.
            while end_position > position + 1 and len(self(text[source_start:source_end])) > maximum:
                end_position -= 1
                source_end = units[end_position - 1][1]
            windows.append((source_start, source_end))
            if end_position == len(units):
                break
            next_position = end_position
            if overlap:
                next_position = bisect_left(counts, counts[end_position] - overlap,
                                            position + 1, end_position)
                while next_position < end_position and len(self(text[units[next_position][0]:source_end])) > overlap:
                    next_position += 1
            source_start = units[next_position][0] if next_position < end_position else source_end
            position = next_position
        return windows


def text_size(text, config):
    tokenizer = (config or {}).get('_tokenizer')
    return len(tokenizer(text)) if tokenizer is not None else len(text)


def token_chunking_record(chunks, config, tokenizer):
    return {'unit': 'token', 'tokenizer': dict(config['tokenizer_snapshot']),
            'chunk_size': config['chunk_size'], 'chunk_overlap': config['chunk_overlap'],
            'counts': [{'chunk_id': chunk.chunk_id, 'tokens': len(tokenizer(chunk.text)),
                        'budget': config.get('parent_chunk_size', config['chunk_size'])
                                  if chunk.content_kind == 'parent' else config['chunk_size']} for chunk in chunks]}
