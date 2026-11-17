"""Tests for scripts/leakcheck.py.

The guard that keeps personal data out of the public repository is itself only
a file until it is proven. These tests plant the shapes that must be caught and
the shapes that must not, because a leak check with false positives gets
bypassed within a week and then protects nothing.

Everything here is synthetic by construction — see AGENTS.md Rule 1 on fixtures
never being redacted real data.
"""

from __future__ import annotations

import ast
import json
import shutil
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


def test_allowlist_entry_covers_the_signed_form(sandbox):
    """A debit is stored negative and written positive, so the sign is not part
    of what makes an amount the amount it is. One entry covers both spellings —
    otherwise every fixture written as `-12.50` would need its own."""
    plant_store(sandbox, balances=[SNAP_BALANCE])
    write(sandbox, "leakcheck.allow",
         f"# invented, used in tests/test_leakcheck.py\n{SNAP_BALANCE}\n")
    write(sandbox, "notes.md", f"posted -{SNAP_BALANCE} and +{SNAP_BALANCE}\n")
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


# --- the real-amount rule ------------------------------------------------------
#
# Every number in this section is invented on the spot. The rule reads the
# household's private raw log; these tests hand it a synthetic one written in
# the format `beangulp_plaid.rawlog` defines, so the check is proven against the
# real layout with no real data anywhere (Rule 1: fixtures imitate formats, they
# are never redacted documents). The values are chosen to appear nowhere else in
# the tree, so a must-pass test really means "nothing was flagged".

SNAP_BALANCE = "2468.13"        # a synthetic account balance
TX_AMOUNT = "-97.53"            # a synthetic debit
TX_ABS = TX_AMOUNT.lstrip("-")  # what a leak in prose would say
TORN_BALANCE = "357.19"         # only ever inside a torn batch: must stay unread
VER_LIKE = "8.42"               # a money-shaped value used as a version number
SUB_DOLLAR = "0.01"             # a rounding constant, not a household amount
GROUPED_BALANCE = "12345.67"    # stored plain, leaked as "12,345.67"
GROUPED_LIT = "12,345.67"
ROUND_BALANCES = ["100.00", "20.00", "40.00"]


def plant_store(repo: Path, *, env: str = "production", item: str = "itemsynthetic0001",
                ts: str = "20240101T000000Z", balances=(), amounts=(),
                torn: bool = False) -> Path:
    """Write a synthetic raw-log batch the way the app would, and keep it out of git.

    The real app gitignores `apps/plaid-beangulp/out/`; the sandbox has to as
    well, or `git add -A` would stage the store and the guard would flag its own
    fixture as committed content.
    """
    gitignore = repo / ".gitignore"
    gitignore.write_text(
        gitignore.read_text(encoding="utf-8") + "apps/plaid-beangulp/out/\n",
        encoding="utf-8",
    )
    batch_dir = repo / "apps/plaid-beangulp/out/raw" / env / item
    batch_dir.mkdir(parents=True, exist_ok=True)
    record = {
        "fetched_at": "2024-01-01T00:00:00Z",
        "endpoint": "transactions/sync",
        "cursor_start": "", "cursor_end": "",
        "request_id": "req-synthetic",
        "added": [
            {"transaction_id": f"tx{i}", "account_id": "acct-synthetic",
             "amount": amount, "date": "2024-01-01", "description": "SYNTHETIC PAYEE"}
            for i, amount in enumerate(amounts)
        ],
        "modified": [], "removed": [],
        "snapshots": [
            {"record_type": "balance_snapshot", "account_id": "acct-synthetic",
             "balance": balance, "currency": "USD", "fetched_at": "2024-01-01T00:00:00Z"}
            for balance in balances
        ],
        "investment_transactions": [], "securities": [],
    }
    (batch_dir / f"sync-{ts}.jsonl").write_text(
        json.dumps(record, sort_keys=True) + "\n", encoding="utf-8"
    )
    if torn:
        # A half-written file: the digits are there, the JSON is not. `replay`
        # skips it by design and `all_snapshots` raises on it, which is exactly
        # the case the guard must not die on.
        (batch_dir / f"sync-{ts}-2.jsonl").write_text(
            '{"snapshots": [{"balance": "' + TORN_BALANCE, encoding="utf-8"
        )
    return batch_dir


def amount_lines(stdout: str) -> list[str]:
    return [line for line in stdout.splitlines() if "real-amount" in line]


# --- must be caught -------------------------------------------------------------


def test_amount_equal_to_a_snapshot_balance_fails(sandbox):
    plant_store(sandbox, balances=[SNAP_BALANCE])
    write(sandbox, "notes.md", f"the card balance was {SNAP_BALANCE} on the statement\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 1
    assert "real-amount" in result.stdout
    assert "notes.md:1" in result.stdout
    # The value is the personal data: naming the place is all the output may do.
    assert SNAP_BALANCE not in result.stdout
    assert SNAP_BALANCE not in result.stderr


def test_amount_equal_to_a_transaction_amount_fails(sandbox):
    """A debit is stored negative; a leak in prose is usually written positive,
    so the comparison is on absolute values."""
    plant_store(sandbox, amounts=[TX_AMOUNT])
    write(sandbox, "notes.md", f"paid {TX_ABS} for the repair\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 1
    assert "real-amount" in result.stdout
    assert TX_ABS not in result.stdout
    assert TX_ABS not in result.stderr


def test_signed_amount_literal_fails(sandbox):
    plant_store(sandbox, amounts=[TX_AMOUNT])
    write(sandbox, "notes.md", f"posted {TX_AMOUNT} to the account\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 1
    assert "real-amount" in result.stdout


def test_amount_in_a_code_comment_fails(sandbox):
    """The second way this leaked in real life: a household figure in a comment,
    where nothing about the file looks like financial data."""
    plant_store(sandbox, balances=[SNAP_BALANCE])
    write(
        sandbox,
        "src/personal_finance/example.py",
        f"def balance():\n    # the real number is {SNAP_BALANCE}\n    return 0\n",
    )
    result = run(["--all"], sandbox)
    assert result.returncode == 1
    assert "example.py:2" in result.stdout
    assert SNAP_BALANCE not in result.stdout


def test_comma_grouped_amount_fails(sandbox):
    """Written with a thousands separator, it is still the same amount."""
    plant_store(sandbox, balances=[GROUPED_BALANCE])
    write(sandbox, "notes.md", f"closing balance ${GROUPED_LIT}\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 1
    assert "real-amount" in result.stdout


def test_staged_mode_catches_a_colliding_amount(sandbox):
    """The pre-commit path: what is staged is what gets checked."""
    plant_store(sandbox, balances=[SNAP_BALANCE])
    write(sandbox, "notes.md", f"balance {SNAP_BALANCE}\n")
    result = run(["--staged"], sandbox)
    assert result.returncode == 1
    assert "real-amount" in result.stdout
    assert SNAP_BALANCE not in result.stdout


def test_path_mode_catches_a_colliding_amount(sandbox):
    plant_store(sandbox, balances=[SNAP_BALANCE])
    write(sandbox, "notes.md", f"balance {SNAP_BALANCE}\n")
    result = run(["--path", "notes.md"], sandbox)
    assert result.returncode == 1
    assert "notes.md:1" in result.stdout
    assert SNAP_BALANCE not in result.stdout


def test_amounts_from_every_env_are_read(sandbox):
    """The store is per environment; a balance under one is still real."""
    plant_store(sandbox, env="production", balances=[SNAP_BALANCE])
    plant_store(sandbox, env="sandbox", ts="20240102T000000Z", amounts=[TX_AMOUNT])
    write(sandbox, "notes.md", f"one {SNAP_BALANCE} and one {TX_ABS}\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 1
    assert len(amount_lines(result.stdout)) == 2


def test_torn_batch_is_skipped_and_the_valid_batch_still_read(sandbox):
    """A crashed write must not blind the guard to the rest of the store, and
    must not crash it either."""
    plant_store(sandbox, balances=[SNAP_BALANCE], torn=True)
    write(sandbox, "notes.md", f"real {SNAP_BALANCE} and torn {TORN_BALANCE}\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    lines = amount_lines(result.stdout)
    assert len(lines) == 1  # only the value from the intact batch
    assert TORN_BALANCE not in result.stdout
    write(sandbox, "other.md", f"only the torn figure {TORN_BALANCE}\n")
    assert run(["--path", "other.md"], sandbox).returncode == 0


# --- money-shaped, but not money: must not be flagged -----------------------------


def test_section_reference_passes(sandbox):
    """§9.10 and `### 9.10` are pointers into the specification. The repository
    is full of them; flagging them is how a guard gets disabled."""
    plant_store(sandbox, balances=[SNAP_BALANCE])
    write(sandbox, "notes.md", f"as discussed in §{SNAP_BALANCE} of the spec\n")
    write(sandbox, "head.md", f"### {SNAP_BALANCE} Some heading\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 0, result.stdout


def test_version_reference_passes(sandbox):
    plant_store(sandbox, balances=[VER_LIKE])
    write(sandbox, "README.md", f"requires Python {VER_LIKE} or newer\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 0, result.stdout


def test_sub_dollar_literal_passes(sandbox):
    """`Decimal("0.01")` is a rounding constant. A money-shaped value under a
    dollar in this codebase is a rate, a fraction, or a quantize — never the
    household figure the rule hunts."""
    plant_store(sandbox, balances=[SUB_DOLLAR])
    write(sandbox, "pkg/money.py", f'Q = Decimal("{SUB_DOLLAR}")\n')
    result = run(["--all"], sandbox)
    assert result.returncode == 0, result.stdout


def test_one_decimal_place_is_not_money(sandbox):
    """Money has two decimal places, and so does every value in the store. This
    is the rule's documented precision cost: a figure typed with one decimal is
    indistinguishable from a section number, so it is left alone."""
    plant_store(sandbox, balances=[SNAP_BALANCE])
    write(sandbox, "notes.md", "the balance was 2468.1 and change\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 0, result.stdout


def test_vendored_bundle_is_not_scanned_for_amounts(sandbox):
    """Nobody typed the decimals in a minified third-party bundle into a comment,
    so they cannot be the leak this rule is for."""
    plant_store(sandbox, balances=[SNAP_BALANCE])
    write(sandbox, "apps/plaid-beangulp/beangulp_plaid/web/static/lib.min.js",
         f"var t={SNAP_BALANCE};\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 0, result.stdout


# --- must not be flagged ---------------------------------------------------------


def test_round_amounts_pass(sandbox):
    """Whole-dollar values are generic: they appear in every example ever
    written, so banning them would get the check disabled."""
    plant_store(sandbox, balances=ROUND_BALANCES, amounts=["-20.00", "100.00"])
    write(sandbox, "notes.md", "moved 100.00, then 20.00, then 40.00\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 0, result.stdout


def test_non_colliding_decimal_passes(sandbox):
    plant_store(sandbox, balances=[SNAP_BALANCE])
    write(sandbox, "notes.md", "an invented figure 999.99 in prose\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 0, result.stdout


def test_no_store_is_vacuous_and_needs_no_network(sandbox):
    """A fresh clone, a worktree, CI: no private store, so nothing to collide
    with. The rule must be silent, not anxious — and must not reach the network
    to find out."""
    write(sandbox, "notes.md", f"balance {SNAP_BALANCE} and {TX_ABS}\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 0, result.stdout + result.stderr


def test_allowlist_suppresses_a_declared_synthetic_amount(sandbox):
    """A fixture that legitimately has to contain a colliding number declares
    that it is fake, the same way an account-shaped number does."""
    plant_store(sandbox, balances=[SNAP_BALANCE])
    write(sandbox, "leakcheck.allow",
         f"# invented, used in tests/test_leakcheck.py\n{SNAP_BALANCE}\n")
    write(sandbox, "notes.md", f"the fixture balance is {SNAP_BALANCE}\n")
    result = run(["--all"], sandbox)
    assert result.returncode == 0, result.stdout


def test_missing_package_disables_the_rule_without_crashing(sandbox):
    """The guard runs on bare system python3 before anyone has created a venv. If
    it cannot read the store it drops the rule; it never drops the commit."""
    plant_store(sandbox, balances=[SNAP_BALANCE])
    write(sandbox, "notes.md", f"balance {SNAP_BALANCE}\n")
    shutil.rmtree(sandbox / "apps/plaid-beangulp/beangulp_plaid")
    result = run(["--all"], sandbox)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Traceback" not in result.stderr


def test_unimportable_package_warns_and_disables(sandbox):
    """Same promise when the package is present but broken: a warning naming the
    rule, no traceback, and no findings."""
    plant_store(sandbox, balances=[SNAP_BALANCE])
    write(sandbox, "notes.md", f"balance {SNAP_BALANCE}\n")
    rawlog_py = sandbox / "apps/plaid-beangulp/beangulp_plaid/rawlog.py"
    rawlog_py.write_text("this is not python(\n", encoding="utf-8")
    result = run(["--all"], sandbox)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "real-amount rule disabled" in result.stderr
    assert "Traceback" not in result.stderr


def test_checker_imports_only_stdlib():
    """The guard runs on bare system python3, before anyone has made a venv. A
    third-party import would make it unrunnable there, and an unrunnable guard is
    a bypassed guard — including the app package it reads, which is why that
    import goes through importlib and is allowed to fail."""
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    mods = {
        a.name.split(".")[0]
        for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names
    }
    mods |= {
        n.module.split(".")[0]
        for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module
    }
    assert mods <= sys.stdlib_module_names, sorted(mods - sys.stdlib_module_names)


def test_checker_source_embeds_no_amounts(sandbox):
    """The guard is published code, so it may not carry the numbers it hunts —
    not even invented ones, or the rule would read as a hardcoded list instead
    of a check against the store. It computes the set at runtime."""
    plant_store(sandbox, balances=[SNAP_BALANCE, GROUPED_BALANCE], amounts=[TX_AMOUNT])
    source = SCRIPT.read_text(encoding="utf-8")
    for value in (SNAP_BALANCE, TX_ABS, TX_AMOUNT, GROUPED_BALANCE, GROUPED_LIT,
                  TORN_BALANCE):
        assert value not in source, value
