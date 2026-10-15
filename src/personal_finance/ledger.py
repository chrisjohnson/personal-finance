"""Ledger generation: config/accounts.yaml -> Beancount text.

`ledger/accounts.beancount` is generated output (§9.2), even though it lives
beside `main.beancount` rather than under `generated/`. The generator is
byte-deterministic: no timestamps, no wall clock, no dict ordering — so
regenerating from unchanged configuration produces no diff, which is one of
§13's invariants and the property that makes the ledger reviewable in git.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable

from .paths import Roots
from .vocab import account_type_prefixes, slug_to_component

#: Written at the top of every generated file so a reader cannot mistake it for
#: something to edit.
GENERATED_HEADER = """\
;;; {title}
;;;
;;; GENERATED FILE — do not edit by hand.
;;; Produced by `scripts/pf check --ledger` from {source}.
;;; Any correction belongs in that source, or it will be erased on the next
;;; regeneration (DATA_ARCHITECTURE.md §9.2).
"""

MAIN_BEANCOUNT = """\
; main.beancount — the household ledger's root file.
;
; Options and includes only. Account declarations are generated from
; config/accounts.yaml into accounts.beancount (§9.2); transactions are
; generated into generated/ and curated in manual/.
;
; The ledger must validate on a machine with no raw files present, so source
; documents are referenced by document identifier, never by path (§9.1).
;
; Each include below is a glob, and Beancount treats a glob that matches no
; file as an error rather than an empty set. The directories therefore each
; carry a _placeholder.beancount holding nothing but a comment, so the ledger
; validates before there is anything to validate.

option "title" "Household Financial Record"
option "operating_currency" "USD"

include "accounts.beancount"
include "manual/*.beancount"
include "generated/openings/*.beancount"
include "generated/transactions/*.beancount"
include "generated/balances/*.beancount"
include "generated/documents/*.beancount"
include "generated/prices/*.beancount"
include "generated/synthetic/*.beancount"
"""

#: Comment-only file that keeps an include glob resolvable.
PLACEHOLDER = """\
; Placeholder so that main.beancount's include glob for this directory matches
; at least one file. Beancount errors on a glob that matches nothing, and the
; ledger has to validate on a fresh bootstrap, before anything is generated.
;
; Real files may be added freely beside this one; delete it only once the
; directory has permanent content, and only together with a run of
; `scripts/pf check --ledger` to confirm the ledger still loads.
"""


def ledger_account_for(entry: dict, prefixes: dict[str, str]) -> str:
    """Derive an account's Beancount name from its configuration entry.

    An explicit `ledger-account` always wins; otherwise the prefix comes from
    the account's type and the components from its slugs
    (reference/account-tree.md).
    """
    if entry.get("ledger-account"):
        return entry["ledger-account"]
    kind = entry["type"]
    if kind not in prefixes:
        raise ValueError(
            f"account {entry.get('slug')!r} has type {kind!r}, which has no "
            "ledger prefix in reference/vocabularies/account-types.yaml"
        )
    prefix = prefixes[kind]
    if kind == "property":
        return f"{prefix}:{slug_to_component(entry['slug'])}:Basis"
    return f"{prefix}:{slug_to_component(entry['institution'])}:{slug_to_component(entry['slug'])}"


def _quote(value) -> str:
    text = "" if value is None else str(value)
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def generate_accounts(
    accounts: Iterable[dict], household: dict | None = None
) -> str:
    """The `open` directives and commodity declarations for every account."""
    roots_prefixes = _default_prefixes()
    lines: list[str] = [
        GENERATED_HEADER.format(
            title="Account declarations",
            source="data/config/accounts.yaml",
        )
    ]

    entries = sorted(accounts, key=lambda a: a.get("slug", ""))

    # Commodities first: Beancount wants a declaration before first use, and a
    # stable order keeps the file diffable.
    commodities: dict[str, dict] = {}
    for entry in entries:
        for commodity in entry.get("commodities") or []:
            ticker = commodity.get("ticker")
            if ticker:
                commodities.setdefault(ticker, commodity)
    for ticker in sorted(commodities):
        commodity = commodities[ticker]
        lines.append(f'2000-01-01 commodity {ticker}')
        metadata = []
        if commodity.get("name"):
            metadata.append(f'  name: {_quote(commodity["name"])}')
        if commodity.get("security-type"):
            metadata.append(f'  security-type: {_quote(commodity["security-type"])}')
        if commodity.get("asset-class"):
            metadata.append(f'  asset-class: {_quote(commodity["asset-class"])}')
        if commodity.get("isin"):
            metadata.append(f'  isin: {_quote(commodity["isin"])}')
        if commodity.get("cusip"):
            metadata.append(f'  cusip: {_quote(commodity["cusip"])}')
        lines.extend(metadata)
        lines.append("")

    for entry in entries:
        slug = entry.get("slug")
        if not slug:
            raise ValueError(f"account entry without a slug: {entry!r}")
        name = ledger_account_for(entry, roots_prefixes)
        opened = entry.get("opened") or entry.get("coverage-start")
        if not opened:
            # No open date means the account cannot be declared yet. Skipping
            # silently would hide a configuration gap, so it is a hard error.
            raise ValueError(
                f"account {slug!r} has neither `opened` nor `coverage-start`; "
                "an open directive needs a date (§9.11)"
            )
        # Beancount v3 takes the lot booking method as a quoted string on the
        # open line, after the currency list: `open ACCT USD,VTI "FIFO"`. The
        # currency list includes every commodity the account is configured to
        # hold, or the holdings themselves fail to validate.
        currencies = ["USD"]
        for commodity in entry.get("commodities") or []:
            ticker = commodity.get("ticker")
            if ticker and ticker not in currencies:
                currencies.append(ticker)
        open_line = f"{opened} open {name} {','.join(currencies)}"
        if entry.get("booking-method"):
            open_line += f" {_quote(entry['booking-method'])}"
        lines.append(open_line)
        lines.append(f'  owner: {_quote(entry.get("owner"))}')
        lines.append(f'  tax-treatment: {_quote(entry.get("tax-treatment"))}')
        lines.append(f'  slug: {_quote(slug)}')
        if entry.get("last4"):
            lines.append(f'  last4: {_quote(entry["last4"])}')
        if entry.get("balance-assertions") == "waived":
            lines.append('  balance-assertions: "waived"')
            lines.append(f'  waiver-reason: {_quote(entry.get("waiver-reason"))}')
        lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def _default_prefixes() -> dict[str, str]:
    """Prefixes without needing Roots, for callers that only generate text."""
    from pathlib import Path

    from .paths import find_repo_root, resolve_roots

    try:
        return account_type_prefixes(resolve_roots(find_repo_root()))
    except Exception:
        return {
            "bank": "Assets:Bank",
            "brokerage": "Assets:Invest",
            "retirement": "Assets:Retirement",
            "hsa": "Assets:Retirement",
            "property": "Assets:Property",
            "credit": "Liabilities:Credit",
            "loan": "Liabilities:Loan",
            "receivable": "Assets:Receivable",
        }


def ensure_placeholders(roots: Roots) -> list[str]:
    """Create any include-glob placeholder that is missing.

    Bootstrap writes these once, but a data directory created by an older
    bootstrap predates directories added since — and Beancount treats a glob
    that matches nothing as an error, so the ledger stops validating with no
    explanation a reader can act on. Checking on every ledger write makes the
    problem self-healing instead of a trap for anyone who adopted the repo
    earlier than today.
    """
    from . import layout as layout_module

    created: list[str] = []
    for entry in layout_module.LAYOUT.entries:
        path = str(entry.path)
        if not (path.startswith("ledger/") and path.endswith("_placeholder.beancount")):
            continue
        target = roots.data / path
        if target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(entry.content or PLACEHOLDER, encoding="utf-8")
        created.append(roots.relative(target))
    return created


def write_ledger(roots: Roots, accounts: list[dict], household: dict | None = None) -> list[str]:
    """Write main.beancount and accounts.beancount. Returns changed paths.

    Files whose content would not change are left untouched, so the mtime of an
    unchanged ledger does not churn.
    """
    changed: list[str] = list(ensure_placeholders(roots))

    main_path = roots.ledger / "main.beancount"
    if _write_if_changed(main_path, MAIN_BEANCOUNT):
        changed.append(roots.relative(main_path))

    accounts_path = roots.ledger / "accounts.beancount"
    if _write_if_changed(accounts_path, generate_accounts(accounts, household)):
        changed.append(roots.relative(accounts_path))

    return changed


def _write_if_changed(path, text: str) -> bool:
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return True


def bean_check(roots: Roots) -> tuple[bool, str]:
    """Run Beancount's own checks over the ledger (§13).

    Returns (passed, output). Beancount is a declared dependency; if it is not
    importable the caller is told to run setup-env.sh rather than being handed
    a silently skipped check, because a skipped verification is worse than a
    failed one.
    """
    import shutil
    import subprocess
    import sys

    ledger = roots.ledger / "main.beancount"
    if not ledger.exists():
        return False, f"no ledger at {ledger}; run `pf bootstrap`"

    bean_check_bin = shutil.which("bean-check")
    candidates: list[list[str]] = []
    if bean_check_bin:
        candidates.append([bean_check_bin, str(ledger)])
    # `pf` runs the venv interpreter but does not put the venv's bin/ on PATH,
    # so look for the console script beside the running interpreter too.
    sibling = Path(sys.executable).parent / "bean-check"
    if sibling.exists():
        candidates.append([str(sibling), str(ledger)])
    candidates.append([sys.executable, "-m", "beancount.scripts.check", str(ledger)])

    last_error = ""
    for argv in candidates:
        try:
            completed = subprocess.run(
                argv, capture_output=True, text=True, check=False, cwd=str(roots.ledger)
            )
        except OSError as exc:
            last_error = str(exc)
            continue
        output = (completed.stdout + completed.stderr).strip()
        if "No module named" in output or "command not found" in output:
            last_error = output
            continue
        return completed.returncode == 0, output or "(no output)"
    return (
        False,
        f"could not run bean-check ({last_error or 'no candidate worked'}); "
        "run scripts/setup-env.sh",
    )
