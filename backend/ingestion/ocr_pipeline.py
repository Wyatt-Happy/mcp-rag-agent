"""Bounded scheduling for independent source-bound local OCR jobs."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from django.db import connections


def ordered_parts(parts, run, *, parallel, busy=None):
    if not parallel or len(parts) < 2:
        return [run(part) for part in parts]

    def worker(part):
        try:
            return run(part)
        finally:
            # A worker never borrows the caller's ORM connection or transaction.
            connections.close_all()

    results = [None] * len(parts)
    remaining = iter(enumerate(parts))
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix='local-ocr') as pool:
        pending = {}
        while True:
            # Never cancel existing submissions on new query arrival. Admit
            # one at a time until foreground traffic or memory pressure subsides.
            capacity = 1 if busy and busy() else 2
            while len(pending) < capacity:
                item = next(remaining, None)
                if item is None:
                    break
                idx, part = item
                pending[pool.submit(worker, part)] = idx
            if not pending:
                return results
            finished, _ = wait(pending, return_when=FIRST_COMPLETED)
            # Stop scheduling on error. Already submitted work must finish its
            # receipt handling before the source directory can be removed.
            for future in finished:
                results[pending.pop(future)] = future.result()
