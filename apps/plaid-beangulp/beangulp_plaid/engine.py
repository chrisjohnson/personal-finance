"""Fetch orchestration: the cron path, plus connect helpers for CLI and web.

fetch(env) does, in order:
  1. /accounts/get            fresh account briefs + balances (for assertions)
  2. /transactions/sync loop  from the stored cursor, paging to the end
  3. drop removed rows
  4. render a self-contained .bean (out/sync-<env>-<stamp>.bean)
  5. advance the cursor and save state

Idempotent and cron-safe: a run with nothing new advances the cursor, writes
no file, and exits 0. A run is safe to retry after a crash — the cursor is
only saved after the .bean is written.
"""

from __future__ import annotations

import time
from datetime import date, datetime, timezone
from pathlib import Path

from . import config, plaid, render, state


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(env: str, payload: dict) -> dict:
    """Store an exchanged item (access_token + item_id) in state.

    `payload` is the /item/public_token/exchange response. Persists the token
    immediately: a created/linked item is the valuable artifact.
    """
    st = state.load_state(env)
    st.update({
        "env": env,
        "access_token": payload["access_token"],
        "item_id": payload.get("item_id"),
        "linked": date.today().isoformat(),
        "cursor": None,
        "accounts": {},
    })
    state.save_state(env, st)
    return st


def refresh_accounts(env: str) -> tuple[dict[str, dict], str | None]:
    """/accounts/get -> (briefs by account id, item_id). Caches in state."""
    st = state.require_state(env)
    accounts, item_id = plaid.fetch_accounts(env, st["access_token"])
    briefs = {a["account_id"]: plaid.account_brief(a) for a in accounts}
    st["accounts"] = briefs
    if item_id:
        st["item_id"] = item_id
    state.save_state(env, st)
    return briefs, item_id


def _balances(briefs: dict[str, dict], mappings: dict[str, str]) -> dict:
    """plaid account id -> (beancount path, balance, currency)."""
    out = {}
    for acct_id, brief in briefs.items():
        path = mappings.get(acct_id) or (
            f"Assets:Unmapped:{brief.get('type') or 'unknown'}-{brief.get('mask') or '??????'}"
        )
        out[acct_id] = (path, brief.get("balance"), brief.get("currency"))
    return out


def fetch(env: str, out_dir: Path | None = None) -> dict:
    """One cursor-sync run. Returns a summary dict (see keys in the doc)."""
    st = state.require_state(env)
    out_dir = out_dir or config.OUT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    briefs, item_id = refresh_accounts(env)
    if not item_id:
        item_id = st.get("item_id")  # API shape without items[] — use stored
    mappings = config.load_account_map()
    rules = config.load_rules()

    collected: dict[str, dict] = {}
    cursor_before = st.get("cursor") or ""
    cursor = cursor_before
    payload: dict = {}
    pages = 0
    while True:
        payload = plaid.transactions_sync(env, st["access_token"], cursor)
        for key in ("added", "modified"):
            for tx in payload.get(key) or []:
                collected[str(tx["transaction_id"])] = tx
        pages += 1
        if not payload.get("has_more") or pages >= 25:
            break
        cursor = payload["next_cursor"]

    removed = {str(r["transaction_id"]) for r in payload.get("removed") or []}
    transactions = [t for t in collected.values() if t["transaction_id"] not in removed]
    cursor_after = payload.get("next_cursor") or cursor

    summary: dict = {
        "env": env,
        "item_id": item_id,
        "pages": pages,
        "seen": len(transactions),
        "removed": len(removed),
        "file": None,
    }

    last = {
        "at": _now(), "mode": "cursor", "file": None,
        "summary": f"{len(transactions)} rows seen, nothing new to post",
        "unruled": [],
    }
    posted = [t for t in transactions if not t.get("pending")]
    if posted:
        meta = {
            "endpoint": "transactions/sync",
            "item_id": item_id,
            "env": env,
            "start": min(t["date"] for t in posted),
            "end": date.today().isoformat(),
            "fetched_at": _now(),
            "request_id": payload.get("request_id"),
            "cursor_before": cursor_before,
            "cursor_after": cursor_after,
        }
        text, report = render.render_bean(
            transactions, briefs, mappings, rules,
            _balances(briefs, mappings), meta,
        )
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        path = out_dir / f"sync-{env}-{stamp}.bean"
        path.write_text(text)
        summary["file"] = str(path)
        summary["report"] = report.summary()
        last = {
            "at": _now(), "mode": "cursor", "file": path.name,
            "summary": report.summary(), "unruled": report.unrulled,
        }

    st["cursor"] = cursor_after
    st["last_sync"] = last
    state.save_state(env, st)
    summary["cursor"] = cursor_after
    return summary


def history(env: str, start: str, end: str, account: str | None = None,
            out_dir: Path | None = None) -> dict:
    """/transactions/get over a date range (the backfill / inspection path)."""
    st = state.require_state(env)
    out_dir = out_dir or config.OUT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    payload = plaid.transactions_get(env, st["access_token"], start, end)
    transactions = payload.get("transactions") or []
    if account:
        transactions = [t for t in transactions if t.get("account_id") == account]

    briefs = st.get("accounts") or {}
    mappings = config.load_account_map()
    rules = config.load_rules()
    meta = {
        "endpoint": "transactions/get",
        "item_id": st.get("item_id"),
        "env": env,
        "start": start,
        "end": end,
        "fetched_at": _now(),
        "request_id": payload.get("request_id"),
        "cursor_before": "",
        "cursor_after": "",
    }
    text, report = render.render_bean(
        transactions, briefs, mappings, rules,
        _balances(briefs, mappings), meta,
    )
    path = out_dir / f"transactions-{env}-{start}..{end}.bean"
    path.write_text(text)
    st["last_sync"] = {
        "at": _now(), "mode": "range", "file": path.name,
        "summary": report.summary(), "unruled": report.unrulled,
    }
    state.save_state(env, st)
    return {
        "env": env,
        "file": str(path),
        "count": len(transactions),
        "report": report.summary(),
    }


def status(env: str) -> dict:
    """State summary for the CLI and the web footer."""
    st = state.load_state(env)
    briefs = st.get("accounts") or {}
    mappings = config.load_account_map()
    return {
        "env": env,
        "linked": st.get("linked"),
        "item_id": st.get("item_id"),
        "cursor": st.get("cursor"),
        "accounts": [
            {
                "id": acct_id,
                **brief,
                "mapped": acct_id in mappings,
                "path": mappings.get(acct_id),
            }
            for acct_id, brief in sorted(briefs.items())
        ],
        "has_token": bool(st.get("access_token")),
    }
