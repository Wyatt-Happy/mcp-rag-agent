"""Optional bounded short-paragraph batching in the isolated TXT parser."""
import os
from pathlib import Path
import sys

from .tokenization import PinnedTokenizer, token_chunking_record


MIN_BYTES = 128 * 1024
_BATCH_BYTES = 128 * 1024
_cpu_count = getattr(os, 'process_cpu_count', os.cpu_count)


def _two_cpus():
    """Respect process affinity and the container CPU quota in addition to host load."""
    try:
        if (_cpu_count() or 1) < 2:
            return False
        if sys.platform != 'linux':
            return True
        if len(os.sched_getaffinity(0)) < 2:
            return False
        try:
            quota, period = Path('/sys/fs/cgroup/cpu.max').read_text(encoding='ascii').split()
        except FileNotFoundError:
            cpu = Path('/sys/fs/cgroup/cpu')
            quota = (cpu / 'cpu.cfs_quota_us').read_text(encoding='ascii').strip()
            period = (cpu / 'cpu.cfs_period_us').read_text(encoding='ascii').strip()
            if quota == '-1':
                quota = 'max'
        return int(period) > 0 and (quota == 'max' or int(quota) >= 2 * int(period))
    except (OSError, ValueError):
        return False


def allow_batch(config, size):
    if (not config or not config.get('tokenizer_snapshot') or config.get('parent_chunk_size') is not None
            or size < MIN_BYTES or not _two_cpus()):
        return False
    from .pipeline_pressure import interactive_busy
    return not interactive_busy()


def _batches(items, get_text):
    """At most 128 short strings or 128 KiB. A long unit keeps the serial path."""
    pending, total = [], 0
    for item in items:
        text = get_text(item)
        size = len(text.encode('utf-8')) if len(text) <= _BATCH_BYTES else len(text)
        if pending and (len(pending) >= 128 or total + size > _BATCH_BYTES):
            yield pending
            pending, total = [], 0
        pending.append(item)
        total += size
    if pending:
        yield pending


class TextTokenizer(PinnedTokenizer):
    def batch_text_units(self, units, maximum):
        # A short unit yields precisely one original source window. Keep tables,
        # oversized paragraphs and any overlapping windows on the full algorithm.
        limit = min(maximum * 4, _BATCH_BYTES // 4)
        for batch in _batches(units, lambda row: row[0]):
            texts = [text for text, table in batch if not table and len(text) <= limit]
            results = iter(self.encoder.encode_batch(texts, add_special_tokens=False) if texts else ())
            for text, table in batch:
                fits = False
                if not table and len(text) <= limit:
                    encoded = next(results)
                    fits = len(encoded.ids) <= maximum
                    if fits and not all(0 <= start < end <= len(text) for start, end in encoded.offsets):
                        raise ValueError('tokenizer_offsets_invalid')
                yield text, table, fits

    def counts(self, chunks, config):
        record = token_chunking_record([], config, self)
        for group in _batches(chunks, lambda chunk: chunk.text):
            if len(group) == 1:
                record['counts'].extend(token_chunking_record(group, config, self)['counts'])
                continue
            encoded = self.encoder.encode_batch_fast([chunk.text for chunk in group], add_special_tokens=False)
            record['counts'].extend(
                {'chunk_id': chunk.chunk_id, 'tokens': len(result.ids), 'budget': config['chunk_size']}
                for chunk, result in zip(group, encoded, strict=True))
        return record
