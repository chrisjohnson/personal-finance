"""Fetch orchestration: the cron path, plus connect helpers for CLI and web.

An environment may hold several connected items — one per institution
(a household often spreads accounts across banks).

fetch(env) does, in order:
  1. /accounts/get per item     fresh briefs + balances (for assertions)
  2. /transactions/sync per item, from each item's own stored cursor
  3. drop removed rows
  4. render ONE self-contained .bean covering every item
  5. advance every cursor and save state

Idempotent and cron-safe: a run with nothing new advances the cursors,
writes no file, and exits 0. A run is safe to retry after a crash — each
cursor is only saved after the .bean is written.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path

from . import config, plaid, render, state
from .plaid import PlaidError


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(env: str, payload: dict) -> dict:
    """Store an exchanged item (access_token + item_id) in state.

    `payload` is the /item/public_token/exchange response. Additive —
    linking another institution adds an item, it does not replace the
    existing ones. Persists the token immediately: a created/linked item
    is the valuable artifact. Returns the item_id.
    """
    item_id = payload.get("item_id") or "unknown-item"
    state.add_item(env, item_id, payload["access_token"])
    return item_id


def refresh_accounts(env: str) -> tuple[dict[str, dict], list[dict]]:
    """/accounts/get for every item -> (merged briefs, per-item info).

    Caches briefs in each item's state entry.
    """
    st = state.require_state(env)
    merged: dict[str, dict] = {}
    info: list[dict] = []
    for item_id, item in state.items(st).items():
        accounts, api_item_id, institution = plaid.fetch_accounts(
            env, item["access_token"])
        item["accounts"] = {}
        for a in accounts:
            brief = plaid.account_brief(a)
            brief["institution"] = institution
            item["accounts"][a["account_id"]] = brief
        item["institution"] = institution or item.get("institution")
        if api_item_id and api_item_id != item_id and api_item_id not in st["items"]:
            # the API knows a better id than we stored (e.g. "unknown-item")
            st["items"][api_item_id] = st["items"].pop(item_id)
        merged.update(item["accounts"])
        info.append({
            "item_id": item_id,
            "institution": item.get("institution"),
            "accounts": len(item["accounts"]),
        })
    state.save_state(env, st)
    return merged, info


def _balances(briefs: dict[str, dict], mappings: dict[str, str]) -> dict:
    """plaid account id -> (beancount path, balance, currency)."""
    out = {}
    for acct_id, brief in briefs.items():
        path = mappings.get(acct_id) or (
            f"Assets:Unmapped:{brief.get('type') or 'unknown'}-{brief.get('mask') or '??????'}"
        )
        out[acct_id] = (path, brief.get("balance"), brief.get("currency"))
    return out


def _item_ids(st: dict) -> str:
    return ",".join(sorted(state.items(st)))


RECENT_CAP = 200


def _recent_rows(transactions: list[dict]) -> list[dict]:
    """The newest rows, compacted for the UI's rule-preview panel.

    Cached in state (0600, gitignored — same tier as out/*.bean) so the
    preview works offline and without extra API calls.
    """
    rows = sorted(transactions, key=lambda t: t.get("date") or "",
                  reverse=True)
    return [{
        "id": str(t.get("transaction_id")),
        "date": t.get("date"),
        "name": t.get("name"),
        "official_name": t.get("official_name"),
        "payee": t.get("payee"),
        "amount": str(t.get("amount")),
        "account_id": t.get("account_id"),
        "pending": bool(t.get("pending")),
    } for t in rows[:RECENT_CAP]]


def fetch(env: str, out_dir: Path | None = None) -> dict:
    """One cursor-sync run across all connected items. Returns a summary."""
    st = state.require_state(env)
    out_dir = out_dir or config.OUT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    briefs, info = refresh_accounts(env)
    mappings = config.load_account_map()
    rules = config.load_rules()

    collected: dict[str, dict] = {}
    removed_ids: set[str] = set()
    seen: dict[str, set[str]] = {}
    pages = 0
    cursors: dict[str, str] = {}
    for item_id, item in state.items(st).items():
        start_cursor = item.get("cursor") or ""
        cursor = start_cursor
        restarts = 0
        payload: dict = {}
        item_ids: set[str] = set()
        while True:
            try:
                payload = plaid.transactions_sync(env, item["access_token"], cursor)
            except PlaidError as e:
                # Bank data changed mid-pagination (live accounts do this).
                # The error says to restart from the last update; we allow
                # one restart, then give up on this item for this run —
                # the next cron run picks it up from the same cursor.
                if "MUTATION_DURING_PAGINATION" in (e.code or "").upper() \
                        and restarts < 1:
                    restarts += 1
                    cursor = start_cursor
                    continue
                raise
            for key in ("added", "modified"):
                for tx in payload.get(key) or []:
                    tid = str(tx["transaction_id"])
                    collected[tid] = tx
                    item_ids.add(tid)
            pages += 1
            if not payload.get("has_more") or pages >= 25:
                break
            cursor = payload["next_cursor"]
        removed_ids |= {str(r["transaction_id"])
                        for r in payload.get("removed") or []}
        cursors[item_id] = payload.get("next_cursor") or cursor
        known = set(item.get("seen") or [])
        seen[item_id] = (known | item_ids) - removed_ids

    transactions = [t for t in collected.values()
                    if t["transaction_id"] not in removed_ids]
    # Only genuinely new rows count as "there is something to post": an item
    # whose history fits in one sync page can never advance its cursor, so
    # without this filter every cron run would re-write the same file.
    new_ids: set[str] = set()
    for item_id, it in state.items(st).items():
        new_ids |= seen[item_id] - set(it.get("seen") or [])
    transactions_new = [t for t in transactions
                        if str(t["transaction_id"]) in new_ids]

    summary: dict = {
        "env": env,
        "items": info,
        "pages": pages,
        "seen": len(transactions),
        "new": len(transactions_new),
        "removed": len(removed_ids),
        "file": None,
    }

    last = {
        "at": _now(), "mode": "cursor", "file": None,
        "summary": f"{len(transactions)} rows seen, nothing new to post",
        "unruled": [],
    }
    posted = [t for t in transactions_new if not t.get("pending")]
    if posted:
        meta = {
            "endpoint": "transactions/sync",
            "item_id": _item_ids(st),
            "env": env,
            "start": min(t["date"] for t in posted),
            "end": date.today().isoformat(),
            "fetched_at": _now(),
        }
        text, report = render.render_bean(
            transactions_new, briefs, mappings, rules,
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

    for item_id in state.items(st):
        st["items"][item_id]["cursor"] = cursors.get(item_id, "")
        st["items"][item_id]["seen"] = sorted(seen[item_id])
    st["last_sync"] = last
    st["recent"] = _recent_rows(transactions)
    state.save_state(env, st)
    return summary


def history(env: str, start: str, end: str, account: str | None = None,
            out_dir: Path | None = None) -> dict:
    """/transactions/get over a date range, merged across all items."""
    st = state.require_state(env)
    out_dir = out_dir or config.OUT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)

    transactions: list[dict] = []
    for item in state.items(st).values():
        payload = plaid.transactions_get(env, item["access_token"], start, end)
        transactions.extend(payload.get("transactions") or [])
    if account:
        transactions = [t for t in transactions
                        if t.get("account_id") == account]

    briefs, info = refresh_accounts(env)
    mappings = config.load_account_map()
    rules = config.load_rules()
    meta = {
        "endpoint": "transactions/get",
        "item_id": _item_ids(st),
        "env": env,
        "start": start,
        "end": end,
        "fetched_at": _now(),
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
    st["recent"] = _recent_rows(transactions)
    state.save_state(env, st)
    return {
        "env": env,
        "file": str(path),
        "count": len(transactions),
        "report": report.summary(),
    }


def disconnect_item(env: str, item_id: str) -> bool:
    """Remove one connected item (its token, cursor, account cache)."""
    return state.remove_item(env, item_id)


def status(env: str) -> dict:
    """State summary for the CLI and the web UI."""
    st = state.load_state(env)
    items = state.items(st)
    mappings = config.load_account_map()
    accounts = []
    for item_id, item in sorted(items.items()):
        for acct_id, brief in sorted((item.get("accounts") or {}).items()):
            accounts.append({
                "id": acct_id,
                "item_id": item_id,
                "institution": item.get("institution"),
                **brief,
                "mapped": acct_id in mappings,
                "path": mappings.get(acct_id),
            })
    return {
        "env": env,
        "items": [
            {
                "item_id": item_id,
                "institution": item.get("institution"),
                "linked": item.get("linked"),
                "has_cursor": bool(item.get("cursor")),
                "accounts": len(item.get("accounts") or {}),
            }
            for item_id, item in sorted(items.items())
        ],
        "accounts": accounts,
        "has_token": bool(items),
    }
