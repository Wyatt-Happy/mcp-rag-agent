"""Admission hints for optional local work. Not a replacement for hard resource limits."""
from pathlib import Path
from threading import Lock
from time import monotonic
from django.db import DatabaseError

_lock = Lock()
_until = 0.0
_busy = True


def _sample():
    from conversation.models import ConversationRun
    # Spark: host MemAvailable includes the common CPU / GPU pool. Reserve the
    # final 5 GiB for the host and back off before getting near this guard.
    try:
        with Path('/proc/meminfo').open('r', encoding='ascii') as stream:
            for line in stream:
                if line.startswith('MemAvailable:'):
                    if int(line.split()[1]) < 10 * 1024 * 1024:
                        return True
                    break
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
