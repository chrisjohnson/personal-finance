#!/usr/bin/env python3
"""Show statement extraction working on real documents.

A diagnostic, not an ingestion path: it reads a directory of statement PDFs, runs
the same parsers the pipeline uses, and prints what each document yielded and
whether it verified itself. Nothing is written anywhere.

Amounts are withheld by default. Not because they are secret from you, but because
the natural next step after running this is pasting the output somewhere — into a
chat, an issue, a screenshot — and Rule 1 says amounts never leave the private
repository. Pass --amounts when you want to see them.

    scripts/demo-statements.py ~/finance/downloads/vanguard/statements
    scripts/demo-statements.py ~/finance/downloads/fidelity/hub_statements --amounts
"""

from __future__ import annotations

import argparse
import collections
import os
import pathlib
import sys

# Resolve the repository from this script's own location, not the working
# directory (Rule 6). Then make sure we are running under the project
# virtualenv: a `#!/usr/bin/env python3` shebang picks up whatever python3 is
# first on PATH, which is not the interpreter that has the dependencies
# installed.
#
# The check is "can I import what I need", not "is sys.executable the venv
# binary". On this machine /run/current-system/sw/bin/python3 is a symlink to the
# same store path as .venv/bin/python, so comparing resolved paths says they are
# the same interpreter — while sys.prefix, and therefore site-packages, differs
# completely. A resolved-path comparison looked correct, passed, and did nothing.
REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
VENV_PYTHON = REPO_ROOT / ".venv" / "bin" / "python"


def _deps_present() -> bool:
    try:
        import importlib.util

        return importlib.util.find_spec("pdfplumber") is not None
    except Exception:  # noqa: BLE001 - any import failure means "not usable here"
        return False


if not _deps_present() and VENV_PYTHON.exists() and sys.executable != str(VENV_PYTHON):
    os.execv(
        str(VENV_PYTHON),
        [str(VENV_PYTHON), str(pathlib.Path(__file__).resolve()), *sys.argv[1:]],
    )

sys.path.insert(0, str(REPO_ROOT / "src"))

try:
    from personal_finance import pdfstat  # noqa: E402
except ModuleNotFoundError as exc:  # a missing dependency is not a stack trace
    if exc.name and exc.name.split(".")[0] in {"pdfplumber", "personal_finance"}:
        print(
            f"missing dependency: {exc.name}\n"
            "  This script needs the project virtualenv, which has it installed.\n"
            f"  Run:  {REPO_ROOT / '.venv' / 'bin' / 'python'} "
            "scripts/demo-statements.py <path>\n"
            "  Or create it with scripts/setup-env.sh if .venv does not exist yet.",
            file=sys.stderr,
        )
        raise SystemExit(2) from exc
    raise


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("path", type=pathlib.Path, help="directory of statement PDFs")
    ap.add_argument("--amounts", action="store_true",
                    help="print the extracted balances (they stay in your terminal)")
    ap.add_argument("--show", type=int, default=12, metavar="N",
                    help="how many documents to list (default 12; 0 for none)")
    ap.add_argument("--all", action="store_true", help="list every document")
    args = ap.parse_args()

    root = args.path.expanduser().resolve()
    if not root.is_dir():
        print(f"not a directory: {root}", file=sys.stderr)
        return 2
    files = sorted(root.rglob("*.pdf"))
    if not files:
        print(f"no PDFs under {root}", file=sys.stderr)
        return 2

    print(f"{len(files)} PDFs under {root}\n")

    parsed = refused = 0
    balances = 0
    arithmetic: collections.Counter = collections.Counter()
    formats: collections.Counter = collections.Counter()
    rows: list[tuple[str, str, str, str, str]] = []

    for path in files:
        try:
            summaries = pdfstat.extract_summaries(path)
        except pdfstat.StatementFormatUnknown as exc:
            refused += 1
            rows.append((path.name[:46], "-", "-", "REFUSED", "no matching format"))
            continue
        except pdfstat.StatementUnparsable as exc:
            refused += 1
            rows.append((path.name[:46], "-", "-", "UNPARSABLE", str(exc)[:44]))
            continue

        parsed += 1
        for s in summaries:
            balances += 1
            arithmetic[s.arithmetic] += 1
            formats[s.format_name] += 1
            value = f"{s.account_total:,.2f}" if args.amounts else "•"
            opening = f"{s.opening_total:,.2f}" if (args.amounts and s.opening_total is not None) else ""
            rows.append((
                path.name[:46], s.as_of, s.account_ref or "-",
                "ok" if s.arithmetic.startswith("verified") else s.arithmetic[:10],
                f"{value}" + (f" <- {opening}" if opening else ""),
            ))

    if args.show or args.all:
        limit = len(rows) if args.all else args.show
        width = max(len(r[0]) for r in rows[:limit]) if rows else 20
        print(f"{'document':{width}}  {'as of':10}  {'acct':6}  {'check':10}  balance")
        print("─" * (width + 40))
        for name, as_of, ref, status, value in rows[:limit]:
            print(f"{name:{width}}  {as_of:10}  {ref:6}  {status:10}  {value}")
        if len(rows) > limit:
            print(f"  … {len(rows) - limit} more (pass --all)")
        print()

    print("corpus")
    print(f"  documents parsed        {parsed}")
    print(f"  documents refused       {refused}")
    print(f"  account balances found  {balances}")
    if formats:
        print("  formats                 " + ", ".join(f"{k}={v}" for k, v in formats.items()))
    if arithmetic:
        print("  self-verification       " + ", ".join(f"{k}={v}" for k, v in sorted(arithmetic.items())))
    print()
    print("  'verified' means the document's own printed opening + activity == its")
    print("  printed closing. 'absent' means its layout carries no activity block,")
    print("  so there was nothing to check — which is recorded, not counted as a pass.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
