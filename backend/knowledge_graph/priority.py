"""Admit a graph request only when no interactive request owns the model."""
from datetime import timedelta
from threading import Event, Lock

from django.db import DatabaseError, connection, transaction
from django.db.models import Exists, OuterRef, Q
from django.db.models.functions import Now

from model_gateway.gateway import GenerationStop
from .window import Deferred, require_open

POLL_SECONDS = 1
MAX_PROBE_FAILURES = 3


def foreground_active():
    """Read only activity, without binding a user or fetching a prompt."""
    from conversation.execution import LEASE_SECONDS
    from conversation.models import ConversationClarification, ConversationExecution, ConversationRun

    fresh = Now() - timedelta(seconds=LEASE_SECONDS)
    resumed = ConversationClarification.objects.filter(run_id=OuterRef('pk'), state='answered',
                                                       answered_at__gt=fresh)
    live = ConversationExecution.objects.filter(run_id=OuterRef('pk'),
        generation=OuterRef('concurrency_generation'), lease_expires_at__gt=Now())
    runs = ConversationRun.objects.filter(
        (Q(status='queued') & (Q(created_at__gt=fresh) | Exists(resumed))) |
        (Q(status='running') & Exists(live)))
    if connection.vendor != 'postgresql':
        return runs.exists()
    # No RLS bypass or claims on a user's behalf. A filtered view of activity
    # must not be mistaken for an idle node. Limit only a stand-alone probe.
    nested = connection.in_atomic_block
    with transaction.atomic():
        with connection.cursor() as cursor:
            if not nested:
                cursor.execute("SET LOCAL statement_timeout = '1500ms'")
            cursor.execute("SELECT row_security_active(%s::regclass) OR row_security_active(%s::regclass) "
                           "OR row_security_active(%s::regclass)",
                           [model._meta.db_table for model in
                            (ConversationRun, ConversationExecution, ConversationClarification)])
            if cursor.fetchone()[0]:
                raise Deferred('foreground_unknown')
        return runs.exists()


def wait_for_foreground(stop=None):
    """Keep the same batch in memory while waiting, never sleep in a probe transaction."""
    stop = stop if stop is not None else Event()
    errors = 0
    while not stop.is_set():
        require_open()
        try:
            busy = foreground_active()
        except DatabaseError:
            errors += 1
            if errors >= MAX_PROBE_FAILURES:
                raise Deferred('foreground_unknown') from None
        else:
            errors = 0
            if not busy and not stop.is_set():
                return
        # A single nightly dispatch must survive long interactive sessions.
        # No model connection is open here. The wall clock and owner can stop us.
        stop.wait(POLL_SECONDS)
    raise Deferred('graph_stopped')


class GraphGate:
    """One sampler per extraction, never hold the gate during generation."""

    def __init__(self, *, access=None):
        self.access = access
        self.stop = GenerationStop()
        self.lock = Lock()

    def wait(self):
        with self.lock:
            try:
                wait_for_foreground(self.stop)
                require_open()
            except Deferred:
                self.stop.set()
                raise
