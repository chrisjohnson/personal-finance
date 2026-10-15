"""`pf` — command line entry point.

    pf bootstrap   create the private data repository and its tree
    pf register    bring a file from inbox/ into raw/ plus the registry
    pf extract     transcribe a registered document into T1
    pf check       run the invariants and report
    pf status      describe what exists and what is missing

Verbs map to tiers deliberately: `register` and `extract` are separate because
the specification separates them (§2, §8), and merging them into one "ingest"
step is exactly the collapse that lets judgment leak into transcription.
"""

from __future__ import annotations

import argparse
import sys

from . import __version__
from .paths import PathError, resolve_roots


def _command_modules():
    """Import the command modules, or explain how to make them importable.

    `bootstrap`, `check`, and `status` all reach for PyYAML, and on a fresh
    clone with no venv that raises ImportError from three layers down and looks
    like a bug in the tooling rather than a missing setup step. Fail with the
    instruction instead.
    """
    try:
        from . import bootstrap, check, ingest
        from . import status as status_module
    except ImportError as exc:
        name = getattr(exc, "name", None) or str(exc)
        raise SystemExit(
            f"pf: cannot start, because `{name}` is not importable.\n"
            "Create the project environment and try again:\n\n"
            "    scripts/setup-env.sh\n\n"
            "(`pf --version` works without it.)"
        ) from exc
    return bootstrap, check, ingest, status_module


def _add_root_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--repo",
        help="repository root (default: found by walking up from this file)",
    )
    parser.add_argument(
        "--data",
        help=f"data root (default: ${'FINANCE_DATA_ROOT'} or <repo>/data)",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pf",
        description="Tooling for the household financial data system.",
        epilog="The specification is DATA_ARCHITECTURE.md at the repository root.",
    )
    parser.add_argument("--version", action="version", version=f"personal_finance {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    boot = sub.add_parser("bootstrap", help="create the private data repository and its tree")
    _add_root_options(boot)
    boot.add_argument("--dry-run", action="store_true", help="report what would be created")
    boot.add_argument(
        "--allow-existing",
        action="store_true",
        help="proceed when data/ already has content (never deletes anything)",
    )
    boot.add_argument("--show-checks", action="store_true", help="print every preflight check")

    reg = sub.add_parser("register", help="bring inbox files into raw/ and the registry")
    _add_root_options(reg)
    reg.add_argument("paths", nargs="*", help="files in inbox/ to register")
    reg.add_argument("--dry-run", action="store_true")

    ext = sub.add_parser("extract", help="transcribe registered documents into T1")
    _add_root_options(ext)
    ext.add_argument("doc_ids", nargs="*", help="document identifiers to extract")
    ext.add_argument("--all", action="store_true", help="every registered document")

    chk = sub.add_parser("check", help="run the invariants")
    _add_root_options(chk)
    chk.add_argument("--preflight", action="store_true", help="repository boundary checks")
    chk.add_argument("--config", action="store_true", help="configuration parses and is complete")
    chk.add_argument("--schemas", action="store_true", help="validate data files against schemas/")
    chk.add_argument("--ledger", action="store_true", help="regenerate and bean-check the ledger")
    chk.add_argument("--leak", action="store_true", help="scan tracked files for personal data")
    chk.add_argument("--staged", action="store_true", help="with --leak: scan staged content")
    chk.add_argument("--no-regenerate", action="store_true", help="with --ledger: do not rewrite")

    stat = sub.add_parser("status", help="describe the data root")
    _add_root_options(stat)
    stat.add_argument("--json", action="store_true", help="machine-readable output")

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    bootstrap, check, ingest, status_module = _command_modules()

    try:
        roots = resolve_roots(getattr(args, "repo", None), getattr(args, "data", None))
    except PathError as exc:
        print(f"pf: {exc}", file=sys.stderr)
        return 2

    if args.command == "bootstrap":
        report, checks = bootstrap.run(
            roots,
            dry_run=args.dry_run,
            allow_existing=args.allow_existing,
        )
        if args.show_checks or report.aborted:
            print("preflight:")
            print("\n".join(c.render() for c in checks))
        print(("dry run — " if args.dry_run else "") + "bootstrap:")
        print(report.render())
        return 1 if report.aborted else 0

    if args.command == "register":
        print(ingest.register_unimplemented().render())
        return 66  # EX_65: the operation is defined but unavailable

    if args.command == "extract":
        print(ingest.extract_unimplemented().render())
        return 66

    if args.command == "check":
        flags = {
            "preflight": args.preflight,
            "config": args.config,
            "schemas": args.schemas,
            "ledger": args.ledger,
            "leak": args.leak,
            "staged": args.staged,
            "no_regenerate": args.no_regenerate,
        }
        ok, sections = check.run(roots, flags)
        for section in sections:
            print(section.render())
            print()
        warned = [s for s in sections if s.status]
        if not ok:
            print("check: FAILURES ABOVE")
        elif warned:
            print(f"check: passed, with warnings in {len(warned)} section(s)")
        else:
            print("check: all checks passed")
        return 0 if ok else 1

    if args.command == "status":
        report = status_module.collect(roots)
        if args.json:
            import dataclasses
            import json

            print(json.dumps(dataclasses.asdict(report), indent=2, default=str))
        else:
            print(report.render())
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
