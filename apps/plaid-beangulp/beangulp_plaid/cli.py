"""Command line entry point:  python3 -m beangulp_plaid …

Commands:
    sandbox-item   (sandbox) create a test item and save its token
    link           (production, or sandbox) attach an account via Plaid Link
    accounts       list the item's accounts
    map            set the beancount path for a plaid account id
    transactions   fetch a date range and render a .bean file
    fetch          cron-friendly cursor sync; writes out/sync-<env>-<stamp>.bean
    status         show stored state for an environment
    csv-import     import an institution CSV export (synthetic item, row-hash ids)
    serve          run the web app (login flow, accounts, sync, ledger)
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta
from pathlib import Path

from . import config, engine, lock, plaid, state
from .plaid import PlaidError


def cmd_sandbox_item(args) -> None:
    if args.env != "sandbox":
        raise SystemExit("`sandbox-item` is a sandbox-only command (use `link` elsewhere).")
    print(f"creating sandbox item at {args.institution} …")
    payload = plaid.create_sandbox_item(
        args.env, args.institution,
        username=args.username, password=args.password,
        products=["transactions"],
    )
    st = state.load_state(args.env)
    if state.items(st) and not args.reset:
        print(f"note: adding to {len(state.items(st))} existing item(s) "
              f"(use `--reset` after disconnecting to replace)")
    item_id = engine.connect(args.env, payload)
    print(f"connected. item_id={item_id} "
          f"(token saved to {state.state_path(args.env)}, 0600)")
    _show_accounts(args.env)
    print("\nnext:  python3 -m beangulp_plaid accounts")
    print("       python3 -m beangulp_plaid transactions")


def _show_accounts(env: str) -> None:
    engine.refresh_accounts(env)
    st = state.load_state(env)
    mappings = config.load_account_map()
    for item_id, item in sorted(state.items(st).items()):
        briefs = item.get("accounts") or {}
        inst = item.get("institution") or "?"
        print(f"{env} item {item_id} — {inst} — {len(briefs)} account(s):")
        for acct_id, brief in sorted(briefs.items()):
            path = mappings.get(acct_id)
            mapping = path or f"(unmapped → {brief.get('type')}-{brief.get('mask')})"
            bal = brief.get("balance")
            print(f"  {acct_id}")
            print(f"    {brief.get('name')}  **{brief.get('mask')}  "
                  f"{brief.get('type')}/{brief.get('subtype')}  {bal} {brief.get('currency') or ''}".rstrip())
            print(f"    beancount: {mapping}")


def cmd_accounts(args) -> None:
    briefs, _info = engine.refresh_accounts(args.env)
    if args.init_map:
        mappings = config.load_account_map()
        for acct_id, brief in briefs.items():
            stale = str(mappings.get(acct_id) or "").startswith("Assets:TODO:")
            if acct_id not in mappings or stale:
                mappings[acct_id] = config.draft_account_path(
                    brief.get("name"), brief.get("institution"))
        config.save_account_map(mappings)
        print(f"\nwrote draft {config.ACCOUNTS_MAP_FILE} (gitignored) — edit the paths to taste.")
    _show_accounts(args.env)


def cmd_map(args) -> None:
    if not config.valid_account_path(args.path):
        raise SystemExit(f"not a valid beancount path: {args.path!r} "
                         "(colon-separated segments, no spaces)")
    mappings = config.load_account_map()
    mappings[args.account_id] = args.path
    config.save_account_map(mappings)
    print(f"{args.account_id} -> {args.path}  (saved to {config.ACCOUNTS_MAP_FILE})")


def cmd_transactions(args) -> None:
    end = args.end or date.today().isoformat()
    start = args.start or (date.today() - timedelta(days=args.days)).isoformat()
    if start > end:
        raise SystemExit(f"start {start} is after end {end}")
    r = engine.history(args.env, start, end, account=args.account)
    if r["file"]:
        print(f"range fetch({args.env}): {r['count']} rows into the raw log; "
              f"recomputed ledger {r['file']}  ({r['report']})")
    else:
        print(f"range fetch({args.env}): {r['count']} rows; nothing changed "
              f"({r['report']})")


def cmd_fetch(args) -> None:
    r = engine.fetch(args.env)
    if r["file"]:
        print(f"fetch({args.env}): +{r['new']} new row(s); "
              f"recomputed ledger {r['file']}  ({r['report']})")
    else:
        print(f"fetch({args.env}): +{r['new']} new row(s); nothing changed "
              f"({r['report']})")


def cmd_recompute(args) -> None:
    from . import pipeline
    r = pipeline.recompute(args.env)
    print(f"recompute({args.env}): {r['rows']} rows, "
          f"{r['posted']} posted, {r['pending']} pending, "
          f"{r['review']} to review, "
          f"{r['transfers_paired']} paired transfers, "
          f"{r['transfers_unpaired']} unpaired legs; "
          f"{'changed' if r['changed'] else 'no change'} "
          f"(hash {r['hash']})")
    print(f"  ledger: {r['ledger']}")


def cmd_backfill(args) -> None:
    r = engine.backfill(args.env)
    print(f"backfill({args.env}): {r['fetched']} rows fetched; "
          f"{r['rows']} total, {r['posted']} posted, {r['review']} to review; "
          f"{'changed' if r['changed'] else 'no change'}")
    print(f"  ledger: {r['ledger']}")


def cmd_status(args) -> None:
    st = engine.status(args.env)
    print(f"{args.env}: {len(st['items'])} item(s), "
          f"token={'yes' if st['has_token'] else 'no'}")
    for it in st["items"]:
        print(f"  item {it['item_id']}  {it['institution'] or '?'}  "
              f"linked {it['linked']}  {it['accounts']} account(s)  "
              f"cursor={'set' if it['has_cursor'] else '—'}")
    for a in st["accounts"]:
        print(f"  {a['id']}  {a.get('name')}  **{a.get('mask')}  "
              f"{'mapped: ' + a['path'] if a['mapped'] else 'UNMAPPED'}")


def cmd_link(args) -> None:
    import time

    products = [p.strip() for p in args.products.split(",") if p.strip()]
    if args.public_token:
        payload = plaid.exchange_public_token(args.env, args.public_token)
        item_id = engine.connect(args.env, payload)
        print(f"connected. item_id={item_id}")
        return

    info = plaid.create_link_token(args.env, products,
                                   client_name=args.client_name)
    print("\nOpen this URL in a browser and log in (valid ~30 minutes).\n"
          "You can add several institutions in one session — each becomes "
          "its own connection.\n")
    print(f"  {info['link_url']}\n")
    if info.get("expiration"):
        print(f"token expires: {info['expiration']}")
    print("Waiting for the login to complete (polling)…")

    deadline = time.time() + 1800  # 30 minutes, matching the token lifetime
    while time.time() < deadline:
        time.sleep(3)
        status, tokens, err = plaid.poll_link_token(args.env, info["link_token"])
        if status == "ready" and tokens:
            item_ids = []
            for pt in tokens:
                payload = plaid.exchange_public_token(args.env, pt)
                item_ids.append(engine.connect(args.env, payload))
            print(f"connected. item(s)={item_ids}")
            return
        if status == "expired":
            raise SystemExit("link session expired — run `link` again.")
        if status == "error":
            raise SystemExit(f"link session error: {err}")
    raise SystemExit("timed out waiting for the link session.")


def cmd_truthifi_login(args) -> None:
    """Developer fallback for the web flow (the UI button is the user's
    path; this is for headless machines)."""
    from . import truthifi_mcp as tf
    try:
        if args.finish:
            cred = tf.login_finish(args.finish)
            print(f"logged in: tokens stored ({cred.get('client_id')})")
        else:
            url = tf.begin()
            print("Open this URL in a browser, authorize, then paste the")
            print("full callback URL back as: truthifi-login --finish '<url>'")
            print()
            print(url)
    except tf.TruthifiError as e:
        raise SystemExit(f"truthifi login failed: {e}")


def cmd_truthifi_sync(args) -> None:
    from . import truthifi_source
    try:
        r = truthifi_source.sync(args.env,
                                 with_balances=args.with_balances)
    except Exception as e:  # surfaced verbatim, including quota stops
        raise SystemExit(f"truthifi sync failed: {e}")
    if r.get("quota_exhausted"):
        print(f"truthifi-sync({args.env}): credit quota exhausted — "
              f"nothing fetched, state unchanged; the next run "
              f"continues automatically once credits reset")
        return
    print(f"truthifi-sync({args.env}): {r['accounts']} account(s), "
          f"{r['rows_fetched']} row(s) fetched "
          f"({r['depository']} depository, {r['investment']} investment)")
    if r["stopped_early"]:
        print("  credit allowance reached — re-run later; the sync "
              "continues from its floor (no re-reading loaded pages)")
    if r.get("floor"):
        state = "complete" if r["history_complete"] \
            else f"loading (floor {r['floor']})"
        print(f"  history: {state}")
    print(f"recompute({args.env}): {r['rows']} rows, {r['posted']} posted, "
          f"{r['review']} to review; "
          f"{'changed' if r['changed'] else 'no change'} (hash {r['hash']})")


def cmd_truthifi_tools(args) -> None:
    from . import truthifi_mcp as tf
    try:
        session = tf.open_session()
        for t in session.tools_list():
            print(f"{t['name']}: {t.get('description', '')[:100]}")
            if args.schema:
                print(f"  schema: {json.dumps(t.get('inputSchema') or {})}")
    except tf.TruthifiError as e:
        raise SystemExit(f"truthifi tools failed: {e}")


def cmd_csv_import(args) -> None:
    from decimal import Decimal
    from . import csvimport, pipeline
    try:
        mapping = csvimport.load_mapping(args.mapping)
        n = csvimport.import_csv(
            args.env, args.file, args.item, args.account, args.name,
            args.account_type, mapping,
            opening_balance=(Decimal(args.opening_balance)
                             if args.opening_balance else None))
    except csvimport.CsvImportError as e:
        raise SystemExit(f"csv import failed: {e}")
    print(f"csv-import({args.env}): {n} row(s) into {args.item}/{args.account}")
    r = pipeline.recompute(args.env)
    print(f"recompute({args.env}): {r['rows']} rows, {r['posted']} posted, "
          f"{r['review']} to review; "
          f"{'changed' if r['changed'] else 'no change'} (hash {r['hash']})")
    print("next: map the account, e.g.  "
          f"python3 -m beangulp_plaid --env {args.env} map {args.account} \"Assets:…\"")


def cmd_sources_check(args) -> None:
    """Read-only Plaid coverage check for the registry's sources.

    The proof-of-concept for 'can this source sync automatically': a
    /institutions/search per source name (no institution credentials
    involved). Run it after editing config/sources.json."""
    from . import sources as src
    try:
        srcs = src.load_sources()
    except src.SourceError as e:
        raise SystemExit(str(e))
    if not srcs:
        raise SystemExit(f"no sources configured ({src.sources_file()})")
    for s in srcs:
        if s["access"] != "plaid" and not args.all:
            continue
        try:
            hits = plaid.search_institutions(args.env, s["name"])
        except PlaidError as e:
            print(f"  {s['id']}: search failed: {e}")
            continue
        if not hits:
            print(f"  {s['id']} ({s['name']}): NOT FOUND on Plaid")
        for h in hits[:3]:
            prods = ",".join(h.get("products") or [])
            print(f"  {s['id']} ({s['name']}): {h.get('institution_id')} — "
                  f"{h.get('name')} [{prods}]")


def cmd_fetch_artifact(args) -> None:
    """The fetch-only contract, CLI side: raw artifact files in, standard
    code does the rest (store verbatim + provenance, extract, recompute).
    The agent's whole job is to produce the files and run this."""
    from . import fetchers, pipeline, sources as src
    try:
        s = src.get_source(args.source)
        files = [(Path(p).name, Path(p).read_bytes()) for p in args.files]
        r = fetchers.ingest(args.env, s, args.kind, files)
    except (src.SourceError, fetchers.FetchError) as e:
        raise SystemExit(f"fetch-artifact failed: {e}")
    print(f"fetch-artifact({args.env}): {r['artifacts']} artifact(s) "
          f"({r['kind']}) -> {r['orders']} order(s), {r['receipts']} receipt(s)")
    for note in r["skipped"]:
        print(f"  skipped: {note}")
    rr = pipeline.recompute(args.env)
    print(f"recompute({args.env}): {rr['rows']} rows, {rr['posted']} posted, "
          f"{rr['review']} to review; "
          f"{'changed' if rr['changed'] else 'no change'} (hash {rr['hash']})")


def cmd_statement_import(args) -> None:
    """The deep-history path, CLI side: the institution's own statement
    PDF in, standard code does the rest (store verbatim + provenance,
    parse with the source's layout, append to the raw log, recompute).
    Re-importing the same file is a no-op (stable row ids, stable
    (account, as_of) balance keys)."""
    from . import pipeline, sources as src, statements
    try:
        s = src.get_source(args.source)
        data = Path(args.file).read_bytes()
        r = statements.import_statement(args.env, s, args.account,
                                        Path(args.file).name, data)
    except (src.SourceError, statements.StatementError) as e:
        raise SystemExit(f"statement-import failed: {e}")
    print(f"statement-import({args.env}): {r['format']} — {r['transactions']} "
          f"transaction(s), {r['balances']} balance(s), period end "
          f"{r['period_end']} -> {r['item']}/{r['account']}")
    for note in r["notes"]:
        print(f"  note: {note}")
    rr = pipeline.recompute(args.env)
    print(f"recompute({args.env}): {rr['rows']} rows, {rr['posted']} posted, "
          f"{rr['dedup_dropped']} cross-source duplicate(s) dropped, "
          f"{rr['review']} to review; "
          f"{'changed' if rr['changed'] else 'no change'} (hash {rr['hash']})")


def cmd_serve(args) -> None:
    from .web import server
    server.serve(port=args.port, bind=args.bind)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        prog="beangulp_plaid",
        description="Plaid + beangulp ingestion front end (sandbox and production).",
    )
    p.add_argument("--env", choices=sorted(config.BASE_URLS),
                   default="sandbox", help="Plaid environment (default: sandbox)")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("sandbox-item", help="(sandbox) create a test item and save its token")
    s.add_argument("--institution", default="ins_109508",
                   help="sandbox institution id (default ins_109508, 'First Platypus Bank')")
    s.add_argument("--username", default=None,
                   help="sandbox test username (user_transactions_dynamic has realistic history)")
    s.add_argument("--password", default=None, help="sandbox test password")
    s.add_argument("--reset", action="store_true", help="replace an existing sandbox item")
    s.set_defaults(func=cmd_sandbox_item)

    s = sub.add_parser("accounts", help="list the item's accounts")
    s.add_argument("--init-map", action="store_true", help="write draft beancount paths")
    s.set_defaults(func=cmd_accounts)

    s = sub.add_parser("map", help="set the beancount path for a plaid account id")
    s.add_argument("account_id")
    s.add_argument("path", help='e.g. "Assets:Bank:Checking"')
    s.set_defaults(func=cmd_map)

    s = sub.add_parser("transactions", help="fetch a date range and render a .bean file")
    s.add_argument("--start", default=None, help="YYYY-MM-DD (default: --days ago)")
    s.add_argument("--end", default=None, help="YYYY-MM-DD (default: today)")
    s.add_argument("--days", type=int, default=90, help="lookback when --start is omitted")
    s.add_argument("--account", default=None, help="only this Plaid account id")
    s.set_defaults(func=cmd_transactions)

    s = sub.add_parser("fetch", help="cron-friendly cursor sync; appends to the raw log and recomputes")
    s.set_defaults(func=cmd_fetch)

    s = sub.add_parser("recompute", help="rebuild the derived layer + ledger from the raw log (no API calls)")
    s.set_defaults(func=cmd_recompute)

    s = sub.add_parser("backfill", help="one-time full-history import (first-cursor sync) into the raw log")
    s.set_defaults(func=cmd_backfill)

    s = sub.add_parser("status", help="show stored state for the environment")
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("link", help="attach an account via Plaid Link (server-side poll)")
    s.add_argument("--products", default="transactions",
                   help="comma-separated: transactions,investments,liabilities")
    s.add_argument("--client-name", default="Personal Finance")
    s.add_argument("--public-token", default=None,
                   help="skip the prompt and exchange this token directly")
    s.set_defaults(func=cmd_link)

    s = sub.add_parser("csv-import",
                       help="import an institution CSV export into the raw log "
                            "(synthetic item; idempotent by row hash)")
    s.add_argument("file", help="the CSV export file")
    s.add_argument("--item", required=True,
                   help='synthetic item id, e.g. "csv-some-broker"')
    s.add_argument("--account", required=True,
                   help="account slug within the item, e.g. 401k")
    s.add_argument("--name", required=True, help="account display name")
    s.add_argument("--type", dest="account_type", required=True,
                   choices=("investment", "depository"),
                   help="account type (drives the pipeline path)")
    s.add_argument("--map", dest="mapping", required=True,
                   help="path to the column/type mapping JSON (private config)")
    s.add_argument("--opening-balance", default=None,
                   help="reported balance as of the export date; written as a "
                        "balance snapshot so the opening is derived (optional)")
    s.set_defaults(func=cmd_csv_import)

    s = sub.add_parser("truthifi-login",
                       help="OAuth login for the Truthifi MCP data source")
    s.add_argument("--finish", metavar="CALLBACK_URL", default=None,
                   help="complete the login with the callback URL the browser "
                        "ended on (the UI Connect button does this for you)")
    s.set_defaults(func=cmd_truthifi_login)

    s = sub.add_parser("truthifi-sync",
                       help="sync Fidelity (and other Truthifi-linked) "
                            "accounts into the raw log")
    s.add_argument("--with-balances", action="store_true",
                   help="also fetch the latest balance per account "
                        "(1 credit) for opening-balance reconciliation")
    s.set_defaults(func=cmd_truthifi_sync)

    s = sub.add_parser("truthifi-tools",
                       help="list the tools the Truthifi MCP server exposes")
    s.add_argument("--schema", action="store_true",
                   help="also print each tool's input schema")
    s.set_defaults(func=cmd_truthifi_tools)

    s = sub.add_parser("sources-check",
                       help="read-only Plaid coverage check for the sources "
                            "in config/sources.json")
    s.add_argument("--all", action="store_true",
                   help="check every source, not just access=plaid ones")
    s.set_defaults(func=cmd_sources_check)

    from . import fetchers as _fetchers
    s = sub.add_parser("fetch-artifact",
                       help="ingest agent-fetched raw artifacts (fetch-only "
                            "contract): store verbatim + extract + recompute")
    s.add_argument("--source", required=True, help="source id from config/sources.json")
    s.add_argument("--kind", required=True,
                   choices=sorted(_fetchers.KINDS),
                   help="artifact kind")
    s.add_argument("files", nargs="+", help="the fetched artifact file(s)")
    s.set_defaults(func=cmd_fetch_artifact)

    s = sub.add_parser("statement-import",
                       help="import a statement PDF (the institution's own "
                            "document) into the raw log: store verbatim, "
                            "parse, recompute. The deep-history path.")
    s.add_argument("--source", required=True,
                   help="source id from config/sources.json")
    s.add_argument("--account", required=True,
                   help="the account slug in the source's config")
    s.add_argument("file", help="the statement PDF")
    s.set_defaults(func=cmd_statement_import)

    s = sub.add_parser("serve", help="run the web app")
    s.add_argument("--port", type=int, default=8899)
    s.add_argument("--bind", default="0.0.0.0",
                   help="bind address (default 0.0.0.0, per the standing setup; "
                        "use 127.0.0.1 to keep it loopback-only)")
    s.set_defaults(func=cmd_serve)

    args = p.parse_args(argv)
    try:
        if args.func in (cmd_status, cmd_serve):
            args.func(args)  # read-only / long-running: serve locks per request instead
        else:
            with lock.data_lock():
                args.func(args)
    except lock.Busy as e:
        print(f"busy: {e}", file=sys.stderr)
        sys.exit(3)
    except PlaidError as e:
        print(f"plaid error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
