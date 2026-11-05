#!/usr/bin/env python3
"""plaid_beangulp.py — a minimal Plaid → Beancount fetcher (standalone experiment).

Goal: prove that a small script can (a) connect to Plaid accounts and
(b) pull transaction history into Beancount entries, well enough to be run
from cron in place of a bigger ingestion pipeline.

Deliberately small:
  * stdlib only — no venv, no packages, runs under any python3
  * one file, subcommands: setup / accounts / transactions / fetch / link
  * outputs .bean files (the same shape beangulp would produce) into out/

Environments
  sandbox     https://sandbox.plaid.com     items are created by `setup`
  production  https://production.plaid.com  items are attached by `link`

Secrets (NEVER committed)
  .env in this directory, gitignored:
      PLAID_CLIENT_ID=...
      PLAID_SANDBOX_SECRET=...
      PLAID_PRODUCTION_SECRET=...
  The environment (PLAID_ENV) and the --env flag select sandbox|production;
  the matching secret key is used.

State (NEVER committed)
  state/<env>.json, mode 0600: access token, item id, account cache, sync
  cursor. Each Plaid access token is tied to one linked institution item.

Account mapping (NEVER committed)
  accounts.json: { "<plaid-account-id>": "Assets:Bank:Checking", ... }
  Accounts without a mapping fall back to Assets:Unmapped:<type>-<mask>.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import stat
import sys
import time
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib import error, request

HERE = Path(__file__).resolve().parent
ENV_FILE = HERE / ".env"
STATE_DIR = HERE / "state"
OUT_DIR = HERE / "out"
ACCOUNTS_MAP_FILE = HERE / "accounts.json"

BASE_URLS = {
    "sandbox": "https://sandbox.plaid.com",
    "production": "https://production.plaid.com",
}
LINK_URLS = {
    "sandbox": "https://sandbox.plaid.com/link#/",
    "production": "https://plaid.com/link#/",
}
SECRET_KEYS = {
    "sandbox": "PLAID_SANDBOX_SECRET",
    "production": "PLAID_PRODUCTION_SECRET",
}

#: Plaid reports amounts with "positive = outflow from the owner's pocket"
#: (a deposit is negative, a purchase positive, a loan payment negative, an
#: accrued interest charge positive). In Beancount the posting to the primary
#: account (asset OR liability) is the negation: -plaid_amount.
#:
#: The offsetting account depends on the account type:
#:   Assets:      inflow -> Income:Uncategorized, outflow -> Expenses:Uncategorized
#:   Liabilities: payment (liability down)  -> Assets:Clearing:Plaid  (cash side unknown)
#:              accrual (liability up, e.g. interest) -> Expenses:Interest
SIGN_NOTE = ("plaid: positive=outflow -> primary posting = -plaid_amount; "
             "assets offset to Income/Expenses:Uncategorized, "
             "liability payments offset to Assets:Clearing:Plaid, "
             "liability accruals to Expenses:Interest")

TIMEOUT = 30


class PlaidError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


# --- secrets / config ---------------------------------------------------------


def load_env_file() -> dict[str, str]:
    """Parse .env as KEY=VALUE lines. Never executed, only read."""
    values: dict[str, str] = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip().strip("'\"")
    return values


def credentials(env: str) -> tuple[str, str]:
    env_values = load_env_file()
    # The process environment wins over .env, so a one-off override works:
    # PLAID_SANDBOX_SECRET=... python3 plaid_beangulp.py accounts
    def pick(key: str) -> str:
        return os.environ.get(key) or env_values.get(key) or ""

    client_id = pick("PLAID_CLIENT_ID")
    secret = pick(SECRET_KEYS[env])
    missing = []
    if not client_id:
        missing.append("PLAID_CLIENT_ID")
    if not secret:
        missing.append(SECRET_KEYS[env])
    if missing:
        raise SystemExit(
            f"missing credential(s): {', '.join(missing)}.\n"
            f"Add them to {ENV_FILE} (gitignored) — never to a committed file."
        )
    return client_id, secret


# --- HTTP ---------------------------------------------------------------------


def plaid_post(env: str, path: str, fields: dict[str, object]) -> dict:
    """JSON POST to the Plaid API. Returns the decoded JSON body.

    Plaid deprecated form-encoded requests; the current API wants a JSON body
    with client_id and secret as fields.
    """
    client_id, secret = credentials(env)
    body = json.dumps({**fields, "client_id": client_id, "secret": secret}).encode()
    req = request.Request(
        BASE_URLS[env] + path,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with request.urlopen(req, timeout=TIMEOUT) as resp:
            payload = json.loads(resp.read().decode())
    except error.HTTPError as e:
        try:
            detail = json.loads(e.read().decode())
        except Exception:
            detail = {}
        # Plaid's error field is `error_message` (not `message`).
        msg = detail.get("error_message") or detail.get("message") or str(e)
        raise PlaidError(detail.get("error_code", f"http-{e.code}"), msg) from None
    except error.URLError as e:
        raise PlaidError("network", f"cannot reach {BASE_URLS[env]}: {e.reason}") from None
    if not isinstance(payload, dict):
        raise PlaidError("bad-response", "unexpected non-object response")
    return payload


# --- state --------------------------------------------------------------------


def state_path(env: str) -> Path:
    return STATE_DIR / f"{env}.json"


def load_state(env: str) -> dict:
    path = state_path(env)
    if path.exists():
        return json.loads(path.read_text())
    return {"env": env, "access_token": None, "item_id": None,
            "accounts": {}, "cursor": None}


def save_state(env: str, state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = state_path(env)
    path.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)  # 0600


def require_state(env: str) -> dict:
    state = load_state(env)
    if not state.get("access_token"):
        how = ("run `plaid_beangulp.py setup` (sandbox)"
               if env == "sandbox" else "run `plaid_beangulp.py link` (production)")
        raise SystemExit(f"no access token for {env!r}. {how} first.")
    return state


def require_token(args) -> tuple[str, str, dict]:
    env = args.env
    state = require_state(env)
    return env, state["access_token"], state


# --- accounts / mapping ---------------------------------------------------------


def fetch_accounts(env: str, access_token: str) -> tuple[list[dict], str | None]:
    payload = plaid_post(env, "/accounts/get", {"access_token": access_token})
    accounts = payload.get("accounts") or []
    item_id = None
    if payload.get("items"):
        item_id = payload["items"][0].get("item_id")
    return accounts, item_id


def account_brief(a: dict) -> dict:
    """Account summary, tolerating both the current API (type/subtype are
    top-level strings) and the older shape (type: {class, subtype})."""
    atype = a.get("type")
    if isinstance(atype, dict):
        atype_str, subtype = atype.get("class"), atype.get("subtype")
    else:
        atype_str, subtype = atype, a.get("subtype")
    balances = a.get("balances")
    if isinstance(balances, dict):
        balances = [balances]
    elif not balances:
        balances = [{}]
    return {
        "name": a.get("name"),
        "official-name": a.get("official_name"),
        "mask": a.get("mask"),
        "type": atype_str,
        "subtype": subtype,
        "balance": balances[0].get("balance", balances[0].get("current")),
        "currency": balances[0].get("iso_currency_code"),
    }


def load_account_map() -> dict[str, str]:
    if ACCOUNTS_MAP_FILE.exists():
        return json.loads(ACCOUNTS_MAP_FILE.read_text())
    return {}


def beancount_account_for(account_id: str, brief: dict) -> str:
    """Map a Plaid account to a Beancount path, with a visible fallback."""
    mapped = load_account_map().get(account_id)
    if mapped:
        return mapped
    atype = brief.get("type") or "unknown"
    mask = brief.get("mask") or "??????"
    return f"Assets:Unmapped:{atype}-{mask}"


# --- beancount rendering ---------------------------------------------------------


def _bean_amount(value) -> Decimal:
    d = Decimal(str(value))
    return d.quantize(Decimal("0.01"))


def _bean_str(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _transaction_block(tx: dict, brief: dict) -> tuple[list[str], tuple[str, str]]:
    """One posted transaction as .bean lines, plus the two accounts it uses."""
    plaid_amount = _bean_amount(tx["amount"])
    primary_amount = -plaid_amount
    acct = beancount_account_for(str(tx.get("account_id")), brief)
    if acct.startswith("Assets:"):
        payee = "Income:Uncategorized" if primary_amount > 0 else "Expenses:Uncategorized"
    else:
        # Liabilities: primary_amount > 0 means a payment (debt down) whose
        # cash side we cannot know — park it in a clearing account. A
        # negative primary means the debt grew (interest accrual).
        payee = "Assets:Clearing:Plaid" if primary_amount > 0 else "Expenses:Interest"
    desc = _bean_str(tx.get("name") or tx.get("official_name") or "")
    txn_id = str(tx["transaction_id"])
    block = [
        f'{tx["date"]} * "{desc}"',
        f'  plaid-txn-id: "{txn_id}"',
    ]
    # Beancount 3.x: keys and links come before the first posting. Link
    # tokens allow only [A-Za-z0-9\-_/.] (no colons), so the link is
    # best-effort; the key above always carries the full id.
    if re.fullmatch(r"[A-Za-z0-9\-_/.]+", txn_id):
        block.append(f"  ^plaid-{txn_id}")
    block += [
        f"  {acct}  {primary_amount} {tx.get('iso_currency_code') or 'USD'}",
        f"  {payee}",
        "",
    ]
    return block, (acct, payee)


def render_bean(transactions: list[dict], account_briefs: dict[str, dict],
                meta: dict) -> tuple[str, int]:
    """Render posted (non-pending) transactions to a self-contained .bean
    document: provenance header, open directives, then the transactions.

    Returns (text, skipped_pending_count).
    """
    blocks: list[list[str]] = []
    accounts: set[str] = set()
    skipped = 0
    for tx in transactions:
        if tx.get("pending"):
            skipped += 1
            continue
        try:
            _bean_amount(tx["amount"])
        except (KeyError, InvalidOperation):
            raise PlaidError("bad-amount",
                              f"transaction {tx.get('transaction_id')}: amount {tx.get('amount')!r}")
        brief = account_briefs.get(str(tx.get("account_id")), {})
        block, used = _transaction_block(tx, brief)
        accounts.update(used)
        blocks.append(block)

    open_date = meta["start"]
    lines = [
        "; generated by plaid_beangulp.py — do not edit by hand",
        f"; source: plaid {meta['endpoint']} item={meta.get('item_id') or '?'} env={meta['env']}",
        f"; range: {meta['start']}..{meta['end']}  fetched: {meta['fetched_at']}",
        f"; request-id: {meta.get('request_id') or '?'}",
        f"; sign-convention: {SIGN_NOTE}",
        "",
    ]
    for acct in sorted(accounts):
        lines.append(f"{open_date} open {acct}")
    lines.append("")
    for block in blocks:
        lines += block
    return "\n".join(lines), skipped


def write_output(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    print(f"wrote {path} ({len(text)} bytes)")


# --- display helpers ---------------------------------------------------------------


def fmt_money(value) -> str:
    try:
        return f"{Decimal(str(value)):,.2f}"
    except (InvalidOperation, TypeError, ValueError):
        return str(value)


def show_accounts(env: str, state: dict, accounts: list[dict]) -> None:
    print(f"{env} item {state.get('item_id') or '?'} — {len(accounts)} account(s):")
    for a in accounts:
        brief = account_brief(a)
        mapped = load_account_map().get(a["account_id"])
        mapping = mapped or f"(unmapped → {beancount_account_for(a['account_id'], brief)})"
        print(f"  {a['account_id']}")
        print(f"    {brief['name']}  **{brief['mask']}  {brief['type']}/{brief['subtype']}  "
              f"{fmt_money(brief['balance'])} {brief['currency'] or ''}".rstrip())
        print(f"    beancount: {mapping}")


def show_transactions(transactions: list[dict], limit: int = 20) -> None:
    print(f"{len(transactions)} transaction(s):")
    for tx in transactions[:limit]:
        pend = "  (pending)" if tx.get("pending") else ""
        print(f"  {tx['date']}  {fmt_money(tx['amount']):>12}  {tx.get('name') or ''}{pend}")
    if len(transactions) > limit:
        print(f"  … and {len(transactions) - limit} more")


# --- commands --------------------------------------------------------------------


def cmd_setup(args) -> None:
    if args.env != "sandbox":
        raise SystemExit("`setup` is a sandbox-only command (production items attach via `link`).")
    # Current sandbox flow (docs: /docs/api/sandbox/):
    #   1. /sandbox/public_token/create  -> public_token for a new test Item
    #   2. /item/public_token/exchange   -> access_token
    print(f"creating sandbox item at {args.institution} …")
    fields: dict[str, object] = {
        "institution_id": args.institution,
        "initial_products": ["transactions"],
    }
    if args.username or args.password:
        fields["options"] = {
            "override_username": args.username or "user_good",
            "override_password": args.password or "pass_good",
        }
    payload = plaid_post(args.env, "/sandbox/public_token/create", fields)
    exchange = plaid_post(args.env, "/item/public_token/exchange",
                          {"public_token": payload["public_token"]})
    access_token = exchange["access_token"]
    item_id = exchange.get("item_id")

    state = load_state(args.env)
    if state.get("access_token") and not args.reset:
        print(f"note: replacing existing sandbox token for item {state.get('item_id')}")
    state.update({
        "env": args.env,
        "access_token": access_token,
        "item_id": item_id,
        "institution": args.institution,
        "linked": date.today().isoformat(),
        "cursor": None,
        "accounts": {},
    })
    # Persist the token immediately: a created item is the valuable artifact,
    # and a later display bug must not strand it.
    save_state(args.env, state)
    print(f"connected. item_id={item_id} (token saved to {state_path(args.env)}, 0600)")
    accounts, _ = fetch_accounts(args.env, access_token)
    state["accounts"] = {a["account_id"]: account_brief(a) for a in accounts}
    save_state(args.env, state)
    print()
    show_accounts(args.env, state, accounts)
    print("\nnext:  python3 plaid_beangulp.py accounts --init-map")
    print("       python3 plaid_beangulp.py transactions")


def cmd_accounts(args) -> None:
    env, token, state = require_token(args)
    accounts, item_id = fetch_accounts(env, token)
    if item_id:
        state["item_id"] = item_id
    state["accounts"] = {a["account_id"]: account_brief(a) for a in accounts}
    save_state(env, state)
    show_accounts(env, state, accounts)
    if args.init_map:
        existing = load_account_map()
        draft = dict(existing)
        for a in accounts:
            draft.setdefault(a["account_id"], f"Assets:TODO:{(account_brief(a)['subtype'] or 'account')}")
        ACCOUNTS_MAP_FILE.write_text(json.dumps(draft, indent=2) + "\n")
        print(f"\nwrote draft {ACCOUNTS_MAP_FILE} (gitignored) — edit the beancount paths to taste.")


def _date_range(args) -> tuple[str, str]:
    end = args.end or date.today().isoformat()
    start = args.start or (date.today() - timedelta(days=args.days)).isoformat()
    if start > end:
        raise SystemExit(f"start {start} is after end {end}")
    return start, end


def cmd_transactions(args) -> None:
    env, token, state = require_token(args)
    start, end = _date_range(args)
    fields = {"access_token": token, "start_date": start, "end_date": end}
    if args.count:
        fields["count"] = str(args.count)
    print(f"fetching {env} transactions {start}..{end} …")
    payload = plaid_post(env, "/transactions/get", fields)
    transactions = payload.get("transactions") or []
    if args.account:
        transactions = [t for t in transactions if t.get("account_id") == args.account]
    briefs = state.get("accounts") or {}
    # Refresh briefs from this response's accounts section if present.
    show_transactions(transactions)

    meta = {
        "endpoint": "transactions/get",
        "item_id": state.get("item_id"),
        "env": env,
        "start": start,
        "end": end,
        "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "request_id": payload.get("request_id"),
    }
    text, skipped = render_bean(transactions, briefs, meta)
    out = Path(args.output) if args.output else OUT_DIR / f"transactions-{start}..{end}.bean"
    write_output(out, text)
    if skipped:
        print(f"note: {skipped} pending transaction(s) transcribed but excluded (pending rows do not post)")


def cmd_fetch(args) -> None:
    """Cron-friendly sync: /transactions/sync from the stored cursor, forward.

    Writes one .bean per run containing only the new/changed rows, advances
    the cursor, and exits 0 even when nothing changed. Safe to run repeatedly.
    """
    env, token, state = require_token(args)
    end = date.today().isoformat()
    collected: dict[str, dict] = {}
    cursor = state.get("cursor") or ""
    payload: dict = {}
    pages = 0
    while True:
        # Current /transactions/sync takes only access_token + cursor
        # (date fields were removed; the cursor defines the window).
        payload = plaid_post(env, "/transactions/sync",
                             {"access_token": token, "cursor": cursor})
        for key in ("added", "modified"):
            for tx in payload.get(key) or []:
                collected[str(tx["transaction_id"])] = tx
        pages += 1
        if not payload.get("has_more") or pages >= 25:
            break
        cursor = payload["next_cursor"]

    removed = {str(r["transaction_id"]) for r in payload.get("removed") or []}
    transactions = [t for t in collected.values() if t["transaction_id"] not in removed]

    briefs = state.get("accounts") or {}
    posted = [t for t in transactions if not t.get("pending")]
    if not posted:
        print(f"fetch({env}): no new posted transactions (cursor advanced)")
    else:
        meta = {
            "endpoint": "transactions/sync",
            "item_id": state.get("item_id"),
            "env": env,
            "start": min(t["date"] for t in posted) if posted else end,
            "end": end,
            "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "request_id": payload.get("request_id"),
        }
        text, skipped = render_bean(transactions, briefs, meta)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        out = OUT_DIR / f"sync-{env}-{stamp}.bean"
        write_output(out, text)
        print(f"fetch({env}): {len(posted)} posted row(s)" +
              (f", {skipped} pending excluded" if skipped else ""))
    state["cursor"] = payload.get("next_cursor") or cursor
    save_state(env, state)


def cmd_link(args) -> None:
    if args.env != "production":
        raise SystemExit("`link` is a production command. In sandbox, use `setup`.")
    if args.public_token:
        public_token = args.public_token
    else:
        products = [p.strip() for p in args.products.split(",") if p.strip()]
        fields: dict[str, object] = {
            "client_name": args.client_name,
            "products": products,
            "country_codes": ["US"],
            "language": "en",
        }
        print("creating link token …")
        payload = plaid_post(args.env, "/link/token/create", fields)
        link_token = payload["link_token"]
        link_client_id = payload["link_client_id"]
        frag = base64.b64encode(json.dumps({
            "clientID": link_client_id,
            "linkToken": link_token,
            "version": "stable",
        }).encode()).decode()
        url = LINK_URLS["production"] + frag
        expires = payload.get("expiration")
        print("\nOpen this URL in a browser and log in (valid ~5 minutes):")
        print(f"\n  {url}\n")
        if expires:
            print(f"token expires: {expires}")
        print("After login, Plaid redirects to a URL containing ?public_token=… .")
        try:
            public_token = input("paste the public token here: ").strip()
        except EOFError:
            raise SystemExit("no public token provided (re-run with --public-token).")
        if not public_token:
            raise SystemExit("no public token provided.")

    print("exchanging public token for an access token …")
    payload = plaid_post(args.env, "/item/public_token/exchange",
                         {"public_token": public_token})
    state = load_state(args.env)
    state.update({
        "env": args.env,
        "access_token": payload["access_token"],
        "item_id": payload.get("item_id"),
        "linked": date.today().isoformat(),
        "cursor": None,
        "accounts": {},
    })
    save_state(args.env, state)
    print(f"connected. item_id={payload.get('item_id')} "
          f"(token saved to {state_path(args.env)}, 0600)\n")
    print("next:  python3 plaid_beangulp.py --env production accounts --init-map")


# --- CLI --------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(
        prog="plaid_beangulp.py",
        description="Minimal Plaid → Beancount fetcher (standalone experiment).",
    )
    p.add_argument("--env", choices=sorted(BASE_URLS),
                   default=os.environ.get("PLAID_ENV") or "sandbox",
                   help="Plaid environment (default: $PLAID_ENV or sandbox)")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("setup", help="(sandbox) create a test item and save its token")
    s.add_argument("--institution", default="ins_109508",
                   help="sandbox institution id (default ins_109508, 'First Platypus Bank')")
    s.add_argument("--username", default=None,
                   help="sandbox test username (default user_good; "
                        "user_transactions_dynamic has realistic history)")
    s.add_argument("--password", default=None, help="sandbox test password (default pass_good)")
    s.add_argument("--reset", action="store_true", help="replace an existing sandbox item")
    s.set_defaults(func=cmd_setup)

    s = sub.add_parser("accounts", help="list the item's accounts")
    s.add_argument("--init-map", action="store_true",
                   help="write a draft accounts.json for editing")
    s.set_defaults(func=cmd_accounts)

    s = sub.add_parser("transactions", help="fetch a date range and render a .bean file")
    s.add_argument("--start", default=None, help="YYYY-MM-DD (default: --days ago)")
    s.add_argument("--end", default=None, help="YYYY-MM-DD (default: today)")
    s.add_argument("--days", type=int, default=90, help="lookback when --start is omitted (default 90)")
    s.add_argument("--account", default=None, help="only this Plaid account id")
    s.add_argument("--count", type=int, default=None, help="max rows to request")
    s.add_argument("-o", "--output", default=None, help="output .bean path (default out/…)")
    s.set_defaults(func=cmd_transactions)

    s = sub.add_parser("fetch", help="cron-friendly cursor sync; writes out/sync-*.bean")
    s.set_defaults(func=cmd_fetch)

    s = sub.add_parser("link", help="(production) attach a real account via Plaid Link")
    s.add_argument("--products", default="transactions",
                   help="comma-separated: transactions,investments,liabilities,…")
    s.add_argument("--client-name", default="Personal Finance")
    s.add_argument("--public-token", default=None,
                   help="skip the prompt and exchange this token directly")
    s.set_defaults(func=cmd_link)

    args = p.parse_args(argv)
    try:
        args.func(args)
    except PlaidError as e:
        print(f"plaid error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
