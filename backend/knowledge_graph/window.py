"""One wall clock for dispatch, active calls and the management view."""
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.utils.timezone import localtime, now

BEIJING = ZoneInfo('Asia/Shanghai')
SCHEDULE = '22:00–06:00 Asia/Shanghai'
PAUSE_REASONS = ('quiet_window_closed', 'graph_stopped', 'foreground_busy', 'foreground_unknown')


class Deferred(Exception):
    """Leave the last published graph intact and let the nightly scan retry."""


def seconds_left():
    current = localtime(now(), BEIJING)
    close_at = current.replace(hour=6, minute=0, second=0, microsecond=0)
    if current.hour >= 22:
        close_at += timedelta(days=1)
    return max(0, (close_at - current).total_seconds())


def require_open():
    if not seconds_left():
        raise Deferred('quiet_window_closed')
