"""The §13 invariants, checked over the tiers that now exist.

§13 lists the conditions under which the data is considered healthy. Several
were uncheckable before ingestion existed; they are checkable now, and the ones
that still are not are reported as pending rather than quietly omitted — a
silent gap in a health check is worse than a failing one, because a failing one
gets looked at.

The checks read the ledger as **text**, not through Beancount's parser. That is
deliberate: the invariant "every `source-doc` resolves" has to be answerable on
a ledger that does not parse, since a broken ledger is exactly when provenance
questions get asked. `check_ledger` runs the real parser separately.
"""

from __future__ import annotations

import inspect
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from . import registry
from .paths import Roots

#: `import-id: "..."` and `source-doc: "..."` as they appear in generated text.
_IMPORT_ID_RE = re.compile(r'^\s*import-id:\s*"([^"]+)"', re.MULTILINE)
_SOURCE_DOC_RE = re.compile(r'^\s*source-doc:\s*"([^"]+)"', re.MULTILINE)
_ACCOUNT_NUMBER_RE = re.compile(r"(?<![0-9A-Za-z.-])\d{9,17}(?![0-9A-Za-z.-])")
_SSN_RE = re.compile(r"(?<![0-9])\d{3}-\d{2}-\d{4}(?![0-9])")


@dataclass
class Finding:
    invariant: str
    detail: str
    #: "fail" blocks a healthy verdict; "pending" says the check cannot run yet.
    severity: str = "fail"


@dataclass
class InvariantReport:
    findings: list[Finding] = field(default_factory=list)
    checked: list[str] = field(default_factory=list)

    @property
    def failures(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "fail"]

    @property
    def pending(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "pending"]

    @property
    def ok(self) -> bool:
        return not self.failures


def _ledger_text(roots: Roots) -> dict[Path, str]:
    out: dict[Path, str] = {}
    for path in sorted((roots.ledger).rglob("*.beancount")):
        try:
            out[path] = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
    return out


def _extractions(roots: Roots) -> list[tuple[Path, dict]]:
    out: list[tuple[Path, dict]] = []
    for path in sorted(roots.extracted.rglob("*.json")):
        if path.name.startswith("_"):
            continue
        try:
            out.append((path, json.loads(path.read_text(encoding="utf-8"))))
        except (json.JSONDecodeError, OSError):
            out.append((path, {}))
    return out


# --- the individual invariants ----------------------------------------------------


def check_raw_matches_registry(roots: Roots, records: dict[str, dict]) -> list[Finding]:
    """Every raw file has a record; every record has its file, unaltered."""
    findings: list[Finding] = []
    # Two record files for one doc-id means `load_registry` silently keeps one,
    # so the household is reasoning from a copy nobody chose.
    seen: dict[str, list[str]] = {}
    for path in sorted(roots.documents.rglob("*.yaml")):
        doc_id = path.stem
        seen.setdefault(doc_id, []).append(str(roots.relative(path)))
    for doc_id, files in sorted(seen.items()):
        if len(files) > 1:
            findings.append(Finding(
                "raw <-> registry",
                f"{doc_id} has {len(files)} registry records: {', '.join(files)}",
            ))
    problems = registry.verify_raw(roots)
    for problem in problems:
        findings.append(Finding("raw <-> registry", problem))
    recorded_paths = {r.get("path") for r in records.values() if r.get("path")}
    for path in sorted((roots.raw).rglob("*")):
        if not path.is_file() or path.name == "README.md":
            continue
        rel = str(path.relative_to(roots.raw))
        if rel.startswith("_inbox"):
            continue  # staged, not yet registered — that is the staging area's job
        if rel not in recorded_paths:
            findings.append(Finding(
                "raw <-> registry",
                f"{rel} exists in raw/ with no registry record (§6)",
            ))
    return findings


def check_extractions(roots: Roots, records: dict[str, dict]) -> list[Finding]:
    """One extraction per registered document, hash agreeing, totals passing."""
    findings: list[Finding] = []
    # Keyed by the header's doc-id rather than the filename: a copy under any
    # other name is still a second extraction of one document, and keying on the
    # path is exactly the mistake that lets it pass.
    by_doc: dict[str, list[Path]] = {}
    for path, document in _extractions(roots):
        doc_id = (document.get("header") or {}).get("doc-id") or path.stem
        by_doc.setdefault(str(doc_id), []).append(path)

    extractable = {
        doc_id: record for doc_id, record in records.items()
        if str(record.get("path", "")).endswith(".json")
        and not registry.has_markers(record)
    }
    for doc_id, record in sorted(extractable.items()):
        copies = by_doc.get(doc_id, [])
        if not copies:
            findings.append(Finding(
                "extraction completeness",
                f"{doc_id}: registered document has no extraction (§13)",
            ))
            continue
        if len(copies) > 1:
            findings.append(Finding(
                "extraction completeness",
                f"{doc_id}: {len(copies)} extractions exist; §13 requires exactly one",
            ))
        for path in copies:
            document = json.loads(path.read_text(encoding="utf-8"))
            header = document.get("header", {})
            if header.get("sha256") != record.get("sha256"):
                findings.append(Finding(
                    "extraction integrity",
                    f"{roots.relative(path)}: header sha256 does not match the registry",
                ))
            totals = header.get("totals-check")
            if totals is not None and not totals.get("passed", False):
                findings.append(Finding(
                    "extraction totals",
                    f"{roots.relative(path)}: internal totals do not agree (§8)",
                ))
    return findings


def check_ledger_provenance(roots: Roots, records: dict[str, dict]) -> list[Finding]:
    """Every source-doc in the ledger resolves; no import-id appears twice."""
    findings: list[Finding] = []
    known_docs = {r.get("doc-id") for r in records.values()}
    import_ids: dict[str, list[str]] = {}
    for path, text in _ledger_text(roots).items():
        if path.name == "_placeholder.beancount":
            continue
        for doc_id in _SOURCE_DOC_RE.findall(text):
            if doc_id not in known_docs:
                findings.append(Finding(
                    "ledger provenance",
                    f"{roots.relative(path)}: source-doc {doc_id!r} is not in the registry (§3)",
                ))
        for import_id in _IMPORT_ID_RE.findall(text):
            import_ids.setdefault(import_id, []).append(roots.relative(path))
    for import_id, files in sorted(import_ids.items()):
        if len(files) > 1:
            findings.append(Finding(
                "ledger provenance",
                f"import-id {import_id!r} appears in {len(files)} places: "
                f"{', '.join(sorted(set(files)))} — §13 forbids a duplicate",
            ))
    return findings


def check_t1_maps_to_ledger(roots: Roots, records: dict[str, dict]) -> list[Finding]:
    """Every T1 transaction record is booked once or explicitly ignored."""
    findings: list[Finding] = []
    quarantined = {
        doc_id for doc_id, rec in records.items() if rec.get("status") == "quarantined"
    }
    booked: set[str] = set()
    for text in _ledger_text(roots).values():
        booked.update(_IMPORT_ID_RE.findall(text))
    ignored: set[str] = set()
    try:
        from .rules import load as load_rules
        overrides = load_rules(roots).overrides
        ignored = {
            import_id for import_id, entry in overrides.items() if entry.get("ignore")
        }
    except Exception:
        pass

    for path, document in _extractions(roots):
        header = document.get("header", {})
        if header.get("doc-type") not in {"plaid-transactions", "plaid-investments",
                                          "transactions", "plaid-liabilities"}:
            continue
        for record in document.get("records") or []:
            if record.get("type") not in {"transaction-row", "trade"}:
                continue
            import_id = record.get("record-id")
            if not import_id:
                continue
            if header.get("doc-id") in quarantined:
                # Deliberately excluded, and reported as such by
                # check_quarantine_below. Not a coverage violation.
                continue
            if record.get("pending"):
                continue  # §9.4: pending is transcribed and never ingested
            if record.get("needs-review"):
                continue  # reported as skipped by generation; see below
            if import_id in booked or import_id in ignored:
                continue
            findings.append(Finding(
                "T1 -> ledger coverage",
                f"{import_id}: extracted but neither booked nor ignored (§13)",
            ))
    return findings


def check_regeneration_is_stable(roots: Roots) -> list[Finding]:
    """§13: regenerating from unchanged inputs produces no diff.

    Compared in memory rather than by writing and running git diff, so the check
    is read-only. A file that would change is reported; a file that generation no
    longer produces is not, because `write_generated` deletes those and the
    deletion is the correct behavior, not a diff to complain about.
    """
    findings: list[Finding] = []
    try:
        from .generate import generate
    except ImportError:  # pragma: no cover
        return [Finding("regeneration", "generator unavailable", "pending")]

    generated_root = roots.ledger / "generated"
    on_disk: dict[str, str] = {}
    for path in sorted(generated_root.rglob("*.beancount")):
        if path.name == "_placeholder.beancount":
            continue
        on_disk[str(path.relative_to(generated_root))] = path.read_text(encoding="utf-8")

    files, _ = generate(roots)
    for name, text in sorted(files.items()):
        if name in on_disk and on_disk[name] != text:
            findings.append(Finding(
                "regeneration",
                f"generated/{name} would change on regeneration (§13)",
            ))
    return findings


def check_no_identifiers_outside_raw(roots: Roots) -> list[Finding]:
    """§13: no full account number or SSN outside `raw/`.

    The public repository has its own guard (the pre-commit leak check); this one
    covers the private tiers, where a number can arrive from an aggregator
    payload and propagate quietly into T1.
    """
    findings: list[Finding] = []
    for path, document in _extractions(roots):
        text = json.dumps(document)
        for match in set(_SSN_RE.findall(text)):
            findings.append(Finding(
                "identifiers outside raw",
                f"{roots.relative(path)}: SSN-shaped value present (§5.6)",
            ))
            del match
        for run in sorted(set(_ACCOUNT_NUMBER_RE.findall(text))):
            if _looks_like_hash(run):
                continue
            findings.append(Finding(
                "identifiers outside raw",
                f"{roots.relative(path)}: {len(run)}-digit run present outside raw/ (§5.6)",
            ))
    return findings


def _looks_like_hash(digits: str) -> bool:
    """A pure-digit run long enough to be a decimal-encoded timestamp or amount
    is worth flagging; one that is a prefix of a real hash is not.

    Registry hashes are hex and appear in T1 headers by design, so a 16-digit
    run that is all digits and appears as a `sha256` value is expected. This
    helper only suppresses the obvious case, and errs toward reporting.
    """
    return len(digits) >= 16 and digits.startswith("0") * 3


def check_clearing_accounts(roots: Roots) -> list[Finding]:
    """§13: every posting to the transfers clearing account is linked or
    reported as unmatched.

    Transfer matching is not implemented yet, so this reports the residual
    balance rather than pretending the invariant holds. A clearing account that
    does not net to zero is the visible signal §9.6 describes, and saying so is
    more useful than a check that always passes.
    """
    total = Decimal("0.00")
    postings = 0
    amount_re = re.compile(
        r"^\s+Assets:Clearing:Transfers\s+(-?\d+\.\d{2})\s+USD", re.MULTILINE
    )
    for text in _ledger_text(roots).values():
        for value in amount_re.findall(text):
            total += Decimal(value)
            postings += 1
    if postings and total != 0:
        return [Finding(
            "clearing accounts",
            f"Assets:Clearing:Transfers nets to {total} across {postings} posting(s); "
            "transfer matching is not implemented, so each side is unmatched (§9.6)",
            severity="pending",
        )]
    return []


def check_chain(roots: Roots, records: dict[str, dict]) -> list[Finding]:
    """Balance continuity across statements (§7.1 layer 2).

    A stated opening that does not match the previous statement's closing is a
    *failure*, not a pending item: the chain compares one account to itself, so
    transfers during a period do not break it — only bad data or a restructured
    account does. Restructures are classified separately and reported as pending,
    because they are real events the household will recognize rather than errors.
    """
    from .chain import chain_from_extractions
    from .generate import load_extractions

    try:
        report = chain_from_extractions(load_extractions(roots))
    except Exception as exc:  # noqa: BLE001 - a check must not abort the others
        return [Finding("balance chain", f"could not be evaluated: {exc.__class__.__name__}: {exc}")]

    out: list[Finding] = []
    for link in report.contradictions:
        # Distinct from `broken`: a broken link means one document disagrees with
        # its predecessor, which could still be a single bad parse. A
        # contradiction means two documents disagree about the *same* date, so at
        # least one is wrong and the ledger has no way to choose.
        out.append(Finding(
            "balance chain",
            f"{link.account}: {link.from_date} — {link.detail}",
        ))
    for link in report.broken:
        out.append(Finding(
            "balance chain",
            f"{link.account}: {link.from_date} closing {link.previous_closing} does not "
            f"match {link.to_date} opening {link.stated_opening} — {link.detail}",
        ))
    for link in report.account_events:
        out.append(Finding(
            "balance chain",
            f"{link.account}: {link.from_date} -> {link.to_date} {link.detail}",
            severity="pending",
        ))
    if report.uncheckable and not (report.verified or report.broken):
        out.append(Finding(
            "balance chain",
            f"{len(report.uncheckable)} statement pairs state no opening balance, so "
            "continuity could not be checked for any of them",
            severity="pending",
        ))
    return out


def check_drift(roots: Roots, records: dict[str, dict]) -> list[Finding]:
    """Format drift (§7.1 layer 3): did the newest statement fail to parse?

    Pending rather than failing, because a refusal is a *question* — the
    institution may have changed its layout, or one file may simply be corrupt —
    and the answer requires a human looking at the document. What matters is that
    the question is asked on every run rather than discovered when a balance turns
    out to be wrong three months later.
    """
    from .drift import check_drift as _alarms

    try:
        alarms = _alarms(roots)
    except Exception as exc:  # noqa: BLE001 - a monitor must not break the check
        return [Finding("format drift", f"could not be evaluated: {exc.__class__.__name__}: {exc}")]
    return [Finding("format drift", a, severity="pending") for a in alarms]


def check_quarantine(records: dict[str, dict]) -> list[Finding]:
    """Quarantined documents are an acknowledged violation, not a silent one.

    Reported as pending rather than failing: §13 says ingestion must not report
    success with an invariant violated *unless the violation is explicitly
    acknowledged in configuration*, and a quarantine is precisely that
    acknowledgement. A permanent red would train everyone to ignore the check —
    the same reasoning behind the clearing-account treatment. What matters is
    that the count is on screen and each document is named.
    """
    flagged = sorted(
        (rec for rec in records.values() if rec.get("status") == "quarantined"),
        key=lambda r: r.get("doc-id", ""),
    )
    out: list[Finding] = []
    for rec in flagged:
        reason = ""
        for entry in reversed(rec.get("history") or []):
            if "status" in str(entry.get("change", "")) and "quarantined" in str(entry.get("change", "")):
                reason = str(entry.get("reason", ""))
                break
        out.append(Finding(
            "quarantine",
            f"{rec.get('doc-id')} excluded from generation"
            + (f": {reason}" if reason else " (no reason recorded)"),
            severity="pending",
        ))
    return out


# --- the aggregate ---------------------------------------------------------------------


def check(roots: Roots) -> InvariantReport:
    """Run every invariant that can be run against the current tiers."""
    records = {r.get("doc-id"): r for r in registry.load_registry(roots).values()}
    report = InvariantReport()

    stages = [
        ("raw <-> registry", check_raw_matches_registry),
        ("extractions", check_extractions),
        ("ledger provenance", check_ledger_provenance),
        ("T1 -> ledger coverage", check_t1_maps_to_ledger),
        ("regeneration stability", check_regeneration_is_stable),
        ("identifiers outside raw", check_no_identifiers_outside_raw),
        ("clearing accounts", check_clearing_accounts),
        ("quarantine", check_quarantine),
        ("balance chain", check_chain),
        ("format drift", check_drift),
    ]
    for name, stage in stages:
        report.checked.append(name)
        try:
            # Arity decides the call shape, not a guess at parameter names: a
            # check that only needs the records must not be handed roots too.
            params = inspect.signature(stage).parameters
            if len([p for p in params.values() if p.default is p.empty]) > 1:
                findings = stage(roots, records)
            else:
                findings = stage(records) if "records" in params else stage(roots)
        except Exception as exc:  # a crashing check must not hide the others
            findings = [Finding(name, f"check could not run: {exc.__class__.__name__}: {exc}")]
        report.findings.extend(findings)
    return report
