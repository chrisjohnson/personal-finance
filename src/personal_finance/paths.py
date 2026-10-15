"""Path resolution for the personal-finance tooling.

Every path in this system is resolved relative to the repository root, never to
the current working directory, and the data root is located through
configuration (DATA_ARCHITECTURE.md §4, AGENTS.md Rule 6). This module is the
only place allowed to know where things live.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

#: Environment variable that overrides the data root. Documented in README.md
#: and checked by `pf check --preflight`.
DATA_ROOT_ENV = "FINANCE_DATA_ROOT"

#: Markers that identify the repository root when walking upward.
_ROOT_MARKERS = ("DATA_ARCHITECTURE.md", ".git")


class PathError(RuntimeError):
    """The repository or data root could not be located."""


def find_repo_root(start: Path | None = None) -> Path:
    """Locate the public repository root.

    Prefers the marker-based walk from the caller's directory, then falls back
    to this file's own location, so the answer does not depend on where the
    process was started from.
    """
    candidates = []
    if start is not None:
        candidates.append(Path(start).resolve())
    candidates.append(Path(__file__).resolve().parent)

    for base in candidates:
        for directory in [base, *base.parents]:
            if all((directory / marker).exists() for marker in _ROOT_MARKERS):
                return directory
    # A worktree has a .git *file* rather than a directory; the check above
    # already accepts either, but an unpacked source tree without git must
    # still work, so fall back to the spec file alone.
    for base in candidates:
        for directory in [base, *base.parents]:
            if (directory / "DATA_ARCHITECTURE.md").exists():
                return directory
    raise PathError(
        "could not find the repository root (looked for DATA_ARCHITECTURE.md "
        "and .git upward from "
        f"{start or Path.cwd()})"
    )


@dataclass(frozen=True)
class Roots:
    """The two roots everything else is expressed against."""

    repo: Path
    data: Path

    @property
    def inbox(self) -> Path:
        return self.data / "inbox"

    @property
    def raw(self) -> Path:
        return self.data / "raw"

    @property
    def documents(self) -> Path:
        return self.data / "documents"

    @property
    def extracted(self) -> Path:
        return self.data / "extracted"

    @property
    def config(self) -> Path:
        return self.data / "config"

    @property
    def ledger(self) -> Path:
        return self.data / "ledger"

    @property
    def tax(self) -> Path:
        return self.data / "tax"

    @property
    def derived(self) -> Path:
        return self.data / "derived"

    def relative(self, path: Path) -> str:
        """Display path relative to the repo root, or absolute if outside it."""
        try:
            return str(path.relative_to(self.repo))
        except ValueError:
            return str(path)


def resolve_roots(
    repo: Path | str | None = None, data: Path | str | None = None
) -> Roots:
    """Resolve the repository and data roots.

    `data` wins over the environment, which wins over the default `data/` at the
    repository root (§4). An explicit relative value is resolved against the
    repository root, not the caller's cwd.
    """
    repo_root = Path(repo).resolve() if repo else find_repo_root()
    if data:
        data_root = Path(data)
        data_root = (
            data_root
            if data_root.is_absolute()
            else (repo_root / data_root)
        ).resolve()
    elif os.environ.get(DATA_ROOT_ENV):
        data_root = Path(os.environ[DATA_ROOT_ENV]).expanduser().resolve()
    else:
        data_root = repo_root / "data"
    return Roots(repo=repo_root, data=data_root)
