"""Preflight checks: the boundary between the public and private repositories.

AGENTS.md Rule 1 and DATA_ARCHITECTURE.md §5.2 make the public repository's
cleanliness a hard requirement, and §4 makes `data/` a separate private
repository nested inside it. The `.gitignore` rule is the only automated guard
today, and a single mis-edited ignore line silently turns every later commit
into a leak. These checks refuse to let the bootstrap proceed past a broken
boundary.

Each check returns a `Check`; `preflight()` aggregates them and reports which
failures are fatal.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass

from .paths import Roots


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str
    fatal: bool = True

    def render(self) -> str:
        mark = "ok  " if self.ok else ("FAIL" if self.fatal else "warn")
        return f"  [{mark}] {self.name}: {self.detail}"


def _git(root, *args: str) -> tuple[int, str]:
    try:
        completed = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:  # git missing entirely
        return 127, str(exc)
    return completed.returncode, (completed.stdout or "").strip()


def check_repo_root(roots: Roots) -> Check:
    spec = roots.repo / "DATA_ARCHITECTURE.md"
    return Check(
        "repo-root",
        spec.exists(),
        f"repository root at {roots.repo}"
        if spec.exists()
        else f"DATA_ARCHITECTURE.md not found at {roots.repo}",
    )


def check_public_ignores_data(roots: Roots) -> Check:
    """The public repository must ignore data/ entirely (§4)."""
    # Ask about `data/`, not `data`: the ignore rule is `data/`, which git
    # matches only against directories, and before the bootstrap runs there is
    # no directory for git to consult. Testing the trailing-slash form is the
    # only way to check the rule as written rather than accidentally checking
    # whether some *file* named data matches.
    rc, _ = _git(roots.repo, "check-ignore", "-q", "data/")
    if rc == 0:
        return Check("public-ignores-data", True, "git ignores data/")
    if rc == 1:
        return Check(
            "public-ignores-data",
            False,
            "the public repository does not ignore data/ — add `data/` to "
            ".gitignore before bootstrapping, or personal data will be "
            "committable here",
        )
    return Check(
        "public-ignores-data",
        False,
        f"`git check-ignore` failed (rc={rc}); is {roots.repo} a git repository?",
    )


def check_data_untracked(roots: Roots) -> Check:
    """No file under data/ may be tracked or staged by the public repository."""
    _, tracked = _git(roots.repo, "ls-files", "--", "data")
    _, staged = _git(roots.repo, "diff", "--cached", "--name-only", "--", "data")
    offenders = [p for p in f"{tracked}\n{staged}".splitlines() if p]
    if offenders:
        return Check(
            "data-untracked",
            False,
            f"the public repository tracks {len(offenders)} file(s) under data/, "
            f"starting {offenders[0]} — untrack them with "
            "`git rm -r --cached data` before bootstrapping",
        )
    return Check("data-untracked", True, "nothing under data/ is tracked here")


def check_data_is_private_repo(roots: Roots) -> Check:
    """data/ must be its own git repository, not a plain directory (§4)."""
    if not roots.data.exists():
        return Check("data-is-private-repo", True, "data/ does not exist yet")
    git = roots.data / ".git"
    if git.exists():
        rc, top = _git(roots.data, "rev-parse", "--show-toplevel")
        same = rc == 0 and top == str(roots.data)
        return Check(
            "data-is-private-repo",
            same,
            f"data/ is its own git repository at {top}"
            if same
            else "data/ has a .git entry that does not resolve to itself — "
            "it may be a submodule or a stray file",
        )
    return Check(
        "data-is-private-repo",
        False,
        "data/ exists but is not a git repository; the bootstrap will run "
        "`git init` in it, which is safe but is a change to a directory this "
        "tool did not create",
        # Not fatal: initializing a repository where one is missing is exactly
        # what bootstrap is for. What *is* fatal is a .git that resolves
        # somewhere else, because that means the tree is a submodule or a
        # stray file and writing into it would land in the wrong repository.
        fatal=False,
    )


def check_data_no_remote(roots: Roots) -> Check:
    """§5.3: the private repository never has a third-party remote."""
    if not (roots.data / ".git").exists():
        return Check("data-no-third-party-host", True, "no private repo yet")
    _, out = _git(roots.data, "remote", "-v")
    remotes = {line.split()[1] for line in out.splitlines() if line.strip()}
    third_party = [
        url
        for url in remotes
        if "github.com" in url
        or "gitlab.com" in url
        or "bitbucket.org" in url
        or url.startswith("https://")
    ]
    if third_party:
        return Check(
            "data-no-third-party-host",
            False,
            f"the private repository has remote(s) that look like third-party "
            f"hosts: {', '.join(sorted(third_party))} — §5.3 allows only a bare "
            "repository on the household NAS",
        )
    return Check(
        "data-no-third-party-host",
        True,
        "no third-party remote on the private repository"
        + ("" if remotes else " (no remotes at all)"),
    )


def check_data_state(roots: Roots, allow_existing: bool) -> Check:
    """Abort unless data/ is absent or empty, unless explicitly overridden."""
    if not roots.data.exists():
        return Check("data-empty-or-forced", True, "data/ does not exist yet")
    children = sorted(p.name for p in roots.data.iterdir())
    if not children:
        return Check("data-empty-or-forced", True, "data/ exists and is empty")
    # A tree the bootstrap itself created is safe to top up; anything else is
    # somebody's data and must not be touched without an explicit order.
    created_by_us = {".git", ".gitignore", "README.md", "inbox", "raw", "derived",
                     "documents", "extracted", "config", "ledger", "tax"}.issuperset(
        children
    )
    if created_by_us or allow_existing:
        return Check(
            "data-empty-or-forced",
            True,
            f"data/ has {len(children)} entries; the bootstrap will top up what "
            "is missing and overwrite nothing",
            fatal=False,
        )
    return Check(
        "data-empty-or-forced",
        False,
        f"data/ already contains {', '.join(children[:6])}"
        f"{'…' if len(children) > 6 else ''} and was not created by this "
        "tooling. Refusing to write into it. Re-run with --allow-existing only "
        "if you are certain nothing here would be overwritten.",
    )


def check_dependencies(roots: Roots) -> Check:
    """The venv must exist for schema and ledger validation."""
    missing = []
    for module, pip_name in (("yaml", "PyYAML"), ("jsonschema", "jsonschema")):
        try:
            __import__(module)
        except ImportError:
            missing.append(pip_name)
    if missing:
        return Check(
            "dependencies",
            False,
            f"missing Python packages: {', '.join(missing)} — run "
            "scripts/setup-env.sh",
            fatal=False,
        )
    return Check("dependencies", True, "yaml and jsonschema importable")


def check_private_gitignore(roots: Roots) -> Check:
    """data/.gitignore must exclude raw/, inbox/, derived/ (§5.1) and secrets/ (§5.7)."""
    path = roots.data / ".gitignore"
    if not path.exists():
        return Check(
            "private-gitignore",
            True,
            "data/.gitignore not written yet",
            fatal=False,
        )
    text = path.read_text(encoding="utf-8")
    missing = [d for d in ("inbox/", "raw/", "derived/") if d not in text]
    if missing:
        return Check(
            "private-gitignore",
            False,
            f"data/.gitignore does not ignore {', '.join(missing)} — raw files "
            "would be committed to the private repository",
        )
    if "secrets/" not in text:
        # A setup that can hold credentials but does not ignore them is one bad
        # `git add -A` away from putting a key in the repository's permanent
        # history, where the only fix is a force-push and a rotation.
        return Check("private-gitignore", False,
                     "data/.gitignore does not ignore secrets/ (§5.7) — credentials "
                     "would be committable; add `secrets/` to the file")
    return Check("private-gitignore", True, "inbox/, raw/, derived/, secrets/ are ignored")


def preflight(roots: Roots, allow_existing: bool = False) -> list[Check]:
    return [
        check_repo_root(roots),
        check_public_ignores_data(roots),
        check_data_untracked(roots),
        check_data_is_private_repo(roots),
        check_data_no_remote(roots),
        check_data_state(roots, allow_existing),
        check_dependencies(roots),
        check_private_gitignore(roots),
    ]


def failed(checks: list[Check]) -> list[Check]:
    return [c for c in checks if not c.ok and c.fatal]
