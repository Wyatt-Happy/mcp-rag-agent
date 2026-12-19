"""Cooperative per-volume write reservations, not filesystem quotas.

All workers on a host must share one trusted, stable lock directory. External
writers and untrusted children still require deployment filesystem quotas.
"""
import errno
import os
import shutil
import stat
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings


class DiskSpaceError(RuntimeError):
    pass


def require_disk_space(directory, pending=0):
    floor = getattr(settings, 'MCP_RAG_DISK_FREE_FLOOR_BYTES', 256 * 1024 * 1024)
    if type(floor) is not int or floor < 1 or type(pending) is not int or pending < 0:
        raise DiskSpaceError('disk_space_unavailable')
    try:
        usage = shutil.disk_usage(directory)
        if (type(usage.free) is not int or type(usage.total) is not int
                or not 0 <= usage.free <= usage.total or usage.total <= 0):
            raise DiskSpaceError('disk_space_unavailable')
        if usage.free < floor + pending:
            raise DiskSpaceError('disk_space_exhausted')
    except OSError as error:
        raise DiskSpaceError('disk_space_unavailable') from error


class VolumeWriteBudget:
    """Reserve remaining capacity; only ledger changes hold the volume lock.

    Linux leases use kernel locks, including supervised children, not TTLs.
    Windows keeps the existing conservative single-writer implementation.
    Bytes count all writes, including rewrites, conservatively. Existing files
    are already charged by disk_usage. Closing a budget never deletes data.
    """
    def __init__(self, directory, maximum):
        if type(maximum) is not int or maximum < 1:
            raise DiskSpaceError('disk_space_unavailable')
        try:
            self.directory = Path(directory).resolve(strict=True)
            self.volume = self.directory.stat().st_dev
            if not self.directory.is_dir() or self.volume <= 0:
                raise DiskSpaceError('disk_space_unavailable')
        except (OSError, ValueError, TypeError) as error:
            raise DiskSpaceError('disk_space_unavailable') from error
        self.maximum = maximum
        self.used = 0
        self.descriptor = None
        self.lock_path = None
        self.lease_descriptor = None
        self.lease_path = None
        self._recorded_used = None

    @staticmethod
    def _verify(descriptor, path):
        opened = os.fstat(descriptor)
        current = path.lstat()
        if (not stat.S_ISREG(current.st_mode) or current.st_nlink != 1
                or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)):
            raise DiskSpaceError('disk_space_unavailable')

    @classmethod
    def _open(cls, path, *, exclusive=False):
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT
            | (os.O_EXCL if exclusive else 0) | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        try:
            cls._verify(descriptor, path)
            return descriptor
        except BaseException:
            os.close(descriptor)
            raise

    @contextmanager
    def _coordinated(self):
        import fcntl
        deadline = time.monotonic() + .5
        while True:
            try:
                fcntl.flock(self.descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as error:
                if error.errno not in (errno.EACCES, errno.EAGAIN):
                    raise DiskSpaceError('disk_space_unavailable') from error
                if time.monotonic() >= deadline:
                    raise DiskSpaceError('disk_space_busy') from error
                time.sleep(.005)
        try:
            self._verify(self.descriptor, self.lock_path)
            yield
        finally:
            fcntl.flock(self.descriptor, fcntl.LOCK_UN)

    def _record_remaining(self):
        self._verify(self.lease_descriptor, self.lease_path)
        if self._recorded_used == self.used:
            return
        raw = str(self.maximum - self.used).encode('ascii')
        os.lseek(self.lease_descriptor, 0, os.SEEK_SET)
        if os.write(self.lease_descriptor, raw) != len(raw):
            raise DiskSpaceError('disk_space_write_failed')
        os.ftruncate(self.lease_descriptor, len(raw))
        # Kernel-visible accounting is enough: a host crash drops all leases.
        # Persisting this temporary record for every 64 KiB adds no recovery proof.
        self._recorded_used = self.used

    def _reserved(self):
        """Called only with the short coordinator lock held."""
        import fcntl
        remaining = 0
        # scan active writers on this host; no database or broker state.
        for path in self.lock_path.parent.glob(f'volume-{self.volume}-*.lease'):
            descriptor = self._open(path)
            try:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as error:
                    if error.errno not in (errno.EACCES, errno.EAGAIN):
                        raise
                    if os.fstat(descriptor).st_size > 64:
                        raise DiskSpaceError('disk_space_unavailable')
                    os.lseek(descriptor, 0, os.SEEK_SET)
                    raw = os.read(descriptor, 65)
                    if not raw or not raw.isdigit():
                        raise DiskSpaceError('disk_space_unavailable')
                    remaining += int(raw)
                else:
                    # No parent or inherited child owns this unique lease.
                    self._verify(descriptor, path)
                    path.unlink()
            finally:
                os.close(descriptor)
        return remaining

    def __enter__(self):
        try:
            root = getattr(settings, 'MCP_RAG_DISK_LOCK_ROOT', '')
            if not root:
                if not getattr(settings, 'LOCAL_MODE', False):
                    raise DiskSpaceError('disk_space_unavailable')
                root = Path(settings.MCP_RAG_OBJECT_ROOT) / '.write-locks'
            root = Path(root)
            if not root.is_absolute():
                raise DiskSpaceError('disk_space_unavailable')
            root.mkdir(parents=True, exist_ok=True)
            if root.resolve() != root.absolute():
                raise DiskSpaceError('disk_space_unavailable')
            path = root / f'volume-{self.volume}.lock'
            self.lock_path = path
            self.descriptor = self._open(path)
            # Never unlink/replace a lock: another process may still hold it.
            try:
                if os.name == 'nt':
                    import msvcrt
                    msvcrt.locking(self.descriptor, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    with self._coordinated():
                        require_disk_space(self.directory, self._reserved() + self.maximum)
                        self.lease_path = root / f'volume-{self.volume}-{uuid.uuid4().hex}.lease'
                        self.lease_descriptor = self._open(self.lease_path, exclusive=True)
                        fcntl.flock(self.lease_descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        self._record_remaining()
            except OSError as error:
                raise DiskSpaceError('disk_space_busy' if error.errno in (
                    errno.EACCES, errno.EAGAIN) else 'disk_space_unavailable') from error
            self.check()
            return self
        except OSError as error:
            self.close()
            raise DiskSpaceError('disk_space_unavailable') from error
        except (TypeError, ValueError) as error:
            self.close()
            raise DiskSpaceError('disk_space_unavailable') from error
        except BaseException:
            self.close()
            raise

    def check(self, pending=0, *, observed=None):
        if self.descriptor is None:
            raise DiskSpaceError('disk_space_unavailable')
        try:
            self._verify(self.descriptor, self.lock_path)
            if self.directory.stat().st_dev != self.volume:
                raise DiskSpaceError('disk_space_unavailable')
        except OSError as error:
            raise DiskSpaceError('disk_space_unavailable') from error
        if observed is not None:
            if type(observed) is not int or observed < 0:
                raise DiskSpaceError('disk_space_unavailable')
            self.used = max(self.used, observed)
        if type(pending) is not int or pending < 0 or self.used + pending > self.maximum:
            raise DiskSpaceError('disk_space_limit')
        try:
            if os.name == 'nt':
                require_disk_space(self.directory, self.maximum - self.used)
            else:
                with self._coordinated():
                    self._record_remaining()
                    require_disk_space(self.directory, self._reserved())
        except OSError as error:
            raise DiskSpaceError('disk_space_unavailable') from error

    def child_pass_fds(self):
        """Retain only the capacity lease if a supervised Linux parent dies."""
        if os.name == 'nt':
            return ()
        if self.lease_descriptor is None:
            raise DiskSpaceError('disk_space_unavailable')
        self._verify(self.lease_descriptor, self.lease_path)
        return (self.lease_descriptor,)

    def write(self, stream, data):
        try:
            if os.fstat(stream.fileno()).st_dev != self.volume:
                raise DiskSpaceError('disk_space_unavailable')
        except OSError as error:
            raise DiskSpaceError('disk_space_unavailable') from error
        total = 0
        data = memoryview(data)
        while total < len(data):
            piece = data[total:total + 65536]
            self.check(len(piece))
            try:
                written = stream.write(piece)
                if type(written) is not int or written <= 0 or written > len(piece):
                    raise DiskSpaceError('disk_space_write_failed')
                stream.flush()
            except OSError as error:
                raise DiskSpaceError('disk_space_exhausted' if error.errno in (
                    errno.ENOSPC, errno.EDQUOT) else 'disk_space_write_failed') from error
            total += written
            self.used += written
            self.check()
        return total

    def close(self):
        if self.lease_descriptor is not None:
            descriptor, self.lease_descriptor = self.lease_descriptor, None
            # Never unlink here: an inherited child may still hold this lease.
            os.close(descriptor)
        if self.descriptor is not None:
            descriptor, self.descriptor = self.descriptor, None
            os.close(descriptor)

    def __exit__(self, *exc):
        self.close()


class BudgetedWriter:
    """File proxy covering ZIP headers, compressed writes and central directory."""
    def __init__(self, stream, budget):
        self.stream = stream
        self.budget = budget

    def write(self, data):
        return self.budget.write(self.stream, data)

    def __getattr__(self, name):
        return getattr(self.stream, name)
