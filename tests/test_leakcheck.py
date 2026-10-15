"""Tests for scripts/leakcheck.py.

The guard that keeps personal data out of the public repository is itself only
a file until it is proven. These tests plant the shapes that must be caught and
the shapes that must not, because a leak check with false positives gets
bypassed within a week and then protects nothing.

Everything here is synthetic by construction — see AGENTS.md Rule 1 on fixtures
never being redacted real data.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REAL_REPO = Path(__file__).resolve().parents[1]
SCRIPT = REAL_REPO / "scripts" / "leakcheck.py"


def run(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )


def write(repo: Path, name: str, text: str) -> Path:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=str(repo), check=True, capture_output=True)
    return path


# --- must be caught ----------------------------------------------------------


def test_flags_account_number_shaped_digit_runs(sandbox):
    write(sandbox, "notes.md", "the account is 123456789012\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 1
    assert "long-digit-run" in result.stdout


def test_flags_ssn_shape(sandbox):
    write(sandbox, "notes.md", "ssn 123-45-6789\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 1
    assert "ssn" in result.stdout


def test_flags_data_like_extension_outside_fixtures(sandbox):
    write(sandbox, "statement.csv", "date,amount\n2024-01-01,-10.00\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 1
    assert "data-like-extension.csv" in result.stdout


def test_flags_aggregator_access_token(sandbox):
    write(sandbox, "cfg.yaml", 'access_token: "access-sandbox-0123456789abcdef0123456789ab"\n')
    result = run(["--all"], sandbox)
    assert result.returncode == 1
    assert "aggregator" in result.stdout


def test_flags_secret_assignment(sandbox):
    write(sandbox, "cfg.yaml", "client_secret = superdupersecretvalue\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 1
    assert "secret-assignment" in result.stdout


def test_flags_private_key_block(sandbox):
    write(sandbox, "key.pem", "-----BEGIN RSA PRIVATE KEY-----\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 1


def test_staged_mode_scans_staged_content(sandbox):
    write(sandbox, "leak.txt", "card 4111111111111111\n")
    result = run(["--staged"], sandbox)
    assert result.returncode == 1


# --- must not be flagged ------------------------------------------------------


def test_allows_data_like_extension_inside_fixtures(sandbox):
    write(sandbox, "tests/fixtures/example.csv", "date,amount\n2024-01-01,-10.00\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 0, result.stdout


def test_allows_data_like_extension_under_reference(sandbox):
    write(sandbox, "reference/example.csv", "a,b\n1,2\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 0, result.stdout


def test_does_not_flag_sha256_or_document_ids(sandbox):
    """Registry records and tests are full of 64-character hex digests and
    `d-` + 16 hex identifiers. If those tripped the digit-run rule the check
    would be noise and get disabled."""
    write(
        sandbox,
        "notes.md",
        "sha256 abcdef0123456789abcdef0123456789abcdef0123456789abcdef0123456789\n"
        "doc d-3fa29c0be1d84a77\n",
    )
    result = run(["--all"], sandbox)
    assert result.returncode == 0, result.stdout


def test_does_not_flag_dates_or_years(sandbox):
    write(sandbox, "notes.md", "married 2018-06-16, coverage 2019 to 2026\n")
    assert run(["--all"], sandbox).returncode == 0


def test_allowlist_suppresses_a_declared_synthetic_value(sandbox):
    write(sandbox, "leakcheck.allow", "# fake, used in fixtures\n123456789012\n")
    write(sandbox, "notes.md", "the account is 123456789012\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 0, result.stdout


def test_findings_are_masked_in_output(sandbox):
    """The tool's own stdout must not become a leak channel (Rule 4): a full
    account number printed in a terminal in a shared session is still a full
    account number on screen."""
    write(sandbox, "notes.md", "the account is 123456789012\n")
    result = run(["--all"], sandbox)
    assert "123456789012" not in result.stdout
    assert "long-digit-run" in result.stdout


def test_flags_a_card_number_that_is_also_valid_hex(sandbox):
    """A 16-digit PAN is a legal hex string. The digest-suppression rule must
    not excuse it, which is why `looks_like_hash` requires a letter."""
    write(sandbox, "notes.md", "card 4111111111111111 exp 12/28\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 1
    assert "long-digit-run" in result.stdout


def test_skips_the_data_directory(sandbox):
    """data/ is the private repository; scanning it is pointless and would make
    the public check read personal files it has no business touching."""
    (sandbox / "data").mkdir()
    (sandbox / "data" / "real.csv").write_text("123456789012\n", encoding="utf-8")
    subprocess.run(["git", "add", "-f", "data/real.csv"], cwd=str(sandbox), check=True,
                   capture_output=True)
    result = run(["--all"], sandbox)
    assert result.returncode == 0, result.stdout
