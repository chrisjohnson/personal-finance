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

from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import config, plaid, pipeline, rawlog, state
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
        if not item.get("access_token"):
            continue  # CSV source: no Plaid token, nothing to refresh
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
            config.unmapped_path(brief.get("type"), brief.get("mask"))
        )
        out[acct_id] = (path, brief.get("balance"), brief.get("currency"))
    return out


def _item_ids(st: dict) -> str:
    return ",".join(sorted(state.items(st)))


def _write_snapshots(env: str) -> int:
    """Append one balance-snapshot batch per item to the raw log.

    The snapshots are the institution-reported balances from the
    /accounts/get briefs we just fetched, stored as raw data. They are the
    anchor the derived layer uses for opening balances, so a recompute
    stays a pure function of (raw log, config). Returns the number of
    snapshot records written.
    """
    st = state.require_state(env)
    written = 0
    for item_id, item in state.items(st).items():
        ts = _now()
        snaps = []
        for acct_id, brief in (item.get("accounts") or {}).items():
            if brief.get("balance") is None:
                continue
            snaps.append({
                "record_type": "balance_snapshot",
                "snapshot_id": f"snap-{acct_id}-{ts}",
                "account_id": acct_id,
                "balance": str(brief["balance"]),
                "currency": brief.get("currency") or "USD",
                "fetched_at": ts,
            })
        if snaps:
            rawlog.append_batch(env, item_id, {},
                                endpoint="accounts/get (balance snapshots)",
                                snapshots=snaps)
            written += len(snaps)
    return written


# Overlap for the investments date window: institutions date their
# investment transactions with some lag, so re-fetch the last week of
# history on every run. Dedup happens in the raw-log fold by
# investment_transaction_id, so overlap is safe.
INVESTMENTS_OVERLAP_DAYS = 7
INVESTMENTS_HISTORY_START = "2015-01-01"


def sync_investments(env: str) -> int:
    """Fetch /investments/transactions for every item with investment
    accounts and append them to the raw log. Returns the number of raw
    records appended.

    The investments product has no cursor sync, so this is date-windowed:
    from the item's last-synced max date minus the overlap (or the history
    start on first run) to today.
    """
    st = state.require_state(env)
    today = date.today().isoformat()
    written = 0
    for item_id, item in state.items(st).items():
        if not item.get("access_token"):
            continue  # CSV source: no Plaid token, nothing to sync
        has_inv = any(brief.get("type") == "investment"
                      for brief in (item.get("accounts") or {}).values())
        if not has_inv:
            continue
        inv_state = item.setdefault("investments", {})
        last_max = inv_state.get("last_max_date")
        if last_max:
            start = (date.fromisoformat(last_max)
                     - timedelta(days=INVESTMENTS_OVERLAP_DAYS)).isoformat()
        else:
            start = INVESTMENTS_HISTORY_START
        payload = plaid.investments_transactions(
            env, item["access_token"], start, today)
        txs = payload.get("investment_transactions") or []
        # The securities reference resolves security_id -> name; it is
        # fetched on every run (cheap) and stored as raw data so the
        # derived layer stays a pure function of the raw log.
        secs = []
        try:
            secs = plaid.investments_holdings(
                env, item["access_token"]).get("securities") or []
        except PlaidError:
            pass  # holdings unavailable: names fall back to security_id
        if txs or secs:
            rawlog.append_batch(env, item_id, {},
                                endpoint="investments/transactions/get",
                                investment_transactions=txs,
                                securities=secs)
            written += len(txs)
            dates = [t.get("date") for t in txs if t.get("date")]
            if dates:
                inv_state["last_max_date"] = max(
                    last_max or "", max(dates))
        inv_state["last_sync"] = _now()
    state.save_state(env, st)
    return written


def fetch(env: str, out_dir: Path | None = None) -> dict:
    """One cursor-sync run across all connected items. Returns a summary.

    The sync is an *ingestion* step only: every page is appended to the
    immutable raw log. All transformation (categorization, transfer
    pairing, ledger) happens in pipeline.recompute, which rebuilds the
    derived layer from raw + config — so a run with nothing new produces
    no changes and no rewrite, and a config change can be applied to the
    whole history by recomputing.
    """
    st = state.require_state(env)
    briefs, info = refresh_accounts(env)

    fetched = 0
    new = 0
    removed = 0
    pages = 0
    for item_id, item in state.items(st).items():
        if not item.get("access_token"):
            continue  # CSV source: no Plaid token, nothing to sync
        start_cursor = item.get("cursor") or ""
        cursor = start_cursor
        restarts = 0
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
            pages += 1
            fetched += len(payload.get("added") or []) \
                + len(payload.get("modified") or [])
            new += len(payload.get("added") or [])
            removed += len(payload.get("removed") or [])
            rawlog.append_batch(env, item_id, payload,
                                endpoint="transactions/sync",
                                cursor_start=cursor,
                                cursor_end=payload.get("next_cursor") or "")
            cursor = payload.get("next_cursor") or ""
            if not payload.get("has_more") or pages >= 25:
                break
        item["cursor"] = cursor

    state.save_state(env, st)
    sync_investments(env)
    _write_snapshots(env)
    result = pipeline.recompute(env)

    summary: dict = {
        "env": env,
        "items": info,
        "pages": pages,
        "seen": result["rows"],
        "new": new,
        "removed": removed,
        "file": result["ledger"] if result["changed"] else None,
        "report": result["report"],
    }
    summary.update({k: result[k] for k in
                    ("rows", "posted", "pending", "review",
                     "transfers_paired", "transfers_unpaired", "changed")})
    st["last_sync"] = {
        "at": _now(), "mode": "cursor",
        "file": result["ledger"].split("/")[-1] if result["changed"] else None,
        "summary": result["report"],
        "unruled": [],
    }
    state.save_state(env, st)
    return summary


def _transactions_get_pages(env: str, token: str, start: str, end: str):
    """Yield (page_n, payload) for every page of /transactions/get.

    /transactions/get is paginated: keep following ``next_cursor`` until it
    comes back equal to the cursor we sent (Plaid's end-of-range signal).
    Callers append one raw-log batch per page.
    """
    cursor = ""
    for page_n in range(1, 1001):
        payload = plaid.transactions_get(env, token, start, end,
                                         start_cursor=cursor or None)
        yield page_n, payload, cursor
        next_cursor = payload.get("next_cursor") or ""
        if not next_cursor or next_cursor == cursor:
            return
        cursor = next_cursor


def history(env: str, start: str, end: str, account: str | None = None,
            out_dir: Path | None = None) -> dict:
    """/transactions/get over a date range. The rows enter the raw log (as
    ``added`` — replay dedupes by id), then the derived layer is rebuilt,
    so the range re-fetch applies the CURRENT rules to the whole dataset."""
    st = state.require_state(env)
    count = 0
    for item_id, item in state.items(st).items():
        if not item.get("access_token"):
            continue  # CSV source: no Plaid token, nothing to sync
        for page_n, payload, cursor_sent in _transactions_get_pages(
                env, item["access_token"], start, end):
            txs = payload.get("transactions") or []
            if account:
                txs = [t for t in txs if t.get("account_id") == account]
            if not txs:
                continue
            batch = {"request_id": payload.get("request_id") or "",
                     "added": txs, "modified": [], "removed": []}
            rawlog.append_batch(env, item_id, batch,
                                endpoint=f"transactions/get {start}..{end} page {page_n}",
                                cursor_start=cursor_sent,
                                cursor_end=payload.get("next_cursor") or "")
            count += len(txs)

    refresh_accounts(env)
    result = pipeline.recompute(env)
    st = state.load_state(env)
    st["last_sync"] = {
        "at": _now(), "mode": "range",
        "file": result["ledger"].split("/")[-1] if result["changed"] else None,
        "summary": result["report"], "unruled": [],
    }
    state.save_state(env, st)
    return {
        "env": env,
        "file": result["ledger"] if result["changed"] else None,
        "count": count,
        "report": result["report"],
        "changed": result["changed"],
    }


def backfill(env: str) -> dict:
    """One-time (or re-run) full-history import, into the raw log, then
    recompute.

    Uses /transactions/sync from the FIRST (empty) cursor — the same full
    initial sync the very first connect performs. /transactions/get
    deliberately returns less history for freshly-linked items (the bank's
    history is still being assembled), which makes it the wrong tool for a
    backfill. Each page is appended as its own raw-log batch; replay dedupes
    by transaction id, so re-running is idempotent and only ever adds rows.

    After the run, each item's cursor sits at the end of its full history,
    so subsequent cursor-syncs pick up exactly where the backfill stopped.
    """
    st = state.require_state(env)
    count = 0
    for item_id, item in state.items(st).items():
        if not item.get("access_token"):
            continue  # CSV source: no Plaid token, nothing to sync
        cursor = ""
        pages = 0
        while True:
            try:
                payload = plaid.transactions_sync(env, item["access_token"],
                                                  cursor)
            except PlaidError as e:
                if "MUTATION_DURING_PAGINATION" not in (e.code or "").upper():
                    raise
                cursor = ""  # restart the full walk once
            pages += 1
            rawlog.append_batch(
                env, item_id, payload,
                endpoint="transactions/sync (backfill from first cursor)",
                cursor_start=cursor,
                cursor_end=payload.get("next_cursor") or "")
            count += len(payload.get("added") or [])
            cursor = payload.get("next_cursor") or ""
            if not payload.get("has_more") or pages >= 25:
                break
        item["cursor"] = cursor
    state.save_state(env, st)
    refresh_accounts(env)
    sync_investments(env)
    _write_snapshots(env)
    result = pipeline.recompute(env)
    st = state.load_state(env)
    st["last_sync"] = {
        "at": _now(), "mode": "backfill",
        "file": result["ledger"].split("/")[-1] if result["changed"] else None,
        "summary": f"backfilled {count} rows; {result['report']}",
        "unruled": [],
    }
    state.save_state(env, st)
    return {**result, "fetched": count}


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
