"""Registration and extraction: interfaces, not implementations.

`pf register` and `pf extract` are the two steps that turn an inbox file into a
registry record and a registry record into T1. They are deliberately **not
implemented in this change**: the bootstrap, the schemas, and the boundary
checks had to exist first, and the extractors are their own body of work.

What lives here is the contract they will implement, written as real types so
that (a) the schema work in this change is checked against an actual consumer,
and (b) whoever implements them is not free to invent a different shape.

The rules they must honor, restated from the specification so they are next to
the code that enforces them:

- Nothing in `raw/` is ever modified, renamed, or deleted (Rule 2). New files
  enter only through registration from `inbox/`.
- A document identifier is `d-` plus the first 16 hex characters of the file's
  SHA-256 (§6.3). A duplicate hash is a duplicate file: discard, no new record.
- Registration writes a record with judgment fields left as `<UNKNOWN: ...>`
  markers; a human or agent fills them, and validation refuses the markers.
- Extraction transcribes and judges nothing (§8). No categories, no account
  selection, no reconciling.
- Every extracted transaction carries a stable `record-id` so overlapping
  downloads deduplicate (§8).
"""

from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from .paths import Roots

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
    """`d-` + first 16 hex characters (§6.3)."""
    if len(sha256) < DOC_ID_HEX_LENGTH:
        raise ValueError(f"not a sha256: {sha256!r}")
    return f"{DOC_ID_PREFIX}{sha256[:DOC_ID_HEX_LENGTH]}"


@dataclass(frozen=True)
class InboxFile:
    """A file waiting in `inbox/`, before it is anything to the system."""

    path: Path
    sha256: str
    size: int

    @property
    def doc_id(self) -> str:
        return doc_id_for(self.sha256)

    @property
    def original_filename(self) -> str:
        return self.path.name


@dataclass(frozen=True)
class RegistrationPlan:
    """What registration *would* do, computed before anything is moved.

    Registration is destructive in the sense that it moves a file out of the
    inbox, so the plan is separable from its execution: `--dry-run` prints it,
    a human reviews it, and only then does the move happen.
    """

    inbox: InboxFile
    raw_path: Path
    registry_path: Path
    record: dict
    duplicate_of: str | None = None

    @property
    def is_duplicate(self) -> bool:
        return self.duplicate_of is not None


class Registrar(ABC):
    """Brings a file from `inbox/` into `raw/` plus the registry (§6.2)."""

    @abstractmethod
    def scan_inbox(self) -> Iterable[InboxFile]: ...

    @abstractmethod
    def plan(self, inbox_file: InboxFile) -> RegistrationPlan: ...

    @abstractmethod
    def execute(self, plan: RegistrationPlan, *, dry_run: bool = False) -> None: ...


class Extractor(ABC):
    """Transcribes one registered document into T1 (§8)."""

    #: Format this extractor handles, e.g. "plaid/transactions-sync".
    format_name: str = ""

    @abstractmethod
    def can_handle(self, record: dict) -> bool: ...

    @abstractmethod
    def extract(self, record: dict, raw_path: Path) -> dict: ...


@dataclass
class NotImplementedCommand:
    command: str
    detail: str

    def render(self) -> str:
        return (
            f"{self.command} is not implemented in this change.\n\n"
            f"{self.detail}\n\n"
            "The schemas that will govern its output are in schemas/, and\n"
            "tests/fixtures/ holds synthetic inputs it must satisfy."
        )


def register_unimplemented() -> NotImplementedCommand:
    return NotImplementedCommand(
        "pf register",
        "Registration computes each inbox file's SHA-256, discards duplicates,\n"
        "moves the file into raw/ under its canonical name (§6.5), and writes a\n"
        "registry record with judgment fields left as <UNKNOWN> markers.",
    )


def extract_unimplemented() -> NotImplementedCommand:
    return NotImplementedCommand(
        "pf extract",
        "Extraction transcribes one registered document into\n"
        "data/extracted/<YYYY>/<doc-id>.json, faithful to the document's own\n"
        "terms, then verifies it against the document's internal totals (§8).",
    )


def build_registrar(roots: Roots) -> Registrar:
    raise NotImplementedError("registration lands with the ingestion change")


def build_extractors(roots: Roots) -> list[Extractor]:
    raise NotImplementedError("extraction lands with the ingestion change")
