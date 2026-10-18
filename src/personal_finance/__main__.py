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
from pathlib import Path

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
        from . import bootstrap, check
        from . import status as status_module
    except ImportError as exc:
        name = getattr(exc, "name", None) or str(exc)
        raise SystemExit(
            f"pf: cannot start, because `{name}` is not importable.\n"
            "Create the project environment and try again:\n\n"
            "    scripts/setup-env.sh\n\n"
            "(`pf --version` works without it.)"
        ) from exc
    return bootstrap, check, status_module


def _add_root_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--repo",
        help="repository root (default: found by walking up from this file)",
    )
    parser.add_argument(
        "--data",
        help=f"data root (default: ${'FINANCE_DATA_ROOT'} or <repo>/data)",
    )


def _cmd_register(args, roots) -> int:
    """`pf register` — plan, execute, finalize, or validate."""
    from . import registry

    if args.validate:
        return _register_validate(roots)

    if args.finalize is not None:
        return _register_finalize(roots, args.finalize, dry_run=args.dry_run)

    if args.paths:
        files = []
        for raw in args.paths:
            path = Path(raw)
            if not path.is_absolute():
                path = roots.inbox / raw
            if not path.exists():
                print(f"register: no such file: {raw}", file=sys.stderr)
                return 2
            files.append(
                registry.InboxFile(
                    path=path,
                    sha256=registry.sha256_of(path),
                    size=path.stat().st_size,
                )
            )
    else:
        files = registry.scan_inbox(roots)

    if not files:
        print("register: nothing in inbox/ to register")
        return 0

    plans = registry.plan_all(roots, files)
    verb = "would register" if args.dry_run else "registering"
    print(f"register: {verb} {len(plans)} file(s)")
    for plan in plans:
        print(plan.render(roots))

    if args.dry_run:
        print("\ndry run: nothing moved, no records written")
        return 0

    done = 0
    for plan in plans:
        try:
            registry.execute(roots, plan)
            done += 1
        except registry.RegistrationError as exc:
            print(f"register: FAILED — {exc}", file=sys.stderr)
            return 1
    print(
        f"\n{done} registered. Records carry <UNKNOWN> judgment fields: fill them, "
        "then run `pf register --finalize`."
    )
    return 0


def _register_validate(roots) -> int:
    from . import registry

    records = list(registry.load_registry(roots).values())
    incomplete = []
    for record in records:
        unfilled = registry.has_markers(record)
        if unfilled:
            incomplete.append((record.get("doc-id", "?"), unfilled))
    raw_problems = registry.verify_raw(roots)

    print(f"register --validate: {len(records)} record(s)")
    for doc_id, fields in incomplete:
        print(f"  incomplete {doc_id}: {', '.join(fields)}")
    for problem in raw_problems:
        print(f"  raw {problem}")
    if not records:
        print("  (nothing registered yet)")
    if incomplete or raw_problems:
        print(
            f"\n{len(incomplete)} awaiting judgment, {len(raw_problems)} raw-file "
            "problem(s). §13 treats both as failures."
        )
        return 1
    print("  all records complete and every raw file present with a matching hash")
    return 0


def _register_finalize(roots, doc_ids: list[str], *, dry_run: bool = False) -> int:
    from . import registry

    records = list(registry.load_registry(roots).values())
    if doc_ids:
        wanted = set(doc_ids)
        records = [r for r in records if r.get("doc-id") in wanted]
        missing = wanted - {r.get("doc-id") for r in records}
        for doc_id in sorted(missing):
            print(f"register --finalize: no record for {doc_id}", file=sys.stderr)
    if not records:
        print("register --finalize: no records to process")
        return 0

    moved = skipped = blocked = 0
    for record in records:
        unfilled = registry.has_markers(record)
        if unfilled:
            print(
                f"  = {record.get('doc-id')}: still needs {', '.join(unfilled)}"
            )
            blocked += 1
            continue
        try:
            target = registry.finalize(roots, record, dry_run=dry_run)
        except registry.RegistrationError as exc:
            print(f"  ! {record.get('doc-id')}: {exc}")
            skipped += 1
            continue
        if target is None:
            print(f"  = {record.get('doc-id')}: already canonical")
            skipped += 1
            continue
        if not dry_run:
            registry.save_record(roots, record)
        print(f"  + {record.get('doc-id')}: -> {record['path']}")
        moved += 1

    verb = "would move" if dry_run else "moved"
    print(f"\n{verb} {moved}, already canonical {skipped}, blocked on judgment {blocked}")
    return 1 if blocked else 0


def _cmd_generate(args, roots) -> int:
    """`pf generate` — rebuild ledger/generated/ from T1 plus configuration."""
    from . import generate
    from .rules import RuleError

    try:
        files, report = generate.generate(roots)
    except RuleError as exc:
        print(f"generate: a rule file is malformed\n  {exc}", file=sys.stderr)
        return 1
    except generate.GenerationError as exc:
        print(f"generate: {exc}", file=sys.stderr)
        return 1

    print("generate:")
    print(report.render())
    for import_id, reason in sorted(report.skipped.items())[:20]:
        print(f"  skipped {import_id}: {reason}")
    if len(report.skipped) > 20:
        print(f"  ... and {len(report.skipped) - 20} more")

    if args.dry_run:
        print(f"\ngenerate: --dry-run, {len(files)} file(s) would be written")
        for name in sorted(files):
            print(f"  ~ {name}")
        return 0

    changed = generate.write_generated(roots, files)
    print(f"\ngenerate: wrote {len(changed)} file(s)")
    for path in changed:
        print(f"  ~ {path}")

    booked, disagreements = generate.apply_openings(roots)
    if booked:
        print(f"generate: {booked} opening balance(s) derived from the assembled ledger (§9.11)")
    for note in disagreements:
        print(f"  not balanced, reported instead: {note}")

    if args.check:
        from .ledger import bean_check
        passed, output = bean_check(roots)
        print(f"\nbean-check: {'ok' if passed else 'FAILED'}")
        if output:
            print(output)
        return 0 if passed else 1
    return 0


def _cmd_extract(args, roots) -> int:
    """`pf extract` — transcribe registered documents into T1."""
    from . import extraction, registry
    from .plaid import default_extractors

    records = registry.load_registry(roots)
    missing: list[str] = []
    if args.all:
        targets = sorted(records.values(), key=lambda r: r.get("doc-id", ""))
    elif args.doc_ids:
        wanted = set(args.doc_ids)
        targets = [r for r in records.values() if r.get("doc-id") in wanted]
        missing = sorted(wanted - {r.get("doc-id") for r in targets})
        for doc_id in missing:
            print(f"extract: no registry record for {doc_id}", file=sys.stderr)
    else:
        print("extract: name document identifiers, or pass --all", file=sys.stderr)
        return 2
    if not targets:
        # A typo'd identifier is a failure, not "nothing to do": exiting 0 here
        # would let a script believe the named document had been extracted.
        if missing:
            return 1
        print("extract: nothing to do")
        return 0

    extractors = default_extractors(roots)
    written = unchanged = 0
    failures: list[str] = []
    for record in targets:
        doc_id = record.get("doc-id", "?")
        try:
            path = extraction.extract_document(roots, record, extractors, dry_run=args.dry_run)
        except extraction.TotalsFailure as exc:
            failures.append(f"TOTALS  {exc}")
            continue
        except extraction.ExtractionError as exc:
            # A quarantined document is excluded from the ledger deliberately, so
            # its skip is the designed outcome rather than a problem: counting it
            # as a failure keeps every run red over a decision already made.
            if "quarantined" in str(exc):
                print(f"  - {exc}", file=sys.stderr)
                continue
            failures.append(f"SKIP    {exc}")
            continue
        if path is None:
            unchanged += 1
        else:
            written += 1
            print(f"  + {doc_id} -> {roots.relative(path)}")

    verb = "would write" if args.dry_run else "wrote"
    suffix = f", {len(missing)} not found" if missing else ""
    print(f"\nextract: {verb} {written}, unchanged {unchanged}, "
          f"failed {len(failures)}{suffix}")
    for failure in failures:
        print(f"  ! {failure}")
    return 1 if failures else 0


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

    reg = sub.add_parser(
        "register",
        help="bring inbox files into raw/ and the registry (§6.2)",
        description=(
            "Registration is two phases. `pf register` moves each inbox file into "
            "raw/_inbox/ under a content-derived name and writes a record whose "
            "judgment fields are markers. A human or agent fills those in, then "
            "`pf register --finalize` moves the file to its canonical path (§6.5) "
            "and records the move in history. Nothing is ever overwritten or deleted."
        ),
    )
    sec = sub.add_parser(
        "securities",
        help="build the fund-name to ticker directory from the documents",
        description=(
            "Statement PDFs name a position only in words while trades book a ticker, "
            "and a price directive must name the same commodity the trade used. The "
            "bulk holdings exports print both forms together, so this transcribes "
            "those pairings into config/securities.yaml. Nothing is inferred: a name "
            "enters the directory only because a document printed it beside a ticker, "
            "and an unresolved name is reported rather than guessed at."
        ),
    )
    _add_root_options(sec)
    sec.add_argument("--write", action="store_true",
                     help="write config/securities.yaml")
    sec.add_argument("--json", action="store_true", help="machine-readable output")

    rev = sub.add_parser(
        "review",
        help="show what the audit is asking and prepare the answer sheet",
        description=(
            "The review queue is a list of questions, and a question with no way to "
            "answer it is a question that stops being read. `pf review` groups open "
            "findings and says what each one needs. `--template` writes them to "
            "config/review.yaml with the question pre-filled and `reason: "
            "unexplained`; replace that with what actually happened and the finding "
            "stops being re-reported. An entry with no reason is not treated as an "
            "answer, so acknowledging is a real act rather than a way to make "
            "things disappear."
        ),
    )
    _add_root_options(rev)
    rev.add_argument("--template", action="store_true",
                     help="write open findings into config/review.yaml to annotate")
    rev.add_argument("--json", action="store_true", help="machine-readable output")

    sec = sub.add_parser(
        "secrets",
        help="report which secrets the pipeline expects and which are present",
        description=(
            "Secrets live in `data/secrets/env`, mode 0600, never committed. This "
            "reports which variables the configured stages need and whether each "
            "is available — by name and length only, never by value. `check` exits "
            "non-zero when a needed secret is missing, so a cron run cannot silently "
            "skip the tier that depends on it."
        ),
    )
    _add_root_options(sec)
    sec.add_argument("action", choices=["list", "check", "create"], nargs="?",
                     default="list", help="list (default), check, or create a template")

    tri = sub.add_parser(
        "triage",
        help="fill derivable registry fields and finalize what becomes complete",
        description=(
            "The stage that lets registration proceed unattended. For each staged "
            "record it fills what the document or configuration already answers — "
            "type, period end, institution, account via last-four mapping, owner "
            "when the household is unambiguous — and finalizes records that become "
            "complete. Fields that remain genuinely undecided stay marked and are "
            "reported, rather than guessed. With an LLM configured in the private "
            "repository, remaining fields are proposed by the model and accepted "
            "only if they pass the same validation a human answer would."
        ),
    )
    _add_root_options(tri)
    tri.add_argument("--dry-run", action="store_true", help="report without writing")
    tri.add_argument(
        "--claim-derived", action="store_true",
        help="mark the fields triage can produce as re-derivable, so future "
             "derivation fixes reach records already written")
    tri.add_argument("--llm", action="store_true",
                     help="enable the model tier for fields derivation could not settle")
    tri.add_argument("doc_ids", nargs="*", help="specific document identifiers")

    audit_p = sub.add_parser(
        "audit",
        help="review extracted statements and quarantine what cannot be trusted",
        description=(
            "The autonomous review stage. Deterministic checks run on every "
            "document: contradictions between documents about one date, negative "
            "or future-dated balances, missing totals, chain breaks, coverage "
            "holes, implausible moves, and documents that state a figure they "
            "cannot check. Findings that mean a number is certainly wrong "
            "quarantine the document, which removes it from the ledger rather "
            "than publishing it; findings that mean a number is unusual but "
            "plausible are written to the review queue and do not block. Pass "
            "--dry-run to report without changing anything."
        ),
    )
    _add_root_options(audit_p)
    audit_p.add_argument("--dry-run", action="store_true",
                         help="report findings without quarantining")
    audit_p.add_argument("--json", action="store_true", help="machine-readable output")
    audit_p.add_argument(
        "--record-gaps", action="store_true",
        help="write detected coverage gaps to config/gaps.yaml with "
             "reason: unexplained, so they become a list to annotate instead of "
             "a finding to re-read every run")
    audit_p.add_argument(
        "--llm", dest="llm", action="store_true", default=None,
        help="force the sampled semantic tier on (it runs by default whenever "
             "config/audit.yaml configures a model)")
    audit_p.add_argument(
        "--no-llm", dest="llm", action="store_false",
        help="skip the semantic tier even when it is configured")

    survey = sub.add_parser(
        "survey",
        help="report what a directory of documents would need before registration",
        description=(
            "Read-only planning for a bulk import (§6.2). For each document, report "
            "what the file itself states — its type, its period end, its content hash — "
            "and what only a human can decide: owner, account attribution, description, "
            "retrieval. Nothing is written and nothing is registered. Use this before "
            "migrating a large corpus so the judgment work is visible up front rather "
            "than discovered one rejected record at a time."
        ),
    )
    survey.add_argument("path", help="directory of documents to plan against")
    survey.add_argument(
        "--details", action="store_true",
        help="list each document's outstanding fields and notes, not just totals",
    )
    survey.add_argument(
        "--refusals", action="store_true",
        help="list every document that no registered format matched",
    )
    _add_root_options(reg)
    reg.add_argument("paths", nargs="*", help="specific files in inbox/ (default: all)")
    reg.add_argument("--dry-run", action="store_true", help="show the plan, change nothing")
    reg.add_argument(
        "--finalize",
        nargs="*",
        metavar="DOC_ID",
        default=None,
        help="move records to their canonical paths; no arguments means every "
        "record whose judgment fields are complete",
    )
    reg.add_argument(
        "--validate",
        action="store_true",
        help="report records with unfilled judgment fields and raw files that "
        "are missing or do not match their hash",
    )

    gen = sub.add_parser(
        "generate",
        help="regenerate the ledger from T1 and configuration (§9)",
        description=(
            "Every file under ledger/generated/ is derived output: regenerated, "
            "never hand-edited. A correction belongs in config/rules/ or "
            "config/overrides/ so regeneration reproduces it. Generation is "
            "byte-deterministic, so an unchanged input produces no diff."
        ),
    )
    _add_root_options(gen)
    gen.add_argument("--dry-run", action="store_true", help="report what would change")
    gen.add_argument("--check", action="store_true", help="also run bean-check on the result")

    ext = sub.add_parser(
        "extract",
        help="transcribe registered documents into T1 (§8)",
        description=(
            "Extraction is faithful transcription with no accounting judgment. Each "
            "document is checked against its own internal totals; one that fails is "
            "not ingested further. Re-extracting unchanged input produces a "
            "byte-identical file."
        ),
    )
    _add_root_options(ext)
    ext.add_argument("doc_ids", nargs="*", help="document identifiers to extract")
    ext.add_argument("--all", action="store_true", help="every registered document")
    ext.add_argument("--dry-run", action="store_true", help="extract and verify, write nothing")

    chk = sub.add_parser("check", help="run the invariants")
    _add_root_options(chk)
    chk.add_argument("--preflight", action="store_true", help="repository boundary checks")
    chk.add_argument("--config", action="store_true", help="configuration parses and is complete")
    chk.add_argument("--schemas", action="store_true", help="validate data files against schemas/")
    chk.add_argument("--ledger", action="store_true", help="regenerate and bean-check the ledger")
    chk.add_argument("--leak", action="store_true", help="scan tracked files for personal data")
    chk.add_argument("--invariants", action="store_true",
                     help="check the §13 invariants over the tiers that exist")
    chk.add_argument("--staged", action="store_true", help="with --leak: scan staged content")
    chk.add_argument("--no-regenerate", action="store_true", help="with --ledger: do not rewrite")

    stat = sub.add_parser("status", help="describe the data root")
    _add_root_options(stat)
    stat.add_argument("--json", action="store_true", help="machine-readable output")
    stat.add_argument(
        "--verbose", action="store_true",
        help="name the accounts and employers, not just how many. Off by default: "
             "this output lands in agent context, and a slug is a disclosure (Rule 1).",
    )

    return parser








def _cmd_securities(args, roots) -> int:
    """`pf securities` — transcribe ticker/name pairings the documents state."""
    from . import securities as securities_module

    directory = securities_module.build(roots)
    if args.json:
        import json as _json
        print(_json.dumps({
            "count": len(directory),
            "conflicts": directory.conflicts,
            "entries": [{"name": k, "ticker": v, "source": directory.provenance[k]}
                        for k, v in sorted(directory.by_name.items())]}, indent=2))
        return 0
    print(f"securities: {len(directory)} name/ticker pairings transcribed "
          f"from the extracted documents")
    if directory.conflicts:
        print(f"  {len(directory.conflicts)} CONFLICT(S) — a name appeared with two "
              "tickers; neither was applied:")
        for c in directory.conflicts[:10]:
            print(f"    {c}")
    if args.write:
        from .atomicio import atomic_write_text
        path = roots.config / "securities.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        # Manual entries are read back from the file being overwritten, so a human
        # correction survives every regeneration (§11).
        atomic_write_text(path, securities_module.render(
            directory, securities_module.read_manual(path)))
        print(f"  wrote {roots.relative(path)}")
    else:
        print("  add --write to save it to config/securities.yaml")
    return 0


def _cmd_review(args, roots) -> int:
    """`pf review` — the human side of the audit."""
    import collections as _c

    from . import audit as audit_module

    report = audit_module.audit(roots, None)
    findings = report.findings
    if args.template:
        path = audit_module.write_review_template(roots, findings)
        if path is None:
            print("review: nothing new to add to config/review.yaml "
                  "(every open finding is already listed, or there are none)")
        else:
            print(f"review: wrote {roots.relative(path)} with {len(findings)} "
                  "question(s), each `reason: unexplained`")
            print("  edit the reasons, then re-run `pf review` — answered items "
                  "stop being reported")
        return 0

    if args.json:
        import json as _json
        print(_json.dumps({"summary": report.summary(),
                           "acknowledged": report.acknowledged_count,
                           "findings": [f.as_dict() for f in findings]}, indent=2))
        return 0

    print(f"review: {report.summary()}")
    if report.acknowledged_count:
        print(f"  ({report.acknowledged_count} finding(s) already answered in "
              "config/review.yaml and not shown)")
    if not findings:
        print("  nothing outstanding")
        return 0
    groups = _c.Counter(f.check for f in findings)
    remedies = {
        "coverage-hole": "fetch the missing statement, or record why it does not exist",
        "implausible-jump": "confirm the event (rollover, transfer, large withdrawal)",
        "zero-balance": "confirm the account really was empty or closed",
        "unverifiable": "nothing to do — the document cannot check itself",
        "cross-check-inconclusive": "compare the holdings table against the printed total",
        "semantic-mismatch": "check which printed label is the account's own value",
        "semantic-audit-unavailable": "fix the LLM configuration; this is not a data problem",
        "trade-arithmetic": "the row's amount does not follow from quantity x price",
        "contradiction": "two documents disagree about one date; one must be wrong",
        "stale-source": "the feed stopped delivering; check the source still works",
    }
    print()
    for check, count in groups.most_common():
        items = [f for f in findings if f.check == check]
        print(f"{check}  ({count})  — {remedies.get(check, 'review against the document')}")
        for f in items[:3]:
            who = f.doc_id or f.key
            print(f"    {f.account}  {who}")
            print(f"      {f.detail[:130]}")
        if count > 3:
            print(f"    ... {count - 3} more")
        print()
    print("to answer these:  scripts/pf review --template   then edit "
          "config/review.yaml")
    return 0


def _cmd_secrets(args, roots) -> int:
    """`pf secrets` — names and presence, never values."""
    from . import secrets as secrets_module

    if args.action == "create":
        path, written = secrets_module.create_file(roots)
        print(f"secrets: {'created' if written else 'already exists'} {roots.relative(path)}")
        if not written:
            print("  (not overwritten; edit it directly, or pass nothing else)")
        print("  set mode 0600 is enforced at creation; fill in the values, then "
              "run `pf secrets check`")
        return 0

    statuses = secrets_module.survey(roots)
    problems = []
    bad_mode = secrets_module.permissions_problem(roots)
    if bad_mode:
        problems.append(bad_mode)
    tracked = secrets_module.tracked_anyway(roots)
    if tracked:
        problems.append(
            f"git is TRACKING files under secrets/: {', '.join(tracked)} — "
            "they are in the private repository's history; remove them with "
            "`git rm --cached` and rotate the values")

    if args.action == "check":
        missing = [s for s in statuses if not s.present]
        for problem in problems:
            print(f"secrets: {problem}", file=sys.stderr)
        if missing:
            for status in missing:
                print(f"secrets: MISSING {status.name} — needed by {status.used_by}",
                      file=sys.stderr)
            return 1
        if problems:
            return 1
        print(f"secrets: all {len(statuses)} expected variable(s) available")
        return 0

    path = secrets_module.secrets_path(roots)
    print(f"secrets: {path}{' (exists)' if path.exists() else ' (not created)'}")
    if not statuses:
        print("  nothing configured needs a secret")
    for status in statuses:
        print(f"  {status.display}")
    for problem in problems:
        print(f"  PROBLEM: {problem}")
    return 1 if problems else 0


def _cmd_triage(args, roots) -> int:
    """`pf triage` — derive what can be derived, report the rest."""
    from . import triage as triage_module

    client = None
    client = None
    if args.llm:
        client = _audit_llm_client(roots)
        if client is None:
            print("triage: --llm requested but no LLM is configured in "
                  "config/audit.yaml; running derivation only", file=sys.stderr)

    results = triage_module.triage(roots, apply=not args.dry_run,
                                   claim=getattr(args, "claim_derived", False),
                                    llm_client=client, doc_ids=args.doc_ids or None)
    if not results:
        print("triage: nothing staged")
        return 0
    changed = [r for r in results if r.changed]
    finalized = [r for r in results if r.finalized]
    stuck = [r for r in results if r.still_marked]
    print(f"triage: {len(results)} record(s), {len(changed)} filled fields, "
          f"{len(finalized)} finalized, {len(stuck)} still needing a human")
    for r in results:
        if r.filled:
            print(f"  {r.doc_id}: +{', '.join(r.filled)}")
        for note in r.notes:
            print(f"    · {note}")
        if r.llm_proposals:
            print(f"    llm proposed: {r.llm_proposals}")
        if r.llm_rejected:
            print(f"    llm rejected (failed validation): {', '.join(r.llm_rejected)}")
        if r.still_marked:
            print(f"    STILL NEEDS HUMAN: {', '.join(r.still_marked)}")
    if args.dry_run:
        print("  (dry run: nothing written)")
    return 1 if stuck else 0


def _audit_llm_client(roots):
    """Build the audit/triage LLM client from private configuration, or None."""
    from . import audit as audit_module
    from .llmclient import LLMClient

    try:
        config = audit_module.load_llm_config(roots)
    except RuntimeError as exc:
        print(f"audit: {exc}", file=sys.stderr)
        return None
    if config is None:
        return None
    from . import secrets as secrets_module

    config["api_key"] = secrets_module.resolve(roots, config["api_key_env"])
    return LLMClient(config)


def _cmd_audit(args, roots) -> int:
    """`pf audit` — the stage that decides what the ledger may contain."""
    import json as _json

    from . import audit as audit_module
    from . import registry

    report = audit_module.audit(roots, None)

    # The tier runs whenever it is configured. A cron entrypoint that had to pass
    # a flag to enable it would silently skip the semantic checks on any machine
    # where the flag was forgotten, and an audit that quietly does less than it
    # appears to is worse than one that fails.
    if args.llm is not False:
        client = _audit_llm_client(roots)
        if client is None:
            if args.llm is True:
                print("audit: no LLM is configured in config/audit.yaml; the "
                      "semantic tier did not run", file=sys.stderr)
            # Do not overwrite a BROKEN status: the config was unreadable, which is
            # a different and more urgent fact than "nobody configured this".
            if not report.llm_tier.startswith("BROKEN"):
                report.llm_tier = (
                    "requested but not configured — semantic checks did not run"
                    if args.llm is True
                    else "not configured — semantic checks did not run")
        else:
            config = audit_module.load_llm_config(roots) or {}
            extra = audit_module.sampled_verification(
                roots, client,
                sample_fraction=config.get("sample_fraction", 0.05),
                min_per_layout=config.get("min_samples_per_layout", 2),
                max_samples=config.get("max_samples", 12))
            report.findings.extend(extra)
            report.quarantine = sorted(set(report.quarantine) | {
                f.doc_id for f in extra
                if f.severity == audit_module.QUARANTINE and f.doc_id})
            report.llm_tier = f"ran ({config.get('model', 'configured model')})"

    applied: list[str] = []

    if not args.dry_run and report.quarantine:
        records = registry.load_registry(roots)
        by_doc = {r.get("doc-id"): r for r in records.values()}
        reasons = {}
        for finding in report.blocking:
            reasons.setdefault(finding.doc_id, []).append(f"{finding.check}: {finding.detail}")
        for doc_id in report.quarantine:
            record = by_doc.get(doc_id)
            if record is None or record.get("status") == "quarantined":
                continue
            registry.set_status(
                roots, record, "quarantined",
                "pf audit — " + "; ".join(reasons.get(doc_id, ["unspecified finding"])[:2]),
            )
            applied.append(doc_id)

    queue_path = audit_module.write_review_queue(roots, report)
    gaps_path = None
    if args.record_gaps:
        gaps_path = audit_module.write_gap_record(roots, report.findings)

    if args.json:
        print(_json.dumps({
            "summary": report.summary(),
            "documents_reviewed": report.documents_reviewed,
            "quarantined_now": applied,
            "already_quarantined": sorted(set(report.quarantine) - set(applied)),
            "review_queue": str(queue_path) if queue_path else None,
            "gaps_recorded": str(gaps_path) if gaps_path else None,
            "findings": [f.as_dict() for f in report.findings],
        }, indent=2))
    else:
        print(f"audit: {report.summary()}")
        if report.blocking:
            print(f"\n  blocking ({len(report.blocking)}):")
            for f in report.blocking[:20]:
                print(f"    [{f.check}] {f.account}: {f.detail}")
        if report.review:
            print(f"\n  for review ({len(report.review)}):")
            for f in report.review[:20]:
                print(f"    [{f.check}] {f.account}: {f.detail}")
            if len(report.review) > 20:
                print(f"    ... {len(report.review) - 20} more in the review queue")
        if applied:
            print(f"\n  quarantined {len(applied)} document(s); regenerate to drop their "
                  "postings from the ledger")
        elif report.quarantine:
            print("\n  quarantine findings already recorded (nothing changed)")
        if not report.findings:
            print("  nothing flagged")
        if gaps_path:
            print(f"\n  wrote detected gaps to {roots.relative(gaps_path)} "
                  "with reason: unexplained — annotate them and they stop "
                  "being re-reported")
        if "not configured" in report.llm_tier:
            print("\n  NOTE: the semantic (LLM) tier did not run. A figure that is "
                  "well-formed, chains correctly, and means something else would "
                  "not be caught by this run.")
    return 1 if report.blocking else 0


def _cmd_survey(args) -> int:
    """`pf survey` — plan a bulk import without touching anything."""
    from pathlib import Path

    from . import migration

    root = Path(args.path).expanduser().resolve()
    if not root.is_dir():
        print(f"survey: {root} is not a directory", file=sys.stderr)
        return 2

    plans = migration.plan_directory(root)
    if not plans:
        print(f"survey: no documents found under {root}")
        return 0

    summary = migration.summarize(plans)
    print(f"survey of {root}")
    for key in ("documents", "planned", "refused", "consolidated", "zero_balance"):
        print(f"  {key:14s} {summary[key]}")
    if summary["date_range"]:
        print(f"  {'coverage':14s} {summary['date_range'][0]} .. {summary['date_range'][1]}")
    for inst, count in sorted(summary["by_institution"].items()):
        print(f"  {'by ' + inst:14s} {count}")

    ready = [pl for pl in plans if pl.ready]
    if ready:
        print("\n  every planned document still needs a human to decide:")
        for field in ready[0].outstanding:
            print(f"    - {field}")
        print("  (these are judgment fields, not gaps in the parser — §6.2)")

    if args.refusals:
        refused = [pl for pl in plans if not pl.ready]
        if refused:
            print(f"\n  refused ({len(refused)}):")
            for pl in refused:
                print(f"    {pl.source.name[:60]:62s} {pl.error}")

    if args.details:
        print("\n  per document:")
        for pl in plans:
            if not pl.ready:
                continue
            note = f"  [{'; '.join(pl.notes)}]" if pl.notes else ""
            print(f"    {pl.source.name[:52]:54s} {pl.period_end} {pl.institution_hint or '-'}{note}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    bootstrap, check, status_module = _command_modules()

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

    if args.command == "securities":
        return _cmd_securities(args, roots)

    if args.command == "review":
        return _cmd_review(args, roots)

    if args.command == "secrets":
        return _cmd_secrets(args, roots)

    if args.command == "triage":
        return _cmd_triage(args, roots)

    if args.command == "audit":
        return _cmd_audit(args, roots)

    if args.command == "survey":
        return _cmd_survey(args)

    if args.command == "register":
        return _cmd_register(args, roots)

    if args.command == "generate":
        return _cmd_generate(args, roots)

    if args.command == "extract":
        return _cmd_extract(args, roots)

    if args.command == "check":
        flags = {
            "preflight": args.preflight,
            "config": args.config,
            "schemas": args.schemas,
            "ledger": args.ledger,
            "leak": args.leak,
            "invariants": args.invariants,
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
        report.verbose = args.verbose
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
