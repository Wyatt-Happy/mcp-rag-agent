"""Observable milestones for one automatic publication claim."""
from time import monotonic

from django.core.cache import caches
from django.utils import timezone
from redis.exceptions import RedisError


_read_retry_after = 0.0


def pending_index_nodes():
    return [
        dict(key=key, status='pending', started_at=None, finished_at=None,
             completed_units=None, total_units=None, reason_code=None)
        for key in ('embedding', 'index_write', 'index_verify')
    ]


def _cache_key(event):
    return f'upload-index-nodes:{event.pk}:{event.attempts}:{event.claim_token}'


class PublicationProgress:
    def __init__(self, event):
        self.event = event
        self.nodes = {node['key']: node for node in pending_index_nodes()}
        self.next_cache_write = 0.0

    def update(self, key, status, *, completed_units=None, total_units=None):
        node = self.nodes[key]
        previous_status = node['status']
        now = timezone.now()
        node['status'] = status
        if status == 'running' and previous_status != 'running':
            node['started_at'] = now.isoformat()
        if status in {'completed', 'skipped'}:
            node['finished_at'] = now.isoformat()
        if completed_units is not None:
            node['completed_units'] = completed_units
        if total_units is not None:
            node['total_units'] = total_units
        # Renew the observable snapshot at stage boundaries and throttle batch
        # updates. The database claim and publication remain the source of truth.
        clock = monotonic()
        if previous_status != status or clock >= self.next_cache_write:
            remaining = (self.event.locked_until - now).total_seconds()
            if remaining > 0:
                self.next_cache_write = clock + 0.5
                try:
                    caches['task_status'].set(_cache_key(self.event), list(self.nodes.values()), remaining)
                except (RedisError, OSError):
                    self.next_cache_write = clock + 3

    def finish(self, code=''):
        nodes = [node.copy() for node in self.nodes.values()]
        for node in nodes:
            if node['status'] != 'running':
                continue
            if code or node['key'] == 'index_verify':
                node.update(status='failed' if code else 'completed',
                            finished_at=timezone.now().isoformat(), reason_code=code or None)
            else:
                node.update(status='pending', started_at=None)
        return nodes


def _live_snapshot(event):
    global _read_retry_after
    if monotonic() < _read_retry_after:
        return None
    try:
        return caches['task_status'].get(_cache_key(event))
    except (RedisError, OSError):
        _read_retry_after = monotonic() + 3
        return None


def project_index_nodes(event, *, qa_ready, verification=None):
    nodes = pending_index_nodes()
    if event is not None:
        if (event.status == 'processing' and event.claim_token
                and event.locked_until is not None and event.locked_until > timezone.now()):
            nodes = _live_snapshot(event) or nodes
        elif event.status in {'completed', 'failed'}:
            # Read-time verification changes the projection, not the receipt.
            nodes = [node.copy() for node in event.payload.get('index_nodes', nodes)]
        elif event.status == 'pending':
            nodes[0]['status'] = 'queued'

    if event is None or event.status == 'completed':
        if qa_ready:
            for node in nodes:
                if node['status'] == 'pending':
                    node['status'] = 'completed'
        elif verification is not None:
            if event is not None:
                for node in nodes[:2]:
                    if node['status'] == 'pending':
                        node['status'] = 'completed'
            nodes[2].update(status='running', finished_at=None, completed_units=verification.get('verified'),
                            total_units=verification.get('total'))
        else:
            nodes[2] = pending_index_nodes()[2]
    return nodes
