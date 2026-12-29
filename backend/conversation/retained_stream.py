"""Decouple one model stream from its first transport, retaining the DB lease."""
from contextlib import closing
from math import ceil
from queue import Empty, Queue
from threading import Event, Thread
from time import monotonic

from django.core.cache import caches
from django.db import connections

from agent_runtime.diagnostics import request_id, trace_request
from documents.read_binding import bind_document_reads


def _key(run):
    return f'qa-subscriber:{run.conversation_id}:{run.pk}:{int(run.created_at.timestamp()*1000000)}'


def subscriber_seen(run, grace):
    """Called only after owner, session and source checks. Never grants access."""
    try:
        caches['task_status'].set(_key(run), 1, timeout=ceil(grace))
    except Exception:
        pass  # The original socket and durable checkpoint do not depend on Redis.


class Lifespan(Event):
    def __init__(self, disconnected, key, grace):
        super().__init__()
        self.disconnected = disconnected
        self.key = key
        self.grace = grace
        self.started = False
        self.deadline = None

    def answer_started(self):
        # Provider retries belong to this answer and keep its original grace window.
        if not self.disconnected.is_set():
            self.started = True

    def is_set(self):
        if super().is_set():
            return True
        if not self.disconnected.is_set():
            return False
        if not self.started:
            self.set()
            return True
        now = monotonic()
        if self.deadline is None:
            self.deadline = now + self.grace
        if now < self.deadline:
            return False
        try:
            if caches['task_status'].get(self.key) == 1:
                self.deadline = now + min(.25, self.grace / 3)
                return False
        except Exception:
            pass
        self.set()
        return True

    def wait(self, timeout=None):
        until = None if timeout is None else monotonic() + timeout
        while not self.is_set():
            left = .1 if until is None else until - monotonic()
            if left <= 0:
                return False
            super().wait(min(.1, left))
        return True


def retained_execution(initial, grace, execute):
    """Keep the synchronous execution/ORM context confined to one worker.

    The attached reader receives the exact same persisted events with normal
    backpressure. After detach, the existing execution writes to its log only.
    Subsequent readers replay that log through the regular authorized view.
    """
    def stream(run_id, user, *, client, disconnected):
        signal = Lifespan(disconnected, _key(initial), grace)
        handoff, consumed = Queue(maxsize=1), Event()
        done = object()
        parent = request_id()

        def produce():
            from documents.workspace import reuse_qa_query
            try:
                with trace_request(parent), bind_document_reads(user), reuse_qa_query(user), closing(execute(
                        run_id, user, client=client, disconnected=signal)) as events:
                    for event in events:
                        if disconnected.is_set():
                            if signal.is_set():
                                return
                            continue
                        consumed.clear()
                        handoff.put(event)
                        while not disconnected.is_set() and not consumed.wait(.1):
                            pass
            except Exception as exc:
                if not disconnected.is_set():
                    handoff.put(exc)
                return
            finally:
                connections.close_all()
            if not disconnected.is_set():
                handoff.put(done)

        driver = Thread(target=produce, name='qa-stream-driver', daemon=True)
        driver.start()
        try:
            while not disconnected.is_set():
                try:
                    event = handoff.get(timeout=.25)
                except Empty:
                    if not driver.is_alive() and handoff.empty():
                        return
                    continue
                if event is done:
                    return
                if isinstance(event, Exception):
                    raise event
                yield event
                consumed.set()
        except GeneratorExit:
            disconnected.set()
            raise
        finally:
            consumed.set()

    return stream
