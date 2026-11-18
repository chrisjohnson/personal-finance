"""Shared fixtures.

The tooling resolves paths from the repository root, so a test that exercises
`bootstrap` or `check` needs a real repository to point it at — not the one
under test, which would put synthetic personal data next to the public tree and
risk a commit. Each test gets a throwaway git repo in `tmp_path`, shaped like a
fresh clone: the spec file, the `data/` ignore rule, and copies of `schemas/`
and `reference/`.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from personal_finance.paths import Roots, resolve_roots

REAL_REPO = Path(__file__).resolve().parents[1]


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.email=test@example.invalid", "-c", "user.name=Test",
         *args],
        cwd=str(cwd),
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.fixture
def sandbox(tmp_path: Path) -> Path:
    """A throwaway repository that looks like a fresh clone."""
    repo = tmp_path / "personal-finance"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "DATA_ARCHITECTURE.md").write_text("# spec\n", encoding="utf-8")
    (repo / ".gitignore").write_text("data/\n", encoding="utf-8")
    for name in ("schemas", "reference"):
        shutil.copytree(REAL_REPO / name, repo / name)
    scripts = repo / "scripts"
    scripts.mkdir()
    shutil.copy(REAL_REPO / "scripts" / "leakcheck.py", scripts / "leakcheck.py")
    # A fresh clone also has the app, and the guard's real-amount rule imports
    # `beangulp_plaid.rawlog` to read the private store, so the sandbox needs
    # that import to resolve. Only the modules the import chain touches are
    # copied: the rest of the package is application code, and its own shapes
    # (a `password=` pass-through in the CLI, a vendored JS bundle under web/)
    # are already allowlisted in the real repository's leakcheck.allow. Putting
    # them here would make every must-pass test fail on unrelated findings.
    app_pkg = repo / "apps" / "plaid-beangulp" / "beangulp_plaid"
    app_pkg.mkdir(parents=True)
    for module in ("__init__.py", "config.py", "rawlog.py"):
        shutil.copy(
            REAL_REPO / "apps/plaid-beangulp/beangulp_plaid" / module,
            app_pkg / module,
        )
    return repo


@pytest.fixture
def roots(sandbox: Path) -> Roots:
    return resolve_roots(repo=sandbox)


@pytest.fixture
def filled_roots(roots: Roots) -> Roots:
    """A bootstrapped data root with a small but complete configuration.

    The accounts here are synthetic and deliberately cover the cases that have
    already broken once: an aggregator-fed account with a waived balance
    assertion, an investment account with a booking method and commodities, an
    account owned jointly rather than by one person, and a property account
    whose ledger name is derived differently from the others.
    """
    from personal_finance.bootstrap import run as bootstrap_run

    bootstrap_run(roots)

    (roots.config / "household.yaml").write_text(
        """\
version: 1
people:
  - id: self
    tax-role: primary
  - id: spouse
    tax-role: secondary
currency: USD
tax-jurisdictions:
  federal: federal
  state: example
  local: []
filing-status:
  - from: 2018
    to: 2026
    status: married-filing-jointly
""",
        encoding="utf-8",
    )
    (roots.config / "accounts.yaml").write_text(
        """\
version: 1
accounts:
  - slug: example-checking
    institution: example-bank
    type: bank
    last4: "0000"
    owner: self
    tax-treatment: none
    opened: 2015-04-01
    closed: null
    coverage-start: 2019-01-01
    balance-assertions: asserted
    gaps: []
  - slug: example-card
    institution: example-card
    type: credit
    last4: "0001"
    owner: spouse
    tax-treatment: none
    coverage-start: 2024-01-01
    balance-assertions: waived
    waiver-reason: >
      Aggregator-fed; no period-end balance is available from any source.
  - slug: example-brokerage
    institution: example-invest
    type: brokerage
    last4: "0002"
    owner: self
    tax-treatment: taxable
    opened: 2016-01-01
    coverage-start: 2019-01-01
    balance-assertions: asserted
    booking-method: FIFO
    commodities:
      - ticker: VTI
        name: Total Market Index
        security-type: etf
        asset-class: us-equity
  - slug: example-home
    institution: household
    type: property
    last4: null
    owner: joint
    tax-treatment: none
    opened: 2020-08-01
    coverage-start: 2020-08-01
    balance-assertions: asserted
    commodities:
      - ticker: HOME
        name: Primary residence
        security-type: real-estate
""",
        encoding="utf-8",
    )
    return roots
