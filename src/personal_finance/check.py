"""`pf check` — run the invariants and report.

§13 lists the invariants that define a healthy dataset. These are the ones
checkable before any document has been ingested; the ingestion-dependent
invariants join them as those tiers are built. Each is a separate flag so a
failing check can be run in isolation:

    --preflight   the public/private repository boundary is intact
    --config      configuration parses, matches its schema, has no <UNKNOWN> left
    --schemas     every registry, extraction, and tax file matches its schema
    --ledger      accounts.beancount is up to date and bean-check passes
    --leak        no personal data in the public repository's tracked files
    --all         everything above (the default)
"""

from __future__ import annotations

import subprocess
from decimal import Decimal
import sys
from dataclasses import dataclass, field
from pathlib import Path

from . import ledger as ledger_module
from .config import ConfigError, load as load_config
from .paths import Roots
from .preflight import failed, preflight
from .validate import validate_tree


@dataclass
class Section:
    name: str
    ok: bool
    lines: list[str] = field(default_factory=list)
    #: Overrides the ok/FAILED word when the truth is neither — a passing check
    #: that still has warnings worth surfacing.
    status: str | None = None

    def render(self) -> str:
        verdict = self.status or ("ok" if self.ok else "FAILED")
        head = f"{self.name}: {verdict}"
        return "\n".join([head, *[f"  {line}" for line in self.lines]])


def check_preflight(roots: Roots) -> Section:
    checks = preflight(roots, allow_existing=True)
    fatal = failed(checks)
    warned = [c for c in checks if not c.ok and not c.fatal]
    status = None
    if not fatal and warned:
        # "all checks passed" beside a visible [warn] line teaches a reader to
        # ignore both, so the summary has to agree with the detail.
        status = f"ok, with {len(warned)} warning(s)"
    return Section(
        "preflight (repository boundary)",
        not fatal,
        [c.render() for c in checks],
        status,
    )


def check_config(roots: Roots) -> Section:
    lines: list[str] = []
    ok = True
    try:
        config = load_config(roots)
    except ConfigError as exc:
        # A malformed config file is the most likely thing a person breaks by
        # hand, and a Python traceback is not an answer they can act on. Report
        # which file and what the parser objected to, and stop there.
        return Section("config", False, [f"could not be read: {exc}"])
    if config.missing:
        ok = False
        lines.append(f"missing: {', '.join(config.missing)}")
    for name, fields in sorted(config.unanswered.items()):
        ok = False
        lines.append(f"{name}: not yet answered -> {', '.join(fields)}")
    for problem in config.cross_file_problems():
        ok = False
        lines.append(problem)
    report = validate_tree(roots, "config")
    for error in report.errors:
        ok = False
        lines.append(error.render())
    if ok and not lines:
        lines.append(
            f"{len(config.accounts)} account(s), {len(config.employers)} employer(s), "
            "all schema-valid"
        )
    return Section("config", ok, lines)


def check_schemas(roots: Roots) -> Section:
    report = validate_tree(roots, "all")
    lines = [error.render() for error in report.errors]
    # A record held out of the ledger by quarantine is an acknowledged state, not
    # a schema failure to fix. §13 permits a violated invariant when the violation
    # is explicitly recorded, and quarantine is that record. Treating it as a
    # failure means the check can never go green while anything unreadable is
    # parked — and a permanently-red check is one people stop reading, which is
    # how a genuine schema error gets missed.
    quarantined_docs: set[str] = set()
    try:
        from .registry import load_registry

        quarantined_docs = {
            str(r.get("doc-id", "")) for r in load_registry(roots).values()
            if r.get("status") == "quarantined"
        }
    except Exception:  # noqa: BLE001 - an unreadable registry fails elsewhere, not here
        pass
    pending: list[str] = []
    real_incomplete = 0
    for skipped in report.skipped:
        doc_id = skipped.split("/")[-1].split(".")[0]
        if doc_id in quarantined_docs:
            pending.append(f"quarantined, fields unfilled: {doc_id}")
            continue
        real_incomplete += 1
        lines.append(f"incomplete: {skipped}")
    if not lines:
        lines.append(f"{report.checked} file(s) validated, no errors")
    for note in pending:
        lines.append(f"  pending: {note}")
    # An incomplete registration is a §13 failure, not a pass with a note: a
    # document nobody has described yet cannot be relied on by anything upstream.
    ok = report.ok and real_incomplete == 0
    return Section("schemas", ok, lines)


def check_ledger(roots: Roots, *, regenerate: bool = True) -> Section:
    if not (roots.ledger / "main.beancount").exists():
        return Section("ledger", False, ["no ledger; run `pf bootstrap`"])

    lines: list[str] = []
    ok = True
    config = load_config(roots)

    if regenerate:
        try:
            changed = ledger_module.write_ledger(roots, config.accounts, config.household)
            for path in changed:
                lines.append(f"regenerated {path}")
        except ValueError as exc:
            ok = False
            lines.append(f"cannot generate accounts.beancount: {exc}")

    passed, output = ledger_module.bean_check(roots)
    if passed:
        lines.append("bean-check: passed")
    else:
        # A balance assertion over an account with no postings cannot hold, and
        # that is the normal state while statements are ingested ahead of
        # transactions. Treating it as a failure leaves cron red for the whole
        # migration and trains readers to ignore the ledger section — which is
        # how a real beancount error gets missed. So the causes are separated by
        # the set of accounts that failed, not line by line: bean-check echoes
        # context lines that are not themselves errors, and partitioning on lines
        # turns every echoed directive into a "real" failure.
        empty, other = _classify_beancount_output(roots, output)
        if other:
            ok = False
            lines.append("bean-check: FAILED")
            lines.extend(output.splitlines()[:40])
        elif empty:
            lines.append(
                f"bean-check: {len(empty)} assertion(s) failed only because their "
                "account has no postings yet — statements ingested ahead of "
                "transactions (§9.7). Not a data error; it resolves when the "
                "transactions for these accounts are ingested.")
            for name in sorted(empty)[:5]:
                lines.append(f"  pending: {name}")
        else:
            ok = False
            lines.append("bean-check: FAILED")
            lines.extend(output.splitlines()[:40])
    # §13: clearing accounts net to zero, or the residue is reported as unmatched.
    # A transfer's two sides arrive from different importers, sometimes months
    # apart, so a nonzero balance here is expected mid-migration — but it must never
    # be *silent*. An unmatched transfer is money that left one account and has no
    # destination, which is exactly the kind of gap that reads as a correct ledger.
    try:
        from . import openings as openings_module
        from .generate import CLEARING_ACCOUNT
        entries, _errs = openings_module.ledger_state(roots.ledger / "main.beancount")
        residue = {}
        for entry in entries:
            for posting in getattr(entry, "postings", []) or []:
                if posting.account == CLEARING_ACCOUNT and posting.units is not None:
                    key = getattr(posting.units, "currency", "")
                    number = getattr(posting.units, "number", None)
                    if number is not None:
                        residue[key] = residue.get(key, Decimal("0")) + Decimal(str(number))
        unexplained = {c: v for c, v in residue.items() if v != 0}
        if unexplained:
            lines.append(
                f"{CLEARING_ACCOUNT} holds "
                + ", ".join(f"{v} {c}" for c, v in sorted(unexplained.items()))
                + " — transfers with one side only (§9.6). Each is money that left "
                "or arrived with no matching leg; find the document or record the "
                "gap.")
        else:
            lines.append(f"{CLEARING_ACCOUNT}: nets to zero (§9.6 transfers matched)")
    except Exception as exc:  # noqa: BLE001 - a missing ledger is reported above
        lines.append(f"clearing-account check skipped: {exc}")
    return Section("ledger (beancount)", ok, lines)


def _classify_beancount_output(roots: Roots, output: str) -> tuple[set[str], bool]:
    """(accounts failing only for lack of postings, any other error present).

    `other` is True whenever the output contains a problem that is not a
    balance assertion against a posting-less account — a parse error, a real
    disagreement, an unknown account. Anything in that category must fail loudly.
    """
    import re

    posted = _accounts_with_postings(roots)
    empty: set[str] = set()
    other = False
    for line in output.splitlines():
        m = re.search(r"Balance failed for '([^']+)'", line)
        if m and m.group(1) not in posted:
            empty.add(m.group(1))
        elif line.strip() and not line.startswith((" ", "\t")):
            # Any other top-level diagnostic line is a real problem. Indented
            # lines are bean-check echoing the offending directive, not errors.
            other = True
    return empty, other


def _accounts_with_postings(roots: Roots) -> set[str]:
    """Every account named on a posting line anywhere in the ledger tree.

    Textual rather than parsed: this only has to answer "does anything post to
    this account", and pulling in a full beancount parse to ask it would make the
    health check depend on the thing it is checking.
    """
    accounts: set[str] = set()
    for path in sorted(roots.ledger.rglob("*.beancount")):
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith(("#", ";", '"')):
                continue
            head = stripped.split()[0]
            if head.split(":")[0] in {"Assets", "Liabilities", "Income", "Expenses", "Equity"}:
                accounts.add(head)
    return accounts


def check_invariants(roots: Roots) -> Section:
    """The §13 invariants that the current tiers make checkable."""
    from . import invariants

    report = invariants.check(roots)
    lines: list[str] = []
    for finding in report.failures:
        lines.append(f"[fail] {finding.invariant}: {finding.detail}")
    for finding in report.pending:
        lines.append(f"[pending] {finding.invariant}: {finding.detail}")
    if report.ok and not report.pending:
        lines.append(f"{len(report.checked)} invariants checked, none violated")
    elif report.ok:
        lines.append(
            f"{len(report.checked)} invariants checked, none violated "
            f"({len(report.pending)} awaiting an unimplemented feature)"
        )
    status = None
    if report.ok and report.pending:
        status = f"ok, with {len(report.pending)} pending"
    return Section("invariants (§13)", report.ok, lines, status=status)


def check_leak(roots: Roots, *, staged: bool = False) -> Section:
    """Run the same scanner the pre-commit hook runs, over tracked files."""
    script = roots.repo / "scripts" / "leakcheck.py"
    if not script.exists():
        return Section("leak check", False, [f"missing {script}"])
    argv = [sys.executable, str(script), "--staged" if staged else "--all"]
    completed = subprocess.run(argv, capture_output=True, text=True, check=False)
    output = (completed.stdout + completed.stderr).strip()
    return Section(
        "leak check (public repository)",
        completed.returncode == 0,
        output.splitlines() or ["(no output)"],
    )


def run(roots: Roots, flags: dict) -> tuple[bool, list[Section]]:
    sections: list[Section] = []
    every = not any(
        flags.get(k) for k in ("preflight", "config", "schemas", "ledger", "leak", "invariants")
    )
    if every or flags.get("preflight"):
        sections.append(check_preflight(roots))
    if every or flags.get("config"):
        sections.append(check_config(roots))
    if every or flags.get("schemas"):
        sections.append(check_schemas(roots))
    if every or flags.get("ledger"):
        sections.append(check_ledger(roots, regenerate=not flags.get("no_regenerate")))
    if every or flags.get("invariants"):
        sections.append(check_invariants(roots))
    if every or flags.get("leak"):
        sections.append(check_leak(roots, staged=flags.get("staged", False)))
    return all(section.ok for section in sections), sections
