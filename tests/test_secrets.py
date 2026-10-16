"""Tests for secret handling.

The threat this module exists to stop is not a cryptographer's threat model. It is:
a secret ends up in the public repository, or a stage silently runs without one it
needed. Both are ordinary mistakes, and both are permanent once committed.
"""

from __future__ import annotations

import os
import stat

import pytest

from personal_finance import secrets
from personal_finance.bootstrap import run as bootstrap_run


@pytest.fixture
def seeded(roots):
    bootstrap_run(roots)
    return roots


def test_created_file_is_mode_0600(seeded):
    """Permissions are set at creation, not tightened afterwards. A file written
    world-readable and then chmod'd leaves a window, and on a shared machine that
    window is the exposure."""
    path, written = secrets.create_file(seeded)
    assert written
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_create_does_not_overwrite(seeded):
    path, _ = secrets.create_file(seeded)
    path.write_text("PF_AUDIT_API_KEY=real-value\n", encoding="utf-8")
    _, written = secrets.create_file(seeded)
    assert not written
    assert "real-value" in path.read_text(), "a template must not clobber a secret"


def test_the_file_is_ignored_by_the_private_repo(seeded):
    secrets.create_file(seeded)
    gitignore = (seeded.data / ".gitignore").read_text(encoding="utf-8")
    assert "secrets/" in gitignore


def test_parsing_does_not_execute_the_file(seeded):
    """The file is shell by convention but read by a parser, so a line containing
    command substitution is inert rather than run."""
    path, _ = secrets.create_file(seeded)
    path.write_text('PF_AUDIT_API_KEY=$(touch /tmp/leaked-by-parsing)\n', encoding="utf-8")
    value = secrets.resolve(seeded, "PF_AUDIT_API_KEY")
    assert value == "$(touch /tmp/leaked-by-parsing)"
    assert not os.path.exists("/tmp/leaked-by-parsing")


def test_quotes_are_stripped(seeded):
    path, _ = secrets.create_file(seeded)
    path.write_text('PF_AUDIT_API_KEY="sk-abc123"\n', encoding="utf-8")
    assert secrets.resolve(seeded, "PF_AUDIT_API_KEY") == "sk-abc123"


def test_comments_and_blanks_are_skipped(seeded):
    path, _ = secrets.create_file(seeded)
    path.write_text("# a comment\n\n  \nPF_AUDIT_API_KEY=x\n", encoding="utf-8")
    assert secrets.resolve(seeded, "PF_AUDIT_API_KEY") == "x"


def test_the_file_wins_over_the_environment(seeded, monkeypatch):
    """Cron's environment is minimal and is not an interactive shell's. A secret
    that works by hand and vanishes under cron is the failure this ordering
    prevents."""
    monkeypatch.setenv("PF_AUDIT_API_KEY", "from-environment")
    path, _ = secrets.create_file(seeded)
    path.write_text("PF_AUDIT_API_KEY=from-file\n", encoding="utf-8")
    assert secrets.resolve(seeded, "PF_AUDIT_API_KEY") == "from-file"


def test_environment_is_used_when_the_file_is_absent(seeded, monkeypatch):
    monkeypatch.setenv("PF_AUDIT_API_KEY", "from-environment")
    assert secrets.resolve(seeded, "PF_AUDIT_API_KEY") == "from-environment"


def test_status_display_never_contains_the_value(seeded):
    """The whole point of `pf secrets list` being safe to run in front of someone.
    Length is shown because "empty" and "truncated copy" are the real mistakes."""
    probe_value = "sk-proj-syntheticnotarealkey0123456789"
    path, _ = secrets.create_file(seeded)
    path.write_text(f"PF_AUDIT_API_KEY={probe_value}\n", encoding="utf-8")
    statuses = secrets.survey(seeded)
    rendered = "\n".join(s.display for s in statuses)
    assert probe_value not in rendered
    assert "syntheticnotarealkey" not in rendered
    assert f"{len(probe_value)} chars" in rendered
    assert "from file" in rendered


def test_a_missing_secret_is_reported_as_missing(seeded, monkeypatch):
    monkeypatch.delenv("PF_AUDIT_API_KEY", raising=False)
    statuses = secrets.survey(seeded)
    missing = [s for s in statuses if not s.present]
    assert missing and missing[0].source == "missing"


def test_loose_permissions_are_flagged(seeded):
    path, _ = secrets.create_file(seeded)
    os.chmod(path, 0o644)
    problem = secrets.permissions_problem(seeded)
    assert problem and "644" in problem


def test_correct_permissions_are_not_flagged(seeded):
    secrets.create_file(seeded)
    assert secrets.permissions_problem(seeded) is None


def test_a_tracked_secret_file_is_detected(seeded):
    """A `.gitignore` line is not proof. If the file was added before the rule, or
    force-added, it is in history and the ignore is decoration."""
    import subprocess

    path, _ = secrets.create_file(seeded)
    subprocess.run(["git", "-C", str(seeded.data), "add", "-f", str(path.relative_to(seeded.data))],
                   capture_output=True, check=False)
    tracked = secrets.tracked_anyway(seeded)
    assert tracked, "a force-added secret must be reported"
    assert "secrets/env" in tracked[0]


def test_an_untracked_secret_file_is_not_flagged(seeded):
    secrets.create_file(seeded)
    assert secrets.tracked_anyway(seeded) == []


def test_expected_variables_follow_the_audit_config(seeded):
    """Adding a model to config/audit.yaml must not require editing a list in
    source, or the check would silently stop covering the new variable."""
    (seeded.config / "audit.yaml").write_text(
        "version: 1\nllm:\n  model: m\n  api-key-env: PLAID_SOMETHING_KEY\n",
        encoding="utf-8")
    names = [n for n, _ in secrets.expected_variables(seeded)]
    assert "PLAID_SOMETHING_KEY" in names


def test_a_broken_audit_config_does_not_erase_the_baseline(seeded):
    (seeded.config / "audit.yaml").write_text("version: 1\nllm: [broken\n", encoding="utf-8")
    names = [n for n, _ in secrets.expected_variables(seeded)]
    assert "PF_AUDIT_API_KEY" in names


def test_template_mentions_every_expected_variable(seeded):
    text = secrets.template(seeded)
    for name, _ in secrets.expected_variables(seeded):
        assert f"{name}=" in text
