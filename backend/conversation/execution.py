"""Persistent ownership of the request currently driving a conversation run."""

import logging
from datetime import timedelta
from threading import Event, Thread

from django.db import DatabaseError, close_old_connections, connections
from django.db.models.functions import Now
from django.utils import timezone

from agent_runtime.diagnostics import Fault, report_failure, request_id, trace_request

from .models import ConversationExecution


HEARTBEAT_SECONDS = 10
LEASE_SECONDS = 60
logger = logging.getLogger(__name__)


def stream_active(run):
    return run.status == 'running' and ConversationExecution.objects.filter(
        run_id=run.pk, generation=run.concurrency_generation, lease_expires_at__gt=Now()).exists()


def new_lease_expiration():
    return timezone.now() + timedelta(seconds=LEASE_SECONDS)


class ExecutionHeartbeat:
    def __init__(self, run_id, generation):
        self.run_id = run_id
        self.generation = generation
        self.owned = ConversationExecution.objects.filter(run_id=run_id, generation=generation)
        self.closed = Event()
        self.thread = None

    def start(self):
        self.thread = Thread(target=self._renew, args=(request_id(),),
                             name='conversation-execution-heartbeat', daemon=True)
        self.thread.start()

    def _renew(self, parent=None):
        with trace_request(parent):
            self._renew_until_closed()

    def _renew_until_closed(self):
        outage = False
        try:
            while not self.closed.wait(HEARTBEAT_SECONDS):
                close_old_connections()
                try:
                    if not self.owned.filter(lease_expires_at__gt=Now(), run__status='running',
                                             run__concurrency_generation=self.generation).update(
                            lease_expires_at=new_lease_expiration()):
                        return
                    outage = False
                except DatabaseError as error:
                    if not outage:
                        report_failure(Fault.DATABASE, error, run=self.run_id, logger=logger)
                    outage = True
                    close_old_connections()
        finally:
            connections.close_all()

    def finish(self, *, terminal=False):
        self.closed.set()
        try:
            # Release against the same database clock and precision used by
            # stream_active() and the conditional heartbeat. A client clock
            # ahead of the database must not keep a closed stream occupied.
            self.owned.update(lease_expires_at=Now())
            if terminal:
                # An explicit stop can commit while the old worker is closing.
                self.owned.exclude(checkpoint__has_key='stopped_turn').update(checkpoint={})
        except DatabaseError as error:
            # The clock expires the previous heartbeat even if the database
            # cannot record that this worker has already exited.
            report_failure(Fault.DATABASE, error, run=self.run_id, logger=logger)
