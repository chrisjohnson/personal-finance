"""Truthifi data source: MCP tools -> canonical records -> raw log.

The sync is self-driving and idempotent:

- accounts come from ``get_accounts`` (read-only; no balances on the
  free plan, so these accounts book activity without an opening)
- transactions are pulled newest-first in date chunks — the free plan
  returns 20 rows per call with no continuation cursor, so each next
  chunk ends the day before the oldest date in the current one
- identity is a row hash (Truthifi exposes no stable transaction id),
  so re-syncing the same window is a no-op in the fold
- a mid-history quota stop is a clean, resumable state: the item's
  cursor remembers the floor (oldest date loaded so far), so the next
  run continues *below* the floor instead of re-reading loaded pages.
  Once the floor reaches the bottom of the available history, runs
  switch to a recent-only window (45 days) so steady-state syncs cost
  one page of credits

Accounts are typed by the API's ``type`` field: Investing /
Retirement / Education book investment-shaped records (positions,
securities reference); everything else books depository records
(activities only, e.g. the HSA's cash legs).
"""

from __future__ import annotations

import hashlib
from datetime import date, timedelta
from decimal import Decimal

from . import rawlog, state, truthifi_mcp as tf

ITEM_ID = "truthifi"
PAGE_SIZE = 20  # free-plan page size; the API also caps at this

# Truthifi transactionType -> (type, subtype) pair in the shared kinds
# vocabulary. ``memo`` is informational and never booked. Anything not
# listed is a hard error (fail-loud policy, same as CSV import).
TYPES: dict[str, tuple[str, str] | None] = {
    "buy": ("buy", "buy"),
    "sell": ("sell", "sell"),
    "contribution": ("cash", "contribution"),
    "cash_deposit": ("cash", "deposit"),
    "cash_withdrawal": ("cash", "withdrawal"),
    "dividend_payment": ("cash", "dividend"),
    "dividend_reinvestment": ("cash", "dividend reinvestment"),
    "interest_reinvestment": ("cash", "interest reinvestment"),
    "investment_management_fee": ("fee", "account fee"),
    "memo": None,
}

INCLUDE = ["quantity", "price", "amount", "fees", "date", "accountId",
           "description", "security", "transactionType",
           "budgetFlowDetailCategory", "budgetFlowType",
           "accountingCategory"]

INVESTMENT_TYPES = {"Investing", "Retirement", "Education"}


def _is_quota_error(e: tf.TruthifiError) -> bool:
    text = str(e).lower()
    return any(w in text for w in ("quota", "credit", "limit", "exceed"))


def _row_hash(account_id: str, tx: dict) -> str:
    basis = "|".join([
        "truthifi", str(account_id), str(tx.get("date")),
        str(tx.get("transactionType")), str(tx.get("amount")),
        str(tx.get("description")),
    ])
    return "tf-" + hashlib.sha256(basis.encode()).hexdigest()[:16]


def _sec_slug(symbol: str | None, name: str) -> str:
    if symbol:
        slug = symbol.upper().replace("-", "-")
        out = []
        for ch in slug:
            out.append(ch if ch.isalnum() else "-")
        slug = "".join(out).strip("-")
        if len(slug) >= 2:
            return "tf-" + slug
    h = hashlib.sha256(f"truthifi|{name}".encode()).hexdigest()[:12]
    return "tf-" + h


def _is_investment(acct_type: str | None) -> bool:
    return acct_type in INVESTMENT_TYPES


def _canonical(amount, flow_type: str | None) -> str:
    """Source amount + explicit flow direction -> outflow-positive."""
    mag = abs(Decimal(str(amount)))
    if flow_type == "inflow":
        return str(-mag)
    if flow_type == "outflow":
        return str(mag)
    # no direction field: fall back to the source sign (positive = inflow,
    # the convention the live API shows)
    return str(mag) if Decimal(str(amount)) < 0 else str(-mag)


def _register_accounts(env: str, accounts: list[dict]) -> dict:
    st = state.load_state(env)
    item = st["items"].setdefault(ITEM_ID, {
        "access_token": None, "institution": "Truthifi",
        "linked": None, "cursor": None, "accounts": {},
        "source": "truthifi",
    })
    for a in accounts:
        acct_type = "investment" if _is_investment(a.get("type")) \
            else "depository"
        item["accounts"][str(a["accountId"])] = {
            "name": a.get("name") or f"account {a['accountId']}",
            "type": acct_type,
            "subtype": a.get("subType"),
            "mask": None, "balance": None, "currency": "USD",
        }
    state.save_state(env, st)
    return item


def _fetch_pages(session, account_ids: list[str], oldest: str,
                 newest: str) -> tuple[list[dict], bool]:
    """All transactions in [oldest, newest], newest-first date chunks.

    Returns (rows, stopped_early). A quota stop returns the rows already
    fetched with ``stopped_early=True`` — the sync continues with the
    partial data, and a later re-run picks up where the chunks left off
    (row hashes make the overlap a no-op).
    """
    rows: list[dict] = []
    to = newest
    while True:
        args = {
            "include": INCLUDE,
            "dateRange": {"from": oldest, "to": to},
            "sort": {"field": "date", "direction": "desc"},
            "limit": PAGE_SIZE,
        }
        if account_ids:
            args["accountIds"] = account_ids
        try:
            data = session.call_tool("get_transactions", args)
        except tf.TruthifiError as e:
            if _is_quota_error(e):
                return rows, True
            raise
        body = data.get("output", data) if isinstance(data, dict) else data
        page = body if isinstance(body, list) \
            else (body.get("transactions") or [])
        if not page:
            break
        rows.extend(page)
        oldest_on_page = min(str(r.get("date")) for r in page)
        if len(page) < PAGE_SIZE or oldest_on_page <= oldest:
            break
        d = date.fromisoformat(oldest_on_page) - timedelta(days=1)
        to = d.isoformat()
    return rows, False


def _canonical_records(accounts: list[dict],
                       txs: list[dict]) -> tuple[list[dict], list[dict],
                                                 list[dict]]:
    """Split + normalize into (depository, investment, securities)."""
    is_inv = {str(a["accountId"]): _is_investment(a.get("type"))
              for a in accounts}
    depository: list[dict] = []
    investment: list[dict] = []
    securities: dict[str, dict] = {}
    for tx in txs:
        acct = str(tx.get("accountId"))
        ttype = tx.get("transactionType")
        if ttype not in TYPES:
            raise tf.TruthifiError(
                f"unknown Truthifi transactionType {ttype!r} on "
                f"{tx.get('date')} {tx.get('description')!r}; known types: "
                f"{', '.join(sorted(TYPES))}")
        pair = TYPES[ttype]
        if pair is None:  # memo: informational, never booked
            continue
        base = {
            "date": str(tx.get("date")),
            "name": str(tx.get("description") or ttype),
            "amount": _canonical(tx.get("amount") or 0,
                                  tx.get("budgetFlowType")),
            "account_id": acct,
            "iso_currency_code": "USD",
        }
        if not is_inv.get(acct, False):
            depository.append({"transaction_id": _row_hash(acct, tx),
                                **base})
            continue
        sec = tx.get("security") or {}
        handle = sec.get("handle") or {}
        symbol = handle.get("symbol")
        name = handle.get("securityName") or base["name"]
        slug = _sec_slug(symbol, name)
        rec = {
            "investment_transaction_id": _row_hash(acct, tx),
            **base,
            "type": pair[0],
            "subtype": pair[1],
            "security_id": slug,
        }
        if tx.get("quantity") is not None:
            rec["quantity"] = str(Decimal(str(tx["quantity"])))
        if tx.get("price") is not None:
            rec["price"] = str(Decimal(str(tx["price"])))
        if slug not in securities:
            securities[slug] = {"security_id": slug, "name": name,
                                "symbol": symbol}
        investment.append(rec)
    return depository, investment, list(securities.values())


RECENT_WINDOW_DAYS = 45  # steady-state window once history is loaded


def fetch_balance_snapshots(session, newest: str) -> list[dict] | None:
    """Latest per-account balances as raw snapshot records (1 credit).

    Returns None when the call fails (e.g. the daily quota is spent) —
    balances are an optional companion to the transaction sync, and a
    missing snapshot simply means no opening-balance reconciliation
    for that run.
    """
    d = date.fromisoformat(newest)
    args = {
        "include": ["accountId", "initialBalance", "endingBalance"],
        "dateRange": {"from": (d - timedelta(days=1)).isoformat(),
                      "to": d.isoformat()},
    }
    try:
        data = session.call_tool("get_balance_history", args)
    except tf.TruthifiError:
        return None
    body = data.get("output", data) if isinstance(data, dict) else data
    rows = body if isinstance(body, list) else (body or [])
    from .engine import _now
    snaps = []
    now = _now()
    for r in rows:
        bal = r.get("endingBalance")
        if bal is None:
            continue
        snaps.append({
            "record_type": "balance_snapshot",
            "snapshot_id": f"snap-{r.get('accountId')}-{now}",
            "account_id": str(r.get("accountId")),
            "balance": str(Decimal(str(bal))),
            "currency": "USD",
            "fetched_at": now,
        })
    return snaps


def _window(oldest: str, newest: str,
            floor: str | None) -> tuple[str, str]:
    """The date range this run should fetch.

    - no floor: first run, the full available range
    - floor above the bottom: history load in progress — continue
      STRICTLY below the floor. The floor date is loaded by definition
      ("oldest date loaded so far"); re-reading it returns only the
      already-ingested boundary rows, which pins the floor forever
      (live stall of 2025-11-10: two boundary rows returned daily,
      floor never advanced).
    - floor at the bottom: history complete — recent activity only
    """
    if floor is None:
        return oldest, newest
    if floor > oldest:
        hi = (date.fromisoformat(floor) - timedelta(days=1)).isoformat()
        return oldest, max(oldest, hi)
    d = date.fromisoformat(newest) - timedelta(days=RECENT_WINDOW_DAYS)
    return max(oldest, d.isoformat()), newest


def sync(env: str, with_balances: bool = False) -> dict:
    """Full self-driving sync: accounts, transactions, raw log, recompute.

    Resumable across daily credit limits: the item's cursor holds the
    floor (oldest date loaded), so a quota-stopped run is continued by
    the next run without re-reading loaded pages. ``with_balances``
    adds a latest-balance snapshot per account (1 credit) so the
    opening-balance policy can reconcile the window.
    """
    from . import pipeline
    session = tf.open_session()
    try:
        data = session.call_tool("get_accounts", {"include": [
            "accountId", "providerName", "name", "type", "subType",
            "maxAvailableDateRange",
        ]})
    except tf.TruthifiError as e:
        if not _is_quota_error(e):
            raise
        # the credit allowance is spent before anything can be fetched:
        # a clean no-op — state untouched, the next run continues
        st = state.load_state(env)
        floor = (st.get("items") or {}).get(ITEM_ID, {}).get("cursor")
        return {
            "quota_exhausted": True, "accounts": 0, "rows_fetched": 0,
            "depository": 0, "investment": 0, "stopped_early": True,
            "floor": floor, "history_complete": False, "balances": 0,
            "quota_message": str(e),
            "rows": 0, "posted": 0, "review": 0,
            "changed": False, "hash": None,
        }
    accounts = data.get("output", data) if isinstance(data, dict) else data
    if not accounts:
        raise tf.TruthifiError("Truthifi reports no linked accounts")
    item = _register_accounts(env, accounts)
    floor = item.get("cursor")

    oldest = min((a.get("maxAvailableDateRange") or {}).get("from", "1970-01-01")
                 for a in accounts)
    newest = max((a.get("maxAvailableDateRange") or {}).get("to", "1970-01-01")
                 for a in accounts)
    lo, hi = _window(oldest, newest, floor)
    txs, stopped = _fetch_pages(session, [], lo, hi)

    depository, investment, securities = _canonical_records(accounts, txs)
    snaps = fetch_balance_snapshots(session, newest) if with_balances \
        else None
    rawlog.append_batch(
        env, ITEM_ID, {"added": depository},
        endpoint="truthifi",
        investment_transactions=investment,
        securities=securities,
        snapshots=snaps)

    # advance the floor to the oldest date this run ingested; an empty
    # window below an unfinished floor means the gap is fully loaded
    if txs:
        new_floor = min(str(t.get("date")) for t in txs)
        if floor is not None:
            new_floor = min(floor, new_floor)
    elif floor is not None and floor > oldest:
        new_floor = oldest
    else:
        new_floor = floor
    if new_floor != floor:
        st = state.load_state(env)
        st["items"][ITEM_ID]["cursor"] = new_floor
        state.save_state(env, st)

    result = pipeline.recompute(env)
    return {
        "accounts": len(accounts),
        "rows_fetched": len(txs),
        "depository": len(depository),
        "investment": len(investment),
        "stopped_early": stopped,
        "floor": new_floor,
        "history_complete": new_floor == oldest,
        "balances": len(snaps) if snaps is not None else 0,
        **result,
    }
