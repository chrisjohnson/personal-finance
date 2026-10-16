"""Tests for the atomic write used by every regenerated artifact.

A cron run can be killed at any instant — OOM, timeout, shutdown, a Ctrl-C on a
manual invocation. `Path.write_text` truncates then streams, so a kill halfway
through leaves a half-written file where a complete one used to be. For the
registry that means a document has stopped existing while its raw file remains
unreferenced; for a Beancount include it means a ledger that will not parse.
"""

from __future__ import annotations

import os

import pytest

from personal_finance.atomicio import atomic_write_text


def test_content_is_written(tmp_path):
    path = tmp_path / "x.yaml"
    atomic_write_text(path, "hello: 1\n")
    assert path.read_text() == "hello: 1\n"


def test_parent_directories_are_created(tmp_path):
    path = tmp_path / "a" / "b" / "c.yaml"
    atomic_write_text(path, "deep: true\n")
    assert path.exists()


def test_a_failed_write_leaves_the_previous_content_intact(tmp_path, monkeypatch):
    """The whole point. A crash mid-write must be indistinguishable from a crash
    before the write started — not leave a truncated file behind.

    Injected at `os.fsync`, which is the last moment before the rename: the temp
    file has been fully written, so this is exactly the state a kill one instruction
    earlier would leave. If the target survived it, it survives any earlier failure.
    """
    path = tmp_path / "record.yaml"
    atomic_write_text(path, "doc-id: d-original\n")

    def explode(*a, **kw):
        raise KeyboardInterrupt("killed mid-write")

    monkeypatch.setattr("os.fsync", explode)
    with pytest.raises(KeyboardInterrupt):
        atomic_write_text(path, "doc-id: d-corrupt\n")

    assert path.read_text() == "doc-id: d-original\n"


def test_no_temporary_file_is_left_behind_after_a_failure(tmp_path, monkeypatch):
    """A leftover temp file per failed run is a slow leak in a directory that is
    also scanned for registry records."""
    path = tmp_path / "record.yaml"
    atomic_write_text(path, "ok\n")

    def explode(*a, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr("os.fsync", explode)
    with pytest.raises(RuntimeError):
        atomic_write_text(path, "nope\n")
    assert [p.name for p in tmp_path.iterdir()] == ["record.yaml"]


def test_the_temp_file_lives_in_the_target_directory(tmp_path):
    """`os.replace` cannot cross a filesystem boundary; a temp file in /tmp would
    fail with EXDEV on any layout where the data root is its own mount."""
    path = tmp_path / "nested" / "x.yaml"
    seen = {}
    real = os.replace

    def spy(src, dst, *a, **kw):
        seen["src"] = src
        return real(src, dst, *a, **kw)

    os.replace = spy
    try:
        atomic_write_text(path, "content\n")
    finally:
        os.replace = real
    assert os.path.dirname(seen["src"]) == str(path.parent)


def test_repeated_writes_do_not_accumulate_files(tmp_path):
    path = tmp_path / "x.yaml"
    for i in range(20):
        atomic_write_text(path, f"i: {i}\n")
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_text() == "i: 19\n"
