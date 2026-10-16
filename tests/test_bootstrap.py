"""Tests for `pf bootstrap`.

The two properties that matter most are idempotency — running it twice must
change nothing, because §13 makes "regenerating from unchanged inputs produces
no diff" an invariant and the bootstrap is the first regeneration anyone runs —
and the refusal to write into a repository whose public/private boundary is
broken.
"""

from __future__ import annotations

import subprocess

from personal_finance import layout
from personal_finance.bootstrap import run as bootstrap_run
from personal_finance.preflight import failed


def test_creates_every_directory_in_the_layout(roots):
    report, checks = bootstrap_run(roots)
    assert not failed(checks), [c.detail for c in checks if not c.ok]
    for entry in layout.LAYOUT.entries:
        path = roots.data / entry.path.rstrip("/")
        assert path.exists(), f"{entry.path} was not created"


def test_creates_the_files_the_spec_lays_out(roots):
    bootstrap_run(roots)
    for name in (
        "documents",
        "extracted",
        "config",
        "config/rules",
        "config/overrides",
        "ledger",
        "ledger/generated/transactions",
        "ledger/generated/balances",
        "ledger/generated/documents",
        "ledger/generated/prices",
        "ledger/generated/synthetic",
        "ledger/manual",
        "tax",
        "inbox",
        "raw",
        "derived",
    ):
        assert (roots.data / name).is_dir(), f"missing data/{name}"
    for name in ("household.yaml", "accounts.yaml", "employers.yaml", "plaid.yaml"):
        assert (roots.config / name).exists(), f"missing config/{name}"


def test_second_run_changes_nothing(roots):
    first, _ = bootstrap_run(roots)
    assert first.changed, "first run should create something"
    before = {p: p.stat().st_mtime_ns for p in roots.data.rglob("*") if p.is_file()}

    second, _ = bootstrap_run(roots)
    assert not second.changed, second.created_files + second.created_dirs
    assert "nothing to do" in second.render()

    after = {p: p.stat().st_mtime_ns for p in roots.data.rglob("*") if p.is_file()}
    assert before == after, "re-running the bootstrap touched files"


def test_dry_run_writes_nothing(roots):
    report, _ = bootstrap_run(roots, dry_run=True)
    assert report.created_files, "dry run should still report its plan"
    assert not roots.data.exists() or list(roots.data.iterdir()) == []


def test_data_root_becomes_its_own_git_repository(roots):
    bootstrap_run(roots)
    assert (roots.data / ".git").exists()
    top = subprocess.run(
        ["git", "-C", str(roots.data), "rev-parse", "--show-toplevel"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert top == str(roots.data)


def test_private_gitignore_excludes_the_unversioned_tiers(roots):
    bootstrap_run(roots)
    text = (roots.data / ".gitignore").read_text(encoding="utf-8")
    for entry in ("inbox/", "raw/", "derived/", "secrets/"):
        assert entry in text

    # Prove it functionally, not textually: a file under raw/ must be ignored.
    # `secrets/` matters as much as the tiers: one `git add -A` would put a key in
    # permanent history, where the only fix is a force-push and a rotation.
    (roots.data / "secrets").mkdir(parents=True, exist_ok=True)
    (roots.data / "secrets" / "env").write_text("PF_AUDIT_API_KEY=x\n", encoding="utf-8")
    assert subprocess.run(
        ["git", "-C", str(roots.data), "check-ignore", "-q", "secrets/env"],
        check=False).returncode == 0, "a credentials file must be ignored on creation"

    (roots.raw / "somewhere").mkdir(parents=True, exist_ok=True)
    (roots.raw / "somewhere" / "statement.pdf").write_bytes(b"%PDF-1.4 fake\n")
    check = subprocess.run(
        ["git", "-C", str(roots.data), "check-ignore", "-q", "raw/somewhere/statement.pdf"],
        check=False,
    )
    assert check.returncode == 0, "raw/ is not actually ignored by the private repo"


def test_aborts_when_public_repo_does_not_ignore_data(sandbox):
    (sandbox / ".gitignore").write_text("", encoding="utf-8")
    roots = _resolve(sandbox)
    report, checks = bootstrap_run(roots)
    assert report.aborted
    assert "ignore" in report.abort_reason
    assert not (roots.data / "config").exists(), "wrote into a broken boundary"


def test_aborts_when_data_has_foreign_content(roots):
    roots.data.mkdir(parents=True)
    (roots.data / "spreadsheet.xlsx").write_bytes(b"not a zip, but not ours")
    report, _ = bootstrap_run(roots)
    assert report.aborted, "should refuse a data/ it did not create"
    assert (roots.data / "spreadsheet.xlsx").exists(), "must never delete"


def test_allow_existing_proceeds_without_deleting(roots):
    roots.data.mkdir(parents=True)
    (roots.data / "keep-me.txt").write_text("mine\n", encoding="utf-8")
    report, checks = bootstrap_run(roots, allow_existing=True)
    assert not report.aborted, [c.detail for c in failed(checks)]
    assert (roots.data / "keep-me.txt").read_text(encoding="utf-8") == "mine\n"
    assert (roots.data / "config" / "household.yaml").exists()


def test_never_overwrites_an_edited_template(roots):
    bootstrap_run(roots)
    household = roots.config / "household.yaml"
    household.write_text("version: 1\npeople: []\n", encoding="utf-8")
    bootstrap_run(roots)
    assert household.read_text(encoding="utf-8") == "version: 1\npeople: []\n"


def test_ledger_is_generated_and_validates(filled_roots):
    from personal_finance.ledger import bean_check

    assert (filled_roots.ledger / "main.beancount").exists()
    assert (filled_roots.ledger / "accounts.beancount").exists()
    passed, output = bean_check(filled_roots)
    assert passed, output


def _resolve(repo):
    from personal_finance.paths import resolve_roots

    return resolve_roots(repo=repo)
