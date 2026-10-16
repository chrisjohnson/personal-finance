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
from personal_finance.bootstrap import run as bootstrap_run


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


def test_a_run_killed_mid_generation_leaves_no_partial_file(tmp_path, monkeypatch):
    """The property the atomic writes exist for.

    Generation writes several files in sequence. A kill partway through must leave
    every file either at its previous complete content or at its new complete
    content — never a truncated include that makes the whole ledger unparseable
    until the next run happens to rewrite the same path.
    """
    from personal_finance import atomicio

    target = tmp_path / "generated"
    names = [f"balances/{i}.beancount" for i in range(6)]
    for name in names:
        atomic_write_text(target / name, f"OLD {name}\n" + ("x" * 2000) + "\n")
    before = {target / n: (target / n).read_text() for n in names}

    calls = {"n": 0}
    real = atomicio.os.replace

    def flaky(src, dst, *a, **kw):
        calls["n"] += 1
        if calls["n"] > 2:          # die on the third file
            raise KeyboardInterrupt("killed mid-run")
        return real(src, dst, *a, **kw)

    monkeypatch.setattr(atomicio.os, "replace", flaky)
    with pytest.raises(KeyboardInterrupt):
        for name in names:
            atomic_write_text(target / name, f"NEW {name}\n")

    after = {target / n: (target / n).read_text() for n in names}
    assert set(after) == set(before)
    for path, content in after.items():
        # Each file is exactly one complete version — the old one, or the new one.
        assert content in (before[path], f"NEW {path.relative_to(target)}\n"), \
            f"{path.name} holds a partial mixture"
    # Two renames completed, the third was attempted and died — so the batch is
    # genuinely half-done, which is the state under test.
    assert calls["n"] == 3, calls["n"]
    assert not list(target.rglob("*.tmp")) and not [p for p in target.rglob(".*")
                                                    if p.name.endswith(".tmp")]
