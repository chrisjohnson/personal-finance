"""Registration: bringing a file from `inbox/` into `raw/` plus the registry.

Implements §6.2, §6.3, §6.5. Two things shape the design:

**Registration is two phases, not one.** The canonical raw path
(§6.5) is `<institution>/<account-slug>/<YYYY>/<...>_<doc-id>.<ext>`, but
institution, account, and doc-type are *judgment* — the thing §6.2 says a
complete record must carry and the thing a hash cannot tell you. So a file first
moves to a flat staging directory under `raw/` under a name derived only from
its content hash, and its record is written with judgment fields as
`<UNKNOWN: ...>` markers. Once those are filled, `register --finalize` computes
the canonical path, moves the file, and records the move in `history`. §6.4
already permits `path` to change after registration with a history entry; this
uses exactly that allowance rather than inventing a new one.

**Nothing is ever overwritten or deleted.** A duplicate hash is discarded by
§6.2 — but "discarded" here means left in place and reported, because deleting a
file the human put in the inbox is not this tool's call. A target path that
already exists is a hard stop, not a collision to resolve.
"""

from __future__ import annotations

import hashlib
import re
import shutil
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path

import yaml

from .atomicio import atomic_write_text
from .paths import Roots

#: Flat staging directory under raw/ for registered-but-unsorted files.
STAGING = "_inbox"

#: The marker prefix that means "a human has not supplied this judgment yet".
#: Distinct from the config templates' absent-vs-null rule: a registry record
#: is created whole or not at all, so an unfilled field has to be visible in
#: the record itself.
UNKNOWN = "<UNKNOWN"

#: Fields a skeleton record carries as markers, and which `--finalize` refuses
#: to proceed past.
JUDGMENT_FIELDS = ("doc-type", "retrieval", "description")

_MARKER_RE = re.compile(re.escape(UNKNOWN) + r"(?::[^>]*)?>")


DOC_ID_PREFIX = "d-"
DOC_ID_HEX_LENGTH = 16


def sha256_of(path: Path, chunk_size: int = 1 << 20) -> str:
    """Full SHA-256 of a file, streamed so a 150 MB statement costs no memory."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def doc_id_for(sha256: str) -> str:
    """`d-` plus the first 16 hex characters (§6.3). Content-derived, so the
    same file always yields the same identifier wherever it is stored, and the
    same file can never be registered twice."""
    if len(sha256) < DOC_ID_HEX_LENGTH:
        raise ValueError(f"not a sha256: {sha256!r}")
    return f"{DOC_ID_PREFIX}{sha256[:DOC_ID_HEX_LENGTH]}"


@dataclass(frozen=True)
class InboxFile:
    path: Path
    sha256: str
    size: int
    #: Directory under inbox/, e.g. "vanguard" for inbox/vanguard/x.pdf. Empty when
    #: the file sat in the inbox root. Households stage downloads by institution and
    #: discarding that left every document ambiguous against a multi-institution
    #: config; it is a hint for triage, never proof of what a document is.
    source_directory: str = ""

    @property
    def doc_id(self) -> str:
        return doc_id_for(self.sha256)

    @property
    def suffix(self) -> str:
        return self.path.suffix.lower()

    @property
    def original_filename(self) -> str:
        return self.path.name


@dataclass
class Plan:
    """What registration *would* do, computed before anything moves."""

    inbox: InboxFile
    staging_path: Path
    registry_path: Path
    record: dict
    duplicate_of: str | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def is_duplicate(self) -> bool:
        return self.duplicate_of is not None

    def render(self, roots: Roots) -> str:
        rel = roots.relative
        if self.is_duplicate:
            return f"  = {self.inbox.original_filename}: duplicate of {self.duplicate_of}, left in place"
        lines = [
            f"  + {self.inbox.original_filename} -> {rel(self.staging_path)}",
            f"      record {rel(self.registry_path)}",
            f"      doc-id {self.inbox.doc_id}  sha256 {self.inbox.sha256[:12]}…  {self.inbox.size:,} bytes",
        ]
        lines += [f"      ! {n}" for n in self.notes]
        return "\n".join(lines)


# --- reading state ----------------------------------------------------------


#: Names that live in the inbox as documentation rather than as documents to
#: register. The bootstrap writes a README.md into inbox/, so without this an
#: unattended `pf register` would happily register its own instructions.
NOT_DOCUMENTS = {"readme.md", "readme.txt", "readme", "notes.md", ".ds_store"}


def scan_inbox(roots: Roots) -> list[InboxFile]:
    """Every file currently sitting in the inbox, in a stable order."""
    if not roots.inbox.is_dir():
        return []
    found = []
    for path in sorted(roots.inbox.rglob("*")):
        if not path.is_file() or path.name.startswith("."):
            continue
        if path.name.lower() in NOT_DOCUMENTS:
            continue
        source_directory = "/".join(path.parent.relative_to(roots.inbox).parts)
        found.append(
            InboxFile(
                path=path,
                sha256=sha256_of(path),
                size=path.stat().st_size,
                source_directory=source_directory,
            )
        )
    return found


def load_registry(roots: Roots) -> dict[str, dict]:
    """All registry records, keyed by sha256. Later duplicates win, and are
    reported by `check` — the schema cannot express cross-file uniqueness."""
    records: dict[str, dict] = {}
    if not roots.documents.is_dir():
        return records
    for path in sorted(roots.documents.rglob("*.yaml")):
        try:
            record = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError:
            continue
        if isinstance(record, dict) and record.get("sha256"):
            records[record["sha256"]] = record
    return records


def registry_path_for(roots: Roots, record: dict, year: int) -> Path:
    return roots.documents / str(year) / f"{record['doc-id']}.yaml"


# --- building records -------------------------------------------------------


def _now() -> str:
    """Second-resolution, offset-aware. Written once and never rewritten, so
    re-running registration does not churn the record (§2 determinism)."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _marker(field_name: str) -> str:
    return f"{UNKNOWN}: {field_name}>"


def guess_period(path: Path) -> str | None:
    """A date in the filename is a hint, never an answer.

    Used only to prefill `document-date` in the skeleton so a human has
    something to correct rather than a blank; `--finalize` still requires the
    field to be reviewed. Guessing silently is what §2 forbids.
    """
    # Capture the three components rather than re-splitting the matched text: a
    # filename like `txn_2022_2023.csv` — a year *range*, which is how Fidelity
    # names its per-plan exports — matched as a date, and splitting the normalized
    # string yielded two parts where three were expected, crashing registration
    # for every file in the inbox behind it. Reading the groups and letting `date`
    # reject the nonsense it produces (month 20) fixes both at once.
    match = re.search(r"((?:19|20)\d{2})[-_]?(\d{2})[-_]?(\d{2})", path.name)
    if not match:
        return None
    year, month, day = match.groups()
    try:
        return date(int(year), int(month), int(day)).isoformat()
    except ValueError:
        return None


def build_record(roots: Roots, inbox_file: InboxFile, *, retrieved: str | None = None) -> dict:
    """A skeleton record: everything derivable from the file itself, and
    explicit markers everywhere a human has to decide."""
    today = retrieved or date.today().isoformat()
    record = {
        "doc-id": inbox_file.doc_id,
        "sha256": inbox_file.sha256,
        "size": inbox_file.size,
        "path": f"{STAGING}/{inbox_file.doc_id}{inbox_file.suffix}",
        "original-filename": inbox_file.original_filename,
        **({"source-directory": inbox_file.source_directory}
           if inbox_file.source_directory else {}),
        "doc-type": _marker("doc-type"),
        "institution": _marker("institution"),
        "accounts": [],
        "owner": _marker("owner"),
        "retrieved": today,
        "registered": _now(),
        "retrieval": _marker("retrieval"),
        "description": _marker("description"),
        "status": "active",
        "history": [],
    }
    guessed = guess_period(inbox_file.path)
    if guessed:
        record["document-date"] = guessed
        record["history"].append(
            {
                "date": today,
                "change": "document-date prefilled from the filename",
                "reason": f"matched a date in {inbox_file.original_filename}; review before relying on it",
            }
        )
    return record


def registry_year(record: dict) -> int:
    """The year the record is filed under — the document's own date (§6.4),
    falling back to the registration year when the date is still a marker."""
    for key in ("period-end", "document-date", "period-start"):
        value = record.get(key)
        if isinstance(value, str) and re.match(r"^\d{4}-\d{2}-\d{2}$", value):
            return int(value[:4])
    registered = record.get("registered") or ""
    return int(registered[:4]) if registered[:4].isdigit() else date.today().year


def has_markers(record: dict) -> list[str]:
    """Field names in a record that still carry an unfilled judgment marker."""
    unfilled: list[str] = []

    def walk(node, prefix=""):
        if isinstance(node, dict):
            for key, value in node.items():
                walk(value, f"{prefix}{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{prefix}[{index}]")
        elif isinstance(node, str) and _MARKER_RE.search(node):
            unfilled.append(prefix)

    walk(record)
    return unfilled


# --- execution --------------------------------------------------------------


class RegistrationError(RuntimeError):
    pass


def execute(roots: Roots, plan: Plan, *, dry_run: bool = False) -> None:
    """Move one file into staging and write its record. Refuses to clobber."""
    if plan.is_duplicate:
        return
    if dry_run:
        return

    roots.raw.mkdir(parents=True, exist_ok=True)
    staging = roots.raw / STAGING
    staging.mkdir(parents=True, exist_ok=True)

    if plan.staging_path.exists():
        # Same content registered before but the record is gone: the file is
        # already where it belongs, so only the record needs rewriting.
        if sha256_of(plan.staging_path) != plan.inbox.sha256:
            raise RegistrationError(
                f"{roots.relative(plan.staging_path)} exists with different "
                "content; refusing to overwrite a raw file (Rule 2)"
            )
    else:
        shutil.move(str(plan.inbox.path), str(plan.staging_path))

    plan.registry_path.parent.mkdir(parents=True, exist_ok=True)
    if plan.registry_path.exists():
        existing = yaml.safe_load(plan.registry_path.read_text(encoding="utf-8")) or {}
        if existing.get("sha256") != plan.inbox.sha256:
            raise RegistrationError(
                f"{roots.relative(plan.registry_path)} already holds a different "
                "document; refusing to overwrite"
            )
        # Preserve the original `registered` timestamp: rewriting it would make
        # regeneration non-deterministic (§2).
        plan.record["registered"] = existing.get("registered", plan.record["registered"])
    atomic_write_text(
        plan.registry_path,
        yaml.safe_dump(plan.record, sort_keys=False, allow_unicode=True, width=100))


def plan_all(roots: Roots, files: list[InboxFile] | None = None) -> list[Plan]:
    registry = load_registry(roots)
    plans: list[Plan] = []
    seen: set[str] = set()
    for inbox_file in files if files is not None else scan_inbox(roots):
        if inbox_file.sha256 in seen:
            plans.append(
                _duplicate_plan(roots, inbox_file, "another file in this same batch")
            )
            continue
        seen.add(inbox_file.sha256)
        existing = registry.get(inbox_file.sha256)
        if existing:
            plans.append(
                _duplicate_plan(roots, inbox_file, existing.get("doc-id", "?"))
            )
            continue
        record = build_record(roots, inbox_file)
        year = registry_year(record)
        plans.append(
            Plan(
                inbox=inbox_file,
                staging_path=roots.raw / STAGING / f"{inbox_file.doc_id}{inbox_file.suffix}",
                registry_path=registry_path_for(roots, record, year),
                record=record,
            )
        )
    return plans


def _duplicate_plan(roots: Roots, inbox_file: InboxFile, other: str) -> Plan:
    return Plan(
        inbox=inbox_file,
        staging_path=roots.raw / STAGING / f"{inbox_file.doc_id}{inbox_file.suffix}",
        registry_path=roots.documents / "duplicate",
        record={},
        duplicate_of=other,
    )


# --- finalization -----------------------------------------------------------


def canonical_path(roots: Roots, record: dict) -> Path:
    """§6.5: <institution>/<account-slug>/<YYYY>/<YYYY-MM-DD>_<doc-type>[_qualifier]_<doc-id>.<ext>

    Refuses to build a path from markers, because that would bury an unanswered
    field inside a filename that looks authoritative.
    """
    unfilled = has_markers(record)
    blocking = [f for f in ("doc-type", "institution") if f in unfilled]
    if blocking:
        raise RegistrationError(
            f"{record.get('doc-id')}: cannot build a canonical path while "
            f"{', '.join(blocking)} is unanswered"
        )
    institution = str(record["institution"])
    accounts = record.get("accounts") or []
    account = str(accounts[0]) if accounts else _fallback_account_slug(record)
    date_str = _canonical_date(record)
    year = date_str[:4]
    doc_type = str(record["doc-type"]).replace("/", "-")
    qualifier = _qualifier(record)
    suffix = Path(str(record.get("original-filename", ""))).suffix.lower()
    name = f"{date_str}_{doc_type}"
    if qualifier:
        name += f"_{qualifier}"
    name += f"_{record['doc-id']}{suffix}"
    return roots.raw / institution / account / year / name


def _fallback_account_slug(record: dict) -> str:
    """Documents not tied to a single account use a descriptive slug (§6.5)."""
    accounts = record.get("accounts") or []
    if accounts:
        return str(accounts[0])
    owner = record.get("owner")
    if isinstance(owner, str) and owner in {"self", "spouse", "joint"}:
        return "household"
    return "household"


def _canonical_date(record: dict) -> str:
    for key in ("period-end", "document-date", "period-start"):
        value = record.get(key)
        if isinstance(value, str) and re.match(r"^\d{4}-\d{2}-\d{2}$", value):
            return value
    raise RegistrationError(
        f"{record.get('doc-id')}: no period-end, document-date, or period-start; "
        "a canonical filename needs a date (§6.5)"
    )


def _qualifier(record: dict) -> str:
    """Distinguishes documents that would otherwise collide: two statements for
    one period, a corrected form, a fuller re-download."""
    parts = []
    if record.get("supersedes"):
        parts.append("corrected")
    if record.get("status") == "superseded":
        parts.append("superseded")
    return "-".join(parts)


def finalize(roots: Roots, record: dict, *, dry_run: bool = False) -> Path | None:
    """Move a staged file to its canonical path and update the record.

    Returns the new path, or None if the record is already canonical.
    """
    current = roots.raw / str(record["path"])
    target = canonical_path(roots, record)
    if current == target:
        return None
    if not current.exists():
        raise RegistrationError(
            f"{record['doc-id']}: raw file missing at {roots.relative(current)}"
        )
    if target.exists() and sha256_of(target) != record["sha256"]:
        raise RegistrationError(
            f"canonical path {roots.relative(target)} is occupied by different content"
        )
    if dry_run:
        return target

    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(current), str(target))
    # §6.4: path may change after registration, and every change appends to
    # history with the date and reason.
    record["path"] = str(target.relative_to(roots.raw))
    record.setdefault("history", []).append(
        {
            "date": date.today().isoformat(),
            "change": f"moved to canonical path {record['path']}",
            "reason": "registration finalized once judgment fields were supplied",
        }
    )
    # Persist here rather than leaving it to the caller. The file has already
    # moved by this point: a caller that forgot the save left the registry
    # pointing at a path that no longer existed and the raw file sitting at a
    # path no record mentioned — both §13 violations, and neither visible until
    # extraction failed with "raw file missing". "the file moved" and "the record
    # knows where" are one fact, so they belong in one function. Callers that also
    # save are unaffected: save_record is idempotent and removes stale copies.
    save_record(roots, record)
    return target


def save_record(roots: Roots, record: dict) -> Path:
    """Write a record to its year-appropriate path, preserving `registered`.

    The filing year comes from the document's own date, which is usually unknown
    at phase one and supplied during finalization — so the year can move *after*
    a record has already been written. Writing the new copy without removing the
    old one leaves two records for one document, and `load_registry` keeps
    whichever it reads last, which is the stale one. The symptom is baffling from
    the other end: a document that was plainly finalized still reports itself as
    incomplete, and the raw file looks unregistered from the registry's side.
    """
    year = registry_year(record)
    path = roots.documents / str(year) / f"{record['doc-id']}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    # Atomic: this is the registry. A record truncated by a kill mid-write is a
    # document that has stopped existing, and the raw file it describes is still
    # there with no record pointing at it — a §13 violation that reads as data loss.
    atomic_write_text(
        path, yaml.safe_dump(record, sort_keys=False, allow_unicode=True, width=100))
    for stale in roots.documents.rglob(f"{record['doc-id']}.yaml"):
        if stale.resolve() != path.resolve():
            stale.unlink()
    return path


def load_record(roots: Roots, doc_id: str) -> dict | None:
    for path in roots.documents.rglob(f"{doc_id}.yaml"):
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    return None


def set_status(roots: Roots, record: dict, status: str, reason: str) -> Path:
    """Change a record's status and log why.

    The reason is required, not optional. A status that says "something is wrong
    with this" without saying what is indistinguishable from an accident, and
    the whole value of quarantine as a state is that a later reader can tell
    *deliberate exclusion* from *forgotten file*.
    """
    if status not in {"active", "superseded", "lost", "quarantined"}:
        raise RegistrationError(f"unknown status {status!r}")
    if not reason or not reason.strip():
        raise RegistrationError(
            f"{record.get('doc-id')}: a status change requires a reason "
            "(§6.4 — the history must say why, not just what)"
        )
    prior = record.get("status")
    if prior == status:
        return save_record(roots, record)
    record["status"] = status
    record.setdefault("history", []).append({
        "date": date.today().isoformat(),
        "change": f"status {prior} -> {status}: {reason.strip()}",
        "reason": reason.strip(),
    })
    path = save_record(roots, record)
    # Status is what generation filters on, so changing it must invalidate the
    # record cache or the very next in-process generate still sees the old
    # status. Separate cron stages run in separate processes and never noticed;
    # a single process doing audit-then-generate published a quarantined
    # document's postings anyway. Importing lazily avoids a module cycle.
    try:
        from . import generate as _generate

        _generate.clear_caches()
    except Exception:  # noqa: BLE001 - a stale cache is bad, a crash is worse
        pass
    return path


def quarantined(roots: Roots) -> list[dict]:
    """Records excluded from generation because their data is suspect."""
    return sorted(
        (r for r in load_registry(roots).values() if r.get("status") == "quarantined"),
        key=lambda r: r.get("doc-id", ""),
    )


def verify_raw(roots: Roots) -> list[str]:
    """§13: every record not marked `lost` has its file present with a matching
    hash. Returns human-readable problems; empty means healthy."""
    problems: list[str] = []
    for record in load_registry(roots).values():
        status = record.get("status")
        path = roots.raw / str(record.get("path", ""))
        if status == "lost":
            continue
        if not record.get("path"):
            problems.append(f"{record.get('doc-id')}: no path recorded")
        elif not path.exists():
            problems.append(f"{record.get('doc-id')}: raw file missing at {path}")
        elif sha256_of(path) != record.get("sha256"):
            problems.append(f"{record.get('doc-id')}: raw file hash does not match the registry")
    return problems
