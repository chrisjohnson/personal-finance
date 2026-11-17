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

The rules:

``data-like-extension<ext>``
    a data-like filename outside ``tests/fixtures/`` or ``reference/``.
``ssn``, ``long-digit-run``, ``aggregator-token``,
``aggregator-access-token``, ``secret-assignment``,
``env-secret-assignment``, ``private-key-block``
    content matching the shape of an identifier or a credential.
``real-amount``
    a money-shaped decimal literal whose absolute value equals a balance or a
    transaction amount in the household's private raw log. Rule 1 bans amounts
    in *any* file, which a shape pattern cannot express — a balance with cents
    in it looks like nothing at all until you know it is somebody's actual
    credit-card balance. So this rule asks the real data instead of guessing at
    shapes: at runtime it reads the raw log through ``beangulp_plaid.rawlog``
    (imported from ``apps/plaid-beangulp``, read-only, no network) and builds
    the set of every non-round snapshot balance and every non-round absolute
    transaction amount. A committed file containing one of those numbers is a
    finding.

    What counts as a money-shaped literal is the whole of its precision. Two
    decimal places, at least a dollar, and not a section reference or a version:
    ``§9.6``, ``### 9.10``, ``Python 3.10+`` and ``Decimal("0.01")`` are numbers
    too, and a rule that flags them reports several hundred findings on a
    repository that has never leaked a cent. A guard that cries wolf is a guard
    that gets bypassed, and then it protects nothing — the same reason round
    (integer-dollar) values are excluded. A coincidental synthetic fixture value
    that really does trip it belongs in ``leakcheck.allow``, like any other.

    Three properties this rule has to keep. It never embeds an amount itself —
    the set is computed at runtime, so the checker is safe to publish. Its
    output never prints a matching value — a finding names file and line only,
    because tool output is not allowed to become a leak channel (Rule 4). And
    it degrades to nothing rather than to a crash or a false alarm: when no
    store is present — a fresh clone, CI, this script on a machine with only the
    public repository — the set is empty and the rule is vacuous.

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
import decimal
import importlib
import json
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


# --- the real-amount rule -----------------------------------------------------

# A money-shaped decimal literal: optional sign, optional thousands grouping,
# and exactly two fractional digits — the canonical form of a dollar amount, and
# the form the raw log stores balances and amounts in. The lookarounds stop a
# fragment of a longer number (the tail of a hex digest, the month and day of a
# dotted date) from being read as an amount.
#
# Two decimals, not "any decimal", is a deliberate precision choice. Run against
# this repository, a bare `\d+\.\d+` reports several hundred section references
# (§9.6), version numbers (Python 3.12), and quantize constants, and a guard that
# cries wolf is a guard that gets bypassed within a week. Money has two decimal
# places; so does every value in the store.
_AMOUNT_LITERAL = re.compile(r"(?<![\d.,])(-?(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2})(?![\d.])")

# Below a dollar, a money-shaped literal in this codebase is a rate, a fraction,
# or a rounding constant (`Decimal("0.01")`), never the household figure this
# rule hunts. Same reasoning as the round values: generic, so not evidence.
MIN_AMOUNT = decimal.Decimal("1.00")

# A markdown heading line: `### 9.10 Physical assets`. The number there is a
# section number. Only markdown — a `#` at the start of a Python line is a
# comment, and a household amount hidden in a code comment is precisely one of
# the two leaks this rule was written for.
_HEADING_LINE = re.compile(r"^\s*#{1,6}\s")
MARKDOWN_SUFFIXES = (".md", ".markdown")

# Other contexts where a money-shaped literal is a reference rather than an
# amount: `§9.10`, "see version 2.0", `Python 3.10`, or a comparison/pin (`>=`,
# `==`) — the forms this repository is full of.
_REFERENCE_BEFORE = re.compile(
    r"(?:§|#{1,6}|[=<>~!]=|\b(?:python|version|vs|v)\b)\s*$", re.I
)
# …and a trailing `+` or `/` is a version range ("3.10+", "3.10/3.12").
_REFERENCE_AFTER = ("+", "/")

# Vendored, machine-generated bundles are not authored content: nobody typed the
# decimals in a minified third-party library into a comment, so they cannot be
# the leak this rule is for. (Other rules still scan them.)
VENDORED_SUFFIXES = (".min.js",)

# The excerpt a real-amount finding carries. A constant on purpose: the number
# is the personal data, so the only safe thing to say about it is where it is.
AMOUNT_EXCERPT = "<amount withheld>"

# The app whose private store the rule reads, relative to the repository root.
PLAID_APP_DIR = ("apps", "plaid-beangulp")


def parse_amount(text: object) -> decimal.Decimal | None:
    """The exact decimal (Rule 2) a stored value or a literal means, or None.

    None means "not a value worth banning": unparseable, not finite, round, or
    under a dollar. Round values — whole dollars — are the shape of every
    example in every document, and sub-dollar literals in this codebase are
    rates and rounding constants; banning either would make the check noise, and
    noise gets bypassed.
    """
    if text is None:
        return None
    try:
        value = abs(decimal.Decimal(str(text).replace(",", "").strip()))
    except (decimal.InvalidOperation, TypeError, ValueError):
        return None
    if not value.is_finite():
        return None
    if value == value.to_integral_value() or value < MIN_AMOUNT:
        return None
    return value


def _import_rawlog(root: Path):
    """(config, rawlog) from the app in this checkout, or None.

    Importing, rather than parsing ``out/raw`` here, is deliberate: the raw log
    is the application's data and only the application may define its layout
    (AGENTS.md, operating protocol — and reading is the permitted tier). The
    import is stdlib-only and read-only; no network, no writes.
    """
    app_dir = root.joinpath(*PLAID_APP_DIR)
    if not (app_dir / "beangulp_plaid" / "rawlog.py").is_file():
        return None  # a checkout without the app: nothing to read, stay quiet
    if str(app_dir) not in sys.path:
        sys.path.insert(0, str(app_dir))
    # Dynamic on purpose. A static `from beangulp_plaid import ...` would make
    # the guard depend on the app being importable, which is the dependency this
    # script exists to avoid; importlib keeps the coupling to a lookup that can
    # fail, and the AST check in tests/test_leakcheck.py plus the stdlib-only
    # rule in the docstring stay true.
    try:
        config = importlib.import_module("beangulp_plaid.config")
        rawlog = importlib.import_module("beangulp_plaid.rawlog")
    except Exception as exc:  # noqa: BLE001 — a guard that crashes gets bypassed
        print(
            "leakcheck: warning: real-amount rule disabled (could not import "
            f"beangulp_plaid.rawlog: {exc.__class__.__name__})",
            file=sys.stderr,
        )
        return None
    return config, rawlog


def _snapshot_records(rawlog, env: str) -> list:
    """Every balance snapshot record for the env, torn batch skipped.

    ``rawlog.all_snapshots`` is a strict reader: it raises on a half-written
    file where ``replay`` skips it. Falling back to a per-file read keeps one
    crashed write from blinding the guard to a whole environment's balances.
    """
    try:
        return list(rawlog.all_snapshots(env))
    except (OSError, ValueError):
        out: list = []
        for path in rawlog.batch_files(env):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue  # a torn write from a crash: skip, the next batch heals
            if isinstance(record, dict):
                out.extend(record.get("snapshots") or [])
        return out


def load_forbidden_amounts(root: Path) -> set[decimal.Decimal]:
    """Every amount in the private store worth banning: non-round, at least a
    dollar, taken from the balance snapshots and the replayed transactions.

    Read-only, offline, and empty when there is no store — the normal case for a
    public-repository checkout, a worktree, and CI.
    """
    mods = _import_rawlog(root)
    if mods is None:
        return set()
    config, rawlog = mods
    forbidden: set[decimal.Decimal] = set()
    raw_root = Path(getattr(config, "OUT_DIR", "")) / "raw"
    env_dirs = [] if not raw_root.is_dir() else sorted(
        p for p in raw_root.iterdir() if p.is_dir()
    )
    for env_dir in env_dirs:
        env = env_dir.name
        try:
            for record in _snapshot_records(rawlog, env):
                if isinstance(record, dict):
                    amount = parse_amount(record.get("balance"))
                    if amount is not None:
                        forbidden.add(amount)
            for row in (rawlog.replay(env) or {}).values():
                if isinstance(row, dict):
                    amount = parse_amount(row.get("amount"))
                    if amount is not None:
                        forbidden.add(amount)
        except Exception as exc:  # noqa: BLE001 — keep the other environments
            print(
                "leakcheck: warning: real-amount rule read no amounts from one "
                f"environment ({exc.__class__.__name__})",
                file=sys.stderr,
            )
    return forbidden


def check_path_shape(rel: str) -> list[Finding]:
    """Rule 1: data-like filenames outside the fixture allowlist."""
    ext = os.path.splitext(rel)[1].lower()
    if ext not in DATA_EXTENSIONS:
        return []
    if rel.startswith(ALLOWED_DATA_DIRS):
        return []
    return [Finding(rel, 0, f"data-like-extension{ext}", "<filename>")]


def _is_reference(line: str, match: "re.Match[str]") -> bool:
    """True when a money-shaped literal is a section or version reference.

    `§9.10`, `### 9.10`, `Python 3.10+`, `beancount>=2.0`: the digits are a
    pointer into documentation, not the household's money, and this repository
    is full of them.
    """
    if _REFERENCE_BEFORE.search(line[: match.start()]):
        return True
    return line[match.end(): match.end() + 1] in _REFERENCE_AFTER


def check_content(
    rel: str,
    text: str,
    allow: set[str],
    forbidden_amounts: set[decimal.Decimal] | None = None,
) -> list[Finding]:
    findings: list[Finding] = []
    forbidden_amounts = forbidden_amounts or set()
    markdown = rel.endswith(MARKDOWN_SUFFIXES)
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
        if forbidden_amounts and not (markdown and _HEADING_LINE.match(line)):
            for match in _AMOUNT_LITERAL.finditer(line):
                matched = match.group(1)
                # A debit is stored negative and written positive, so the sign
                # is not part of what makes an amount the amount it is: one
                # allowlist entry covers `12.50`, `-12.50` and `+12.50`.
                if matched in allow or matched.lstrip("+-") in allow:
                    continue
                amount = parse_amount(matched)
                if amount is None or amount not in forbidden_amounts:
                    continue
                if _is_reference(line, match):
                    continue
                # Never `masked(matched)`: half a real balance on a screen is
                # still part of a real balance. Location only.
                findings.append(Finding(rel, lineno, "real-amount", AMOUNT_EXCERPT))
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
    # Computed once, before the file loop: reading the private store is the
    # expensive part of the real-amount rule and its answer is the same for
    # every file. Empty when there is no store, which disables the rule.
    forbidden_amounts = load_forbidden_amounts(root)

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
        amounts = set() if rel.endswith(VENDORED_SUFFIXES) else forbidden_amounts
        findings.extend(check_content(rel, content, allow, amounts))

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
