"""`pf status` — what exists, what is missing, what is unverifiable.

A read-only view of the data root. It answers the questions an agent asks
before doing anything: is the private repository there, how many documents are
registered, which accounts have no balance verification, which configuration is
still placeholder.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import bootstrap as bootstrap_module
from .config import load as load_config
from .paths import Roots


@dataclass
class Status:
    roots: Roots
    data_exists: bool = False
    is_private_repo: bool = False
    has_remote: bool = False
    documents: int = 0
    extractions: int = 0
    raw_files: int = 0
    inbox_files: int = 0
    tax_years: list[str] = field(default_factory=list)
    accounts: int = 0
    accounts_waived: list[str] = field(default_factory=list)
    accounts_by_owner: dict[str, int] = field(default_factory=dict)
    employers: int = 0
    employers_unstubbed: list[str] = field(default_factory=list)
    #: Slugs and employer names are withheld unless asked for. `pf status` output
    #: routinely lands in an agent's context, and an employer slug or an account
    #: slug is a disclosure about the household even without a number attached
    #: (Rule 1, Rule 4). Counts answer the operational question — "how many
    #: accounts lack a balance check?" — which is all the summary is for.
    verbose: bool = False
    config_missing: list[str] = field(default_factory=list)
    config_unanswered: dict[str, list[str]] = field(default_factory=dict)
    cross_file_problems: list[str] = field(default_factory=list)
    ledger_present: bool = False
    notes: list[str] = field(default_factory=list)

    def render(self) -> str:
        r = self.roots
        lines = [
            f"repository root : {r.repo}",
            f"data root       : {r.data}"
            + ("" if r.data.exists() else "   (does not exist — run `pf bootstrap`)"),
            "",
        ]
        if not self.data_exists:
            lines.append("Nothing to report until the data tree is bootstrapped.")
            return "\n".join(lines)

        lines += [
            f"private repo    : {'yes' if self.is_private_repo else 'NO — data/ is not a git repository'}",
            f"remote          : {'yes' if self.has_remote else 'none (§5.3 allows only a NAS bare repo)'}",
            "",
            "tiers",
            f"  T0 raw        : {self.raw_files} file(s)  (not in git; backup only, §5.4)",
            f"  R  registry   : {self.documents} record(s)",
            f"  T1 extracted  : {self.extractions} file(s)",
            f"  C  config     : {self.accounts} account(s), {self.employers} employer(s)",
            f"  T2-L ledger   : {'present' if self.ledger_present else 'MISSING'}",
            f"  T2-T tax      : {len(self.tax_years)} year(s)"
            + (f" ({', '.join(self.tax_years[:6])}{'…' if len(self.tax_years) > 6 else ''})" if self.tax_years else ""),
            f"  inbox         : {self.inbox_files} file(s) waiting to be registered",
            "",
        ]

        if self.config_missing:
            lines.append(f"config missing  : {', '.join(self.config_missing)}")
        if self.config_unanswered:
            lines.append("config unanswered:")
            for name, fields in sorted(self.config_unanswered.items()):
                lines.append(f"  {name}: {', '.join(fields)}")
            lines.append("  (absent key = unanswered; explicit null = answered \"none\")")
        if self.accounts_waived:
            names = (", ".join(self.accounts_waived) if self.verbose
                     else "(names withheld; pass --verbose)")
            lines.append(
                f"no balance check on {len(self.accounts_waived)} account(s): "
                + names + "  (§9.7 waiver — these are NOT reconciled)"
            )
        if self.accounts_by_owner:
            breakdown = ", ".join(
                f"{owner}: {count}" for owner, count in sorted(self.accounts_by_owner.items())
            )
            lines.append(f"accounts by owner   : {breakdown}")
        if self.employers_unstubbed:
            names = (", ".join(self.employers_unstubbed) if self.verbose
                     else "(names withheld; pass --verbose)")
            lines.append(
                f"un-stubbed employers: {names} "
                "(income is net-only until the W-2 true-up, §9.6)"
            )
        for problem in self.cross_file_problems:
            lines.append(f"  ! {problem}")
        for note in self.notes:
            lines.append(f"  ! {note}")
        return "\n".join(lines).rstrip()


def collect(roots: Roots) -> Status:
    status = Status(roots=roots)
    if not roots.data.exists():
        return status
    status.data_exists = True
    status.is_private_repo = (roots.data / ".git").exists()
    if status.is_private_repo:
        completed = subprocess_run(["git", "-C", str(roots.data), "remote"])
        status.has_remote = bool(completed and completed.strip())

    status.raw_files = _count(roots.raw)
    status.inbox_files = _count(roots.inbox)
    status.documents = len(list(roots.documents.rglob("*.yaml"))) if roots.documents.is_dir() else 0
    status.extractions = len(list(roots.extracted.rglob("*.json"))) if roots.extracted.is_dir() else 0
    if roots.tax.is_dir():
        status.tax_years = sorted(p.name for p in roots.tax.iterdir() if p.is_dir())
    status.ledger_present = (roots.ledger / "main.beancount").exists()

    config = load_config(roots)
    status.config_missing = config.missing
    status.config_unanswered = config.unanswered
    status.cross_file_problems = config.cross_file_problems()
    status.accounts = len(config.accounts)
    status.accounts_waived = [
        a.get("slug", "?") for a in config.accounts if a.get("balance-assertions") == "waived"
    ]
    by_owner: dict[str, int] = {}
    for account in config.accounts:
        owner = str(account.get("owner", "unattributed"))
        by_owner[owner] = by_owner.get(owner, 0) + 1
    status.accounts_by_owner = by_owner
    status.employers = len(config.employers)
    status.employers_unstubbed = [
        e.get("slug", "?")
        for e in config.employers
        if not e.get("stub-coverage")
    ]
    if bootstrap_module.config_incomplete(roots):
        status.notes.append("run `pf check --config` for the specific unfilled fields")
    return status


def _count(path: Path) -> int:
    return sum(1 for p in path.rglob("*") if p.is_file() and p.name != "README.md") if path.is_dir() else 0


def subprocess_run(argv: list[str]) -> str | None:
    import subprocess

    try:
        completed = subprocess.run(argv, capture_output=True, text=True, check=False)
    except OSError:
        return None
    return completed.stdout if completed.returncode == 0 else None
