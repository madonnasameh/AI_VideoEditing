"""Exclusive lock for one cache entry, safe across threads and across processes.

Two layers:

1. an in-process :class:`threading.Lock` per lock file (so threads exclude each other regardless of how the
   OS treats several handles to one file in one process);
2. an OS advisory lock on the lock file (``flock`` on POSIX, ``msvcrt.locking`` on Windows) so separate
   worker processes exclude each other.

The OS releases the advisory lock when the process dies, including SIGKILL and power loss, so a crashed
generator can never leave the entry locked forever. That is why this is not a ``O_EXCL`` lock file with
a PID inside: such files go stale and have to be cleaned up with racy liveness checks. The lock file
itself is never deleted (deleting it would let two processes lock two different inodes).

Not reentrant. Callers take locks in one global order (probe before derive) to avoid deadlock.
"""

from __future__ import annotations

import contextlib
import os
import sys
import threading
import time
from pathlib import Path
from types import TracebackType

from backend.services.media.cache_errors import CacheLockTimeout

if sys.platform == "win32":  # pragma: no cover - exercised on Windows only
    import msvcrt

    def _os_try_lock(fd: int) -> bool:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined]
        except OSError:
            return False
        return True

    def _os_unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        with contextlib.suppress(OSError):
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)  # type: ignore[attr-defined]

else:
    import errno
    import fcntl

    def _os_try_lock(fd: int) -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EWOULDBLOCK, errno.EAGAIN, errno.EACCES):
                return False
            raise
        return True

    def _os_unlock(fd: int) -> None:
        with contextlib.suppress(OSError):
            fcntl.flock(fd, fcntl.LOCK_UN)


_registry_guard = threading.Lock()
_thread_locks: dict[str, threading.Lock] = {}


def _thread_lock_for(path: Path) -> threading.Lock:
    key = os.path.normcase(str(path))
    with _registry_guard:
        lock = _thread_locks.get(key)
        if lock is None:
            lock = _thread_locks[key] = threading.Lock()
        return lock


class FileLock:
    """``with FileLock(path, timeout_s=...):`` or explicit ``try_acquire()`` / ``release()``."""

    def __init__(
        self, path: Path, *, timeout_s: float = 60.0, poll_interval_s: float = 0.05
    ) -> None:
        self.path = Path(path)
        self.timeout_s = timeout_s
        self.poll_interval_s = poll_interval_s
        self._thread_lock = _thread_lock_for(self.path)
        self._fd: int | None = None

    @property
    def held(self) -> bool:
        return self._fd is not None

    def _open(self) -> int:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        if sys.platform == "win32" and os.fstat(fd).st_size == 0:  # pragma: no cover
            os.write(fd, b"\0")  # give the locked byte range something to cover
        return fd

    def try_acquire(self) -> bool:
        """Take the lock if it is free right now. Never blocks."""
        if self._fd is not None:
            raise RuntimeError("lock is not reentrant")
        if not self._thread_lock.acquire(blocking=False):
            return False
        fd: int | None = None
        try:
            fd = self._open()
            if not _os_try_lock(fd):
                os.close(fd)
                self._thread_lock.release()
                return False
        except BaseException:
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)
            self._thread_lock.release()
            raise
        self._fd = fd
        return True

    def acquire(self) -> None:
        """Wait up to ``timeout_s`` for the lock; raise :class:`CacheLockTimeout` otherwise."""
        deadline = time.monotonic() + self.timeout_s
        delay = self.poll_interval_s
        while not self.try_acquire():
            if time.monotonic() >= deadline:
                raise CacheLockTimeout(
                    detail=f"waited {self.timeout_s}s for {self.path.name}"
                )
            time.sleep(delay)
            delay = min(delay * 1.5, 0.5)

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            _os_unlock(fd)
        finally:
            with contextlib.suppress(OSError):
                os.close(fd)
            self._thread_lock.release()

    def __enter__(self) -> FileLock:
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()
