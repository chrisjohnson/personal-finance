"""One writer at a time, across processes.

Nothing in Plaid's API stops two fetchers sharing one data directory (the cursor is just a
bookmark in ``state/``), and nothing in this package used to either. Every operation that
writes now holds an exclusive ``flock`` on ``<state dir>/.lock`` for its duration.

It never waits: a second writer fails at once with :class:`Busy` ("another run is in progress")
instead of queueing behind a long sync. That keeps a cron run from piling up behind a stuck
one, and the cron's own failure is the alert. The lock is reentrant within a thread (the CLI
takes it, the engine functions it calls may take it again) and exclusive between threads, so
the web server's request threads exclude each other as well as other processes.

The kernel drops the lock when the process dies, so a crash cannot leave a stale lock behind.
``flock`` is advisory and works between processes on one node or on a local filesystem; do
not point two machines at one NFS directory and rely on it.
"""
from __future__ import annotations

import fcntl
import os
import threading
from contextlib import contextmanager
from pathlib import Path

from . import config


class Busy(RuntimeError):
    """Another run holds the data lock."""


_thread_lock = threading.RLock()
_depth = 0
_fd: int | None = None


def lock_path() -> Path:
    return config.STATE_DIR / ".lock"


@contextmanager
def data_lock():
    global _depth, _fd
    if not _thread_lock.acquire(blocking=False):
        raise Busy("another operation is in progress in this process")
    try:
        if _depth == 0:
            path = lock_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                raise Busy("another run is in progress (the data lock is held); "
                           "try again when it finishes") from None
            _fd = fd
        _depth += 1
        try:
            yield
        finally:
            _depth -= 1
            if _depth == 0 and _fd is not None:
                try:
                    fcntl.flock(_fd, fcntl.LOCK_UN)
                finally:
                    os.close(_fd)
                    _fd = None
    finally:
        _thread_lock.release()
