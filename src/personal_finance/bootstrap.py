"""`pf bootstrap` — create the private data repository and its tree.

Implements the layout in DATA_ARCHITECTURE.md §4: `data/` becomes its own
private git repository, nested inside the public working tree, with the tier
directories, the ignore rules that keep raw files out of version control, and
configuration templates whose judgment fields are left as `<UNKNOWN>` markers.

Two properties are load-bearing:

**It never overwrites.** Every write is create-if-absent. Re-running against a
populated tree adds nothing and changes nothing, which is what makes the
bootstrap safe to run reflexively and what §13's "regenerating from unchanged
inputs produces no diff" invariant demands of everything in this system.

**It refuses a broken boundary.** The preflight checks in `preflight.py` run
first, and a public repository that does not ignore `data/`, or a `data/` that
is a plain directory rather than its own repository, stops the run. Bootstrapping
into that state would put personal data one `git add -A` away from a public
commit.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from . import layout as layout_module
from . import ledger as ledger_module
from .config import load as load_config
from .paths import Roots
from .preflight import failed, preflight
from .templates import CONFIG_FILES


@dataclass
class Report:
    created_dirs: list[str] = field(default_factory=list)
    created_files: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    aborted: bool = False
    abort_reason: str = ""

    @property
    def changed(self) -> bool:
        return bool(self.created_dirs or self.created_files)

    def render(self) -> str:
        if self.aborted:
            return f"bootstrap aborted: {self.abort_reason}"
        lines = []
        for path in self.created_dirs:
            lines.append(f"  + dir   {path}")
        for path in self.created_files:
            lines.append(f"  + file  {path}")
        for note in self.notes:
            lines.append(f"  ! {note}")
        if not self.changed:
            lines.append("  nothing to do — the data tree is already present and complete")
        return "\n".join(lines) if lines else "  (no changes)"


def _git_init(path: Path, report: Report) -> None:
    """Make the data root its own repository (§4, §5.3)."""
    if (path / ".git").exists():
        return
    completed = subprocess.run(
        ["git", "init", "-q", str(path)], capture_output=True, text=True, check=False
    )
    if completed.returncode != 0:
        report.notes.append(
            f"could not `git init` the data root: {completed.stderr.strip()}. "
            "Create the private repository by hand before registering anything."
        )
        return
    report.notes.append("initialized the private git repository at data/")


def _write(path: Path, text: str, report: Report, roots: Roots, dry_run: bool) -> None:
    rel = roots.relative(path)
    if path.exists():
        report.unchanged.append(rel)
        return
    report.created_files.append(rel)
    if dry_run:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def run(
    roots: Roots,
    *,
    dry_run: bool = False,
    allow_existing: bool = False,
    show_checks: bool = False,
) -> tuple[Report, list]:
    """Create the data tree. Returns (report, preflight checks)."""
    checks = preflight(roots, allow_existing=allow_existing)
    fatal = failed(checks)
    if fatal:
        report = Report(aborted=True, abort_reason="; ".join(c.detail for c in fatal))
        return report, checks

    report = Report()

    if not dry_run or roots.data.exists():
        _git_init(roots.data, report)

    for entry in layout_module.LAYOUT.entries:
        path = roots.data / entry.path.rstrip("/")
        if entry.path.endswith("/"):
            if path.is_dir():
                report.unchanged.append(roots.relative(path))
            else:
                report.created_dirs.append(roots.relative(path))
                if not dry_run:
                    path.mkdir(parents=True, exist_ok=True)
            if entry.content:
                _write(path / "README.md", entry.content, report, roots, dry_run)
        else:
            _write(path, entry.content or "", report, roots, dry_run)

    config_dir = roots.config
    if not dry_run:
        config_dir.mkdir(parents=True, exist_ok=True)
    for name, text in CONFIG_FILES.items():
        _write(config_dir / name, text, report, roots, dry_run)

    # Generate the ledger skeleton from whatever configuration now exists. On a
    # fresh bootstrap that is an empty account list, which is correct: the
    # ledger is valid and empty until configuration says otherwise.
    if not dry_run:
        (roots.ledger / "generated").mkdir(parents=True, exist_ok=True)
        config = load_config(roots)
        try:
            changed = ledger_module.write_ledger(roots, config.accounts, config.household)
            for path in changed:
                if path not in report.created_files:
                    report.notes.append(f"regenerated {path}")
        except ValueError as exc:
            report.notes.append(f"ledger not generated: {exc}")

    unanswered = config_incomplete(roots)
    if unanswered:
        report.notes.append(
            "configuration has unanswered fields ("
            + "; ".join(f"{k}: {', '.join(v)}" for k, v in sorted(unanswered.items()))
            + ") — fill them in, then run `scripts/pf check --config`"
        )
    return report, checks


def config_incomplete(roots: Roots) -> dict[str, list[str]]:
    """Which configuration files still have unanswered fields."""
    return load_config(roots).unanswered
