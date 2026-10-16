#!/usr/bin/env python3
"""Refuse to commit personal financial data into this public repository.

DATA_ARCHITECTURE.md §5.2 requires a pre-commit check that rejects commits
adding data-like files outside ``tests/fixtures/``, or content matching
account-number and SSN patterns. This is that check.

It is deliberately a standalone stdlib-only script rather than a module inside
``src/personal_finance``: a guard whose job is to run on every commit must not
depend on a virtualenv being created first, or on a package being importable.
If this script needs a dependency to run, it will be bypassed the first time
it is inconvenient, and then it protects nothing.

Usage:
    scripts/leakcheck.py --staged        # what .githooks/pre-commit runs
    scripts/leakcheck.py --all           # every tracked file (audit mode)
    scripts/leakcheck.py --path FILE     # one specific file

Known-good matches (synthetic fixture numbers) are declared in ``leakcheck.allow``
at the repository root. Listing a number there is itself a statement that the
number is fake, which is the point: it makes the synthetic corpus auditable
instead of merely tolerated.

Exit status: 0 clean, 1 findings, 2 usage/environment error.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

# --- configuration ----------------------------------------------------------

# Extensions that hold financial documents. A file with one of these names does
# not belong in a public repository no matter what is inside it, because the
# filename alone is often revealing and the contents usually are.
DATA_EXTENSIONS = {
    ".beancount",
    ".csv",
    ".eml",
    ".gz",
    ".heic",
    ".jpeg",
    ".jpg",
    ".numbe",
    ".ofx",
    ".pdf",
    ".png",
    ".qif",
    ".qfx",
    ".tar",
    ".tif",
    ".tiff",
    ".xls",
    ".xlsx",
    ".zip",
}

# Directories where synthetic data-like files are expected and allowed.
ALLOWED_DATA_DIRS = ("tests/fixtures/", "reference/")

# Paths never scanned: not part of the published content.
SKIP_PREFIXES = (".venv/", "venv/", ".git/", "node_modules/", "data/", "derived/")

# Binary-ish files whose text we do not attempt to read.
BINARY_SUFFIXES = {".png", ".jpg", ".jpeg", ".heic", ".tif", ".tiff", ".gz", ".zip", ".pdf"}

# Content patterns. Each is (rule_name, compiled_regex).
CONTENT_RULES = [
    # Social Security numbers, the canonical form.
    ("ssn", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
    # Long standalone digit runs: account numbers, card numbers, routing numbers.
    # Bounded so that a 64-character hex digest does not trip it: the run must
    # not be adjacent to a letter, which rules out hash fragments.
    (
        "long-digit-run",
        re.compile(r"(?<![0-9A-Za-z.-])\d{9,17}(?![0-9A-Za-z.-])"),
    ),
    # Aggregator credentials. Plaid access tokens are the shape we would most
    # plausibly leak; the pattern is documented and stable. The value class
    # deliberately excludes quotes and backslashes so a match is the credential
    # itself and not the surrounding source text — a match that runs past the
    # token cannot be allowlisted, and unallowable findings get bypassed.
    ("aggregator-token", re.compile(r"\b(sandbox|development|live)-[0-9a-f]{20,}\b", re.I)),
    (
        "aggregator-access-token",
        re.compile(r"\baccess-(live|sandbox|development)-[A-Za-z0-9]{16,}", re.I),
    ),
    # Generic secret assignment.
    (
        "secret-assignment",
        re.compile(
            r"\b(?:client[_-]?secret|api[_-]?key|secret|password|access[_-]?token)\b"
            r"\s*[:=]\s*[\"']?[A-Za-z0-9_\-./+=]{12,}",
            re.I,
        ),
    ),
    # Inference-host keys. The `sk-` prefix is the stable part of the shape for
    # OpenAI-compatible providers and litellm master keys, and it is the credential
    # this pipeline is most likely to be handed first. Caught only as a value, never
    # as a bare mention, so documentation naming the scheme stays clean.
    ("inference-key", re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b")),
    # Shell-style secret assignment. The generic `secret-assignment` rule above
    # requires a lowercase word boundary, so the form this project actually uses —
    # `PF_AUDIT_API_KEY=...`, `PLAID_SECRET=...` in an env file — slipped straight
    # through it. Uppercase-with-underscores names ending in a secret-ish suffix,
    # assigned a value of eight characters or more.
    (
        "env-secret-assignment",
        re.compile(
            r"\b[A-Z][A-Z0-9]*_(?:API_KEY|API_SECRET|SECRET|TOKEN|PASSWORD|"
            r"ACCESS_TOKEN|MASTER_KEY)\b\s*=\s*[\"']?\S{8,}"),
    ),
    ("private-key-block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
]

# Lines that look like a digest or identifier rather than an account number.
# Requiring at least one letter is the whole point: a 16-digit card number is
# also a legal hex string, and a suppression rule that cannot tell the two
# apart would excuse the exact thing it is supposed to catch.
_HEXISH = re.compile(r"\b[0-9a-fA-F]{16,}\b")
_UUIDISH = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-")


def looks_like_hash(text: str) -> bool:
    if _UUIDISH.search(text):
        return True
    return any(
        any(c.isalpha() for c in match.group(0)) for match in _HEXISH.finditer(text)
    )


@dataclass
class Finding:
    path: str
    line: int
    rule: str
    excerpt: str

    def render(self) -> str:
        return f"{self.path}:{self.line}: [{self.rule}] {self.excerpt}"


# --- helpers ----------------------------------------------------------------


def repo_root() -> Path:
    out = run(["git", "rev-parse", "--show-toplevel"])
    if not out:
        die("not inside a git repository")
    # git prints a trailing newline; a Path built from it would carry that
    # newline into every later `git -C` argument and fail confusingly.
    return Path(out.strip())


def run(argv: list[str]) -> str | None:
    try:
        completed = subprocess.run(
            argv, capture_output=True, text=True, check=False
        )
    except OSError:
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout


def die(message: str) -> "None":
    print(f"leakcheck: error: {message}", file=sys.stderr)
    raise SystemExit(2)


def load_allowlist(root: Path) -> set[str]:
    """Strings declared as known-synthetic. A finding whose matched text is
    listed here is suppressed."""
    path = root / "leakcheck.allow"
    if not path.exists():
        return set()
    allowed = set()
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        allowed.add(line)
    return allowed


def masked(match_text: str) -> str:
    """Show enough to identify the finding without reproducing it in full.

    The tool's own output must not become a leak channel (AGENTS.md Rule 4).
    """
    text = match_text.strip()
    if len(text) <= 8:
        return text[0] + "*" * (len(text) - 1)
    return f"{text[:3]}…{text[-2:]} ({len(text)} chars)"


def skipped(path: str) -> bool:
    return path.startswith(SKIP_PREFIXES) or "/.venv/" in f"/{path}"


def check_path_shape(rel: str) -> list[Finding]:
    """Rule 1: data-like filenames outside the fixture allowlist."""
    ext = os.path.splitext(rel)[1].lower()
    if ext not in DATA_EXTENSIONS:
        return []
    if rel.startswith(ALLOWED_DATA_DIRS):
        return []
    return [Finding(rel, 0, f"data-like-extension{ext}", "<filename>")]


def check_content(rel: str, text: str, allow: set[str]) -> list[Finding]:
    findings: list[Finding] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        for rule, pattern in CONTENT_RULES:
            for match in pattern.finditer(line):
                matched = match.group(0)
                if matched in allow:
                    continue
                # A hash or document id explains a long digit run, but only if
                # the run is actually adjacent to the hex letters.
                if rule == "long-digit-run":
                    window = line[max(0, match.start() - 8): match.end() + 8]
                    if looks_like_hash(window):
                        continue
                findings.append(Finding(rel, lineno, rule, masked(matched)))
    return findings


def staged_files(root: Path) -> list[str]:
    out = run(["git", "-C", str(root), "diff", "--cached", "--name-only", "--diff-filter=ACM"])
    if out is None:
        die("could not read the staged file list")
    return [p for p in out.splitlines() if p and not skipped(p)]


def tracked_files(root: Path) -> list[str]:
    out = run(["git", "-C", str(root), "ls-files"])
    if out is None:
        die("could not read the tracked file list")
    return [p for p in out.splitlines() if p and not skipped(p)]


def staged_blob(root: Path, rel: str) -> str | None:
    """Content as staged, not as it sits on disk."""
    out = run(["git", "-C", str(root), "show", f":{rel}"])
    return out


def read_worktree(root: Path, rel: str) -> str | None:
    try:
        return (root / rel).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


# --- main -------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    scope = parser.add_mutually_exclusive_group(required=True)
    scope.add_argument("--staged", action="store_true", help="check staged content")
    scope.add_argument("--all", action="store_true", help="check every tracked file")
    scope.add_argument("--path", metavar="FILE", help="check one file path")
    parser.add_argument("--quiet", action="store_true", help="only print the summary line")
    args = parser.parse_args(argv)

    root = repo_root()
    allow = load_allowlist(root)

    findings: list[Finding] = []
    scanned = 0

    if args.path:
        rel = os.path.relpath(os.path.abspath(args.path), root)
        targets = [rel]
        reader = read_worktree
    elif args.staged:
        targets = staged_files(root)
        reader = staged_blob
    else:
        targets = tracked_files(root)
        reader = read_worktree

    for rel in targets:
        scanned += 1
        findings.extend(check_path_shape(rel))
        if os.path.splitext(rel)[1].lower() in BINARY_SUFFIXES:
            continue
        content = reader(root, rel)
        if content is None:
            continue
        findings.extend(check_content(rel, content, allow))

    if not args.quiet:
        for finding in findings:
            print(finding.render())

    if findings:
        print(
            f"\nleakcheck: {len(findings)} finding(s) across {scanned} file(s). "
            "This repository must contain no personal financial data (§5.2).",
            file=sys.stderr,
        )
        print(
            "  If a match is a synthetic fixture value, add the exact string to "
            "leakcheck.allow with a comment saying it is fake.",
            file=sys.stderr,
        )
        print(
            "  Do not bypass this hook to commit real data. Delete it instead.",
            file=sys.stderr,
        )
        return 1

    print(f"leakcheck: clean ({scanned} file(s) scanned)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
