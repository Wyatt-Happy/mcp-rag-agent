"""One extraction owns a bounded set of workers and their Django connections."""
from concurrent.futures import Future
from queue import SimpleQueue
from threading import Thread

from django.db import connections


class BatchWorkers:
    """Close thread-local resources in the thread that created them.

    The coordinator admits at most one task per worker. It keeps the lease,
    checkpoints and publication on its own connection, never on these threads.
    """

    def __init__(self, size, stop):
        self.stop = stop
        self.pending = SimpleQueue()
        self.threads = [Thread(target=self._serve, name=f'mra-graph-batch-{index}') for index in range(size)]

    def __enter__(self):
        try:
            for thread in self.threads:
                thread.start()
        except BaseException:
            self._close()
            raise
        return self

    def __exit__(self, *exc):
        self._close()

    def _close(self):
        self.stop.set()
        for _ in self.threads:
            self.pending.put(None)
        for thread in self.threads:
            if thread.ident is not None:
                thread.join()

    def submit(self, function, *args, **kwargs):
        future = Future()
        self.pending.put((future, function, args, kwargs))
        return future

    def _serve(self):
        try:
            while (job := self.pending.get()) is not None:
                future, function, args, kwargs = job
                if self.stop.is_set():
                    future.cancel()
                if future.set_running_or_notify_cancel():
                    try:
                        future.set_result(function(*args, **kwargs))
                    except BaseException as error:
                        future.set_exception(error)
                del job, function, future, args, kwargs
        finally:
            connections.close_all()
