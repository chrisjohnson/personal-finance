"""Pre-fill registry fields for a bulk import of historical documents.

Registration is deliberately two-phase: a file is staged with `<UNKNOWN>` markers
and nothing is filed until a human has decided what it is (§6.2). That is correct
for one document and ruinous for three hundred, where most of the fields are not
judgment calls at all — a statement's date is printed on it, its type is what the
parser recognized, its institution is which directory it came from.

This module separates the two. It fills what is *derivable* and leaves what is
*decided*:

- derivable: `doc-type`, `period-end`, `sha256`, `size`, `original-filename`
- decided by a human: `owner`, `accounts`, `description`, `retrieval`

The distinction matters because the second group is where a wrong answer silently
corrupts the ledger. Guessing an account attribution produces a balance asserted
against the wrong account, which surfaces weeks later as a reconciliation mystery
rather than as an error at the moment it was introduced. So `plan()` returns a
record with markers still in place for the judgment fields and a list of exactly
which ones remain, and nothing is written until a human has looked at that list.

Nothing here touches `raw/` or the registry. It reads a directory of files and
returns data.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

from . import pdfstat


@dataclass
class MigrationPlan:
    """What we can say about one file, and what still needs a human."""

    source: Path
    doc_id: str
    sha256: str
    size: int
    document_type: str | None = None
    period_end: str | None = None
    institution_hint: str | None = None
    #: Fields a human must decide before the record can be finalized.
    outstanding: list[str] = field(default_factory=list)
    #: What the document itself yielded, kept so a reviewer can see the evidence
    #: rather than only the conclusion.
    notes: list[str] = field(default_factory=list)
    error: str | None = None

    @property
    def ready(self) -> bool:
        return self.document_type is not None and self.period_end is not None

    def fill(self, record: dict) -> dict:
        """Apply the derived fields onto a registry record, leaving markers."""
        if self.document_type:
            record["doc-type"] = self.document_type
        if self.period_end:
            record["period-end"] = self.period_end
        return record


# Directory names in the predecessor corpus, mapped to a neutral hint. The hint is
# the *source collection*, not an assertion about ownership: two different people
# can hold accounts at the same institution, and `owner` is a judgment field.
_INSTITUTION_BY_DIR = {
    "vanguard": "vanguard",
    "fidelity": "fidelity",
}

_DATE_IN_NAME = re.compile(r"(?:(\d{4})[-_](\d{2})[-_](\d{2}))")


def _doc_id(path: Path, digest: str) -> str:
    return f"d-{digest[:16]}"


def plan_file(path: Path, institution_hint: str | None = None) -> MigrationPlan:
    """Derive what the file itself can tell us."""
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    plan = MigrationPlan(
        source=path,
        doc_id=_doc_id(path, digest),
        sha256=digest,
        size=path.stat().st_size,
        institution_hint=institution_hint,
        outstanding=["owner", "accounts", "description", "retrieval"],
    )
    try:
        summaries = pdfstat.extract_summaries(path)
    except pdfstat.StatementFormatUnknown:
        plan.error = "no registered statement format matched"
        return plan
    except pdfstat.StatementUnparsable as exc:
        plan.error = f"recognized but unparsable: {exc}"
        return plan
    except Exception as exc:  # noqa: BLE001 - one unreadable file must not stop a survey
        plan.error = f"unreadable ({type(exc).__name__})"
        return plan

    plan.document_type = "statement"
    first = summaries[0]
    plan.period_end = first.as_of
    if len(summaries) > 1:
        plan.notes.append(
            f"consolidated document: {len(summaries)} accounts, "
            f"references {', '.join(s.account_ref or '?' for s in summaries)}"
        )
    if first.account_total == 0:
        plan.notes.append("stated balance is zero")
    if any("dash" in w for s in summaries for w in s.warnings):
        plan.notes.append("some figures printed as a dash, read as zero")
    if any("anchor appears on" in w for s in summaries for w in s.warnings):
        plan.notes.append("anchor appears on more than one page")
    return plan


def plan_directory(root: Path, patterns: tuple[str, ...] = ("*.pdf",)) -> list[MigrationPlan]:
    """Plan every document under `root`, grouped by its source collection.

    The institution hint comes from the first path component below `root`, which
    is a convention of the corpus being migrated rather than a general rule — it
    exists so a reviewer sees a hint next to each file instead of having to
    remember which directory it came from.
    """
    plans: list[MigrationPlan] = []
    for pattern in patterns:
        for path in sorted(root.rglob(pattern)):
            if not path.is_file():
                continue
            relative = path.relative_to(root)
            # A file sitting directly in the scanned root has no directory
            # component to infer from, and using parts[0] there silently returns
            # the filename — which reads as a plausible grouping and is nonsense.
            # Absence is the honest answer, so a caller who scans a leaf directory
            # gets no hint rather than a wrong one.
            hint = None
            if len(relative.parts) > 1:
                top = relative.parts[0]
                hint = _INSTITUTION_BY_DIR.get(top, top)
            plans.append(plan_file(path, hint))
    return plans


def summarize(plans: list[MigrationPlan]) -> dict:
    """Aggregate counts for a human deciding whether a migration is worth running."""
    ready = [p for p in plans if p.ready]
    return {
        "documents": len(plans),
        "planned": len(ready),
        "refused": len(plans) - len(ready),
        "consolidated": sum(1 for p in ready if any("consolidated" in n for n in p.notes)),
        "zero_balance": sum(1 for p in ready if any("zero" in n for n in p.notes)),
        "by_institution": {
            inst: sum(1 for p in ready if p.institution_hint == inst)
            for inst in sorted({p.institution_hint for p in ready if p.institution_hint})
        },
        "date_range": (
            (min(p.period_end for p in ready), max(p.period_end for p in ready))
            if ready else None
        ),
    }
