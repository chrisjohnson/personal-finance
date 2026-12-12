"""Crash-safe file writes: write a temp file, fsync it, then rename into place.

A reader (or the next run after a crash) sees the old file or the new one, never half of one.
Temp names start with ``.tmp-`` so they never match the raw log's ``sync-*.jsonl`` glob.
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path


def _tmp(path: Path, text: str, mode: int) -> str:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
    except BaseException:
        os.unlink(tmp)
        raise
    return tmp


def _fsync_dir(path: Path) -> None:
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_text(path: Path, text: str, mode: int = 0o600) -> None:
    """Replace ``path`` atomically."""
    path = Path(path)
    tmp = _tmp(path, text, mode)
    try:
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise
    _fsync_dir(path)


def create_text(path: Path, text: str, mode: int = 0o600) -> bool:
    """Create ``path`` atomically with its full content, or return False if it exists
    (the existing file is never touched)."""
    path = Path(path)
    tmp = _tmp(path, text, mode)
    try:
        os.link(tmp, path)
    except FileExistsError:
        return False
    finally:
        os.unlink(tmp)
    _fsync_dir(path)
    return True
