"""Admission hints for optional local work. Not a replacement for hard resource limits."""
from pathlib import Path
from threading import Lock
from time import monotonic

from django.conf import settings
from django.db import DatabaseError

_lock = Lock()
_until = 0.0
_busy = True


def _sample():
    from conversation.models import ConversationRun
    # Spark reports the shared CPU/GPU pool once. Only gate speculative work
    # and extra lanes. The first OCR lane must still make progress.
    try:
        with Path('/proc/meminfo').open('r', encoding='ascii') as stream:
            for line in stream:
                if line.startswith('MemAvailable:'):
                    fields = line.split()
                    if len(fields) != 3 or fields[2] != 'kB' or not fields[1].isdecimal():
                        return True
                    if int(fields[1]) <= settings.MCP_RAG_PIPELINE_RESERVE_GIB * 1024 * 1024:
                        return True
                    break
            else:
                return True
    except FileNotFoundError:
        pass
    return ConversationRun.objects.filter(status__in=(
        ConversationRun.Status.QUEUED, ConversationRun.Status.RUNNING)).exists()


def interactive_busy():
    """Sample at most once a second, including across simultaneous OCR workers."""
    global _until, _busy
    with _lock:
        if monotonic() >= _until:
            try:
                _busy = _sample()
            except (OSError, ValueError, DatabaseError):
                _busy = True
            _until = monotonic() + 1
        return _busy
