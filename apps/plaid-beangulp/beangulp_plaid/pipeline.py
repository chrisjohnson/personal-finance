"""The derived layer: recompute everything from raw + config.

    raw log (immutable)  --replay-->  canonical rows
    canonical rows       --rules-->   categorized rows  (user rules first,
                                                            then defaults)
    categorized rows     --pair-->    transfers resolved
    categorized rows     --render-->  out/derived/<env>/ledger.bean
                                      out/derived/<env>/categorized.json

Invariants:
  * the raw log is never touched (append-only, owned by rawlog)
  * every derived artifact is a pure function of (raw log, config):
    recompute is idempotent — running it twice yields byte-identical output
  * config (rules, account map) may change at any time; the next recompute
    regenerates the whole dataset with the new logic
  * amounts are exact decimals; rows are ordered deterministically
    (date, transaction_id) so output bytes are stable
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import config, kinds, rawlog, recipes, render, state, transfers


# --- cross-source dedup ----------------------------------------------------------


def _source_kind(tx: dict) -> str:
    """Which source kind wrote a row, from its id namespace.

    Plaid/Truthifi ids are opaque (no prefix); CSV rows are 'csv-…';
    statement rows are 'stmt-…'. The namespace is the provenance — it is
    fixed at import time and cannot drift.
    """
    tid = str(tx.get("transaction_id") or "")
    if tid.startswith("csv-"):
        return "csv"
    if tid.startswith("stmt-"):
        return "stmt"
    return "plaid"


def dedup_sources(rows: dict[str, dict],
                  priority: dict[str, int]) -> tuple[dict[str, dict], list[dict]]:
    """Drop rows that are the same real event already seen from another
    source. Returns (kept rows, drop report).

    A backfilled statement (or CSV) covers the same months the live feed
    already has; without this, recompute would post the same payment
    twice — once per source. Grouping is by (account, date, amount):
    within a group, each source's copies of an event are indistinguishable
    from each other's, so the number of real events is the LARGEST per-
    source count in the group (every source saw the whole month), and the
    highest-precedence copies are kept, the rest dropped. Multiset
    semantics matter: two distinct $5.00 purchases on one day are two
    events in every source, and a naive "one per key" would destroy one.

    Precedence (config/dedup.json, default plaid > csv > stmt): the live
    feed is the most current view of a row, so when two sources disagree
    about what an event is, the live feed's copy is the one kept.
    Deterministic: ties break on transaction_id, so recompute is
    byte-stable.
    """
    groups: dict[tuple, list[str]] = {}
    for tid, tx in rows.items():
        try:
            amt = str(Decimal(str(tx.get("amount"))))
        except InvalidOperation:
            amt = str(tx.get("amount"))
        key = (str(tx.get("account_id")), str(tx.get("date")), amt)
        groups.setdefault(key, []).append(tid)

    dropped: dict[str, dict] = {}
    report: list[dict] = []
    for key, tids in groups.items():
        if len(tids) < 2:
            continue
        counts: dict[str, int] = {}
        for t in tids:
            k = _source_kind(rows[t])
            counts[k] = counts.get(k, 0) + 1
        events = max(counts.values())
        ordered = sorted(tids, key=lambda t: (
            priority.get(_source_kind(rows[t]), 99), t))
        for t in ordered[events:]:
            dropped[t] = rows[t]
            report.append({
                "id": t,
                "source": _source_kind(rows[t]),
                "account_id": key[0],
                "date": key[1],
                "amount": key[2],
            })
    kept = {t: rows[t] for t in rows if t not in dropped}
    report.sort(key=lambda r: (r["account_id"], r["date"], r["id"]))
    return kept, report


# --- classification -----------------------------------------------------------


@dataclass
class Categorized:
    tx: dict
    account_path: str
    account_type: str | None
    category: str | None      # offset account (rule target or fallback)
    rule: str | None          # matched rule name
    rule_source: str | None   # user | default
    kind: str                 # expense | income | transfer | transfer-paired
                              # | review | pending | investment
    pair_id: str | None = None


def _class_kind(account: str) -> str:
    if account.startswith("Expenses:"):
        return "expense"
    if account.startswith("Income:"):
        return "income"
    if account.startswith(("Assets:", "Liabilities:")):
        return "transfer"
    return "expense"


def _is_transfer_row(tx: dict, rule_account: str | None) -> bool:
    """Plaid's TRANSFER flag, or a rule that targets the InTransit sentinel."""
    return transfers.is_transfer(tx) or rule_account == transfers.INTRANSIT


def _sanitize_symbol(text: str) -> str:
    """A fund name into a beancount-safe position segment.

    Segments are [A-Z][A-Za-z0-9-]*: uppercase first letter, spaces to
    hyphens, everything else dropped.
    """
    text = re.sub(r"[^A-Za-z0-9 ]", "", str(text or "")).strip()
    if not text:
        return ""
    return text[0].upper() + re.sub(r"\s+", "-", text[1:])


def _investment_tx(inv: dict, securities: dict[str, dict]) -> dict:
    """Canonical wrapper for a raw /investments/transactions/get object.

    The raw object is the canonical record (raw boundary); this adapter
    gives it the transaction-row shape the rest of the pipeline expects.
    Sign: the record's ``amount`` is already outflow-positive (live-verified
    2026-11: buys +, dividends/contributions/sweep-outs -), so it is used
    as-is. Securities are referenced by opaque ``security_id``; the name
    (when the institution provides one — some provide only names, no
    symbols) comes from the raw securities reference, sanitized into a
    position-account segment.
    """
    sec = securities.get(str(inv.get("security_id") or "")) or {}
    symbol = _sanitize_symbol(sec.get("symbol") or sec.get("name")) \
        or str(inv.get("security_id") or "UNKNOWN")
    amount = inv.get("amount")
    return {
        "transaction_id": str(inv.get("investment_transaction_id")),
        # carried through for the spending view's per-security buckets
        # (the ledger rendering does not use it)
        "security_id": str(inv.get("security_id") or ""),
        "date": inv.get("date") or "",
        "name": inv.get("name") or "investment transaction",
        "amount": str(Decimal(str(amount))) if amount is not None else "0",
        "account_id": str(inv.get("account_id")),
        "iso_currency_code": inv.get("iso_currency_code") or "USD",
        "investments": [{
            "symbol": symbol,
            "quantity": inv.get("quantity"),
            "price": inv.get("price"),
        }],
        "type": inv.get("type") or "",
        "subtype": inv.get("subtype"),
    }


def categorize_all(rows: dict[str, dict], inv_rows: dict[str, dict],
                   securities: dict[str, dict],
                   briefs: dict[str, dict],
                   mappings: dict[str, str],
                   rules: list[dict]) -> list[Categorized]:
    """Classify every canonical row. Deterministic order: date, then id."""
    merged = {**rows}
    for iid, inv in inv_rows.items():
        merged[iid] = _investment_tx(inv, securities)
    out: list[Categorized] = []
    for tid in sorted(merged, key=lambda t: (merged[t].get("date") or "", t)):
        tx = merged[tid]
        acct_id = str(tx.get("account_id"))
        brief = briefs.get(acct_id, {})
        path = mappings.get(acct_id) or config.unmapped_path(
            brief.get("type"), brief.get("mask"))
        c = Categorized(tx=tx, account_path=path,
                        account_type=brief.get("type"),
                        category=None, rule=None, rule_source=None,
                        kind="review")
        if tx.get("pending"):
            c.kind = "pending"
            out.append(c)
            continue
        if brief.get("type") == "investment":
            c.kind = "investment"
            out.append(c)
            continue
        matched = recipes._match_rule_full(tx, rules)
        if matched:
            c.rule, c.category, c.rule_source = matched
        if _is_transfer_row(tx, c.category):
            c.kind = "transfer"
        elif c.category:
            c.kind = _class_kind(c.category)
        elif path.startswith("Liabilities:"):
            # Inflow to a liability (negative) is a payment: a transfer leg.
            # Outflow (positive) with no matching rule is a purchase or fee
            # we don't know yet: it goes to the review queue as
            # Expenses:Uncategorized — NOT a transfer, and NOT "interest"
            # (real interest charges get their own rule, assigned once from
            # the review queue).
            if Decimal(str(tx["amount"])) < 0:
                c.kind = "transfer"
                c.category = "Assets:Clearing:Plaid"
            else:
                c.kind = "review"
                c.category = "Expenses:Uncategorized"
        else:
            c.kind = "review"
            c.category = ("Income:Uncategorized"
                          if Decimal(str(tx["amount"])) < 0
                          else "Expenses:Uncategorized")
        out.append(c)
    return out


# --- transfer pairing -----------------------------------------------------------


def pair_transfers(cats: list[Categorized],
                   max_day_gap: int = 2,
                   manual_pairs: list[list[str]] | None = None,
                   one_sided: list[str] | None = None
                   ) -> tuple[list[Categorized], list[tuple[Categorized, Categorized]], list[Categorized], list[Categorized]]:
    """Pair transfer legs by exact amount within max_day_gap days.

    Returns (remaining_cats, pairs, unpaired_legs, one_sided_legs).
    A pair is (debit leg, credit leg) — one outflow row and one
    inflow row of identical amount.

    ``manual_pairs`` (user judgments, from config/pairs.json) pair
    legs the automatic matcher missed — e.g. a date gap over
    max_day_gap. They apply after auto-pairing, only to legs that
    are still unpaired, and must balance (the render asserts it).
    ``one_sided`` legs are acknowledged as having no visible
    counterparty: they are excluded from matching and reported
    separately, not as open unpaired legs.
    """
    marked = {str(i) for i in (one_sided or [])}
    legs = [c for c in cats if c.kind == "transfer"
            and str(c.tx["transaction_id"]) not in marked]
    # a leg whose destination is its own account is a self-transfer
    # (internal sweep): it nets to zero by construction and never
    # needs a counterparty — closed, not unpaired
    self_ids = {str(c.tx["transaction_id"]) for c in legs
                if c.category == c.account_path}
    legs = [c for c in legs
            if str(c.tx["transaction_id"]) not in self_ids]
    by_amount: dict[Decimal, list[Categorized]] = {}
    for c in legs:
        amt = abs(recipes.amount_of(c.tx))
        by_amount.setdefault(amt, []).append(c)

    pairs: list[tuple[Categorized, Categorized]] = []
    paired_ids: set[str] = set()
    for amt, group in by_amount.items():
        debits = sorted((c for c in group if Decimal(str(c.tx["amount"])) > 0),
                        key=lambda c: (c.tx.get("date") or "", str(c.tx["transaction_id"])))
        credits = sorted((c for c in group if Decimal(str(c.tx["amount"])) < 0),
                         key=lambda c: (c.tx.get("date") or "", str(c.tx["transaction_id"])))
        available = list(credits)
        for d in debits:
            # the credit closest in date (deterministic tie-break: list order)
            c = min(available, key=lambda c: _day_gap(d.tx.get("date"), c.tx.get("date"))) \
                if available else None
            if c is not None and _day_gap(d.tx.get("date"), c.tx.get("date")) <= max_day_gap:
                pairs.append((d, c))
                paired_ids.update({str(d.tx["transaction_id"]),
                                   str(c.tx["transaction_id"])})
                available.remove(c)
            # a debit with no nearby credit (e.g. a card payment whose card
            # account is not linked) simply stays unpaired — it must NOT stop
            # the rest of the amount group from pairing.

    # manual overrides: pair legs the automatic matcher left over
    open_legs = {str(c.tx["transaction_id"]): c for c in legs
                 if str(c.tx["transaction_id"]) not in paired_ids}
    for a, b in (manual_pairs or []):
        da, db = open_legs.get(str(a)), open_legs.get(str(b))
        if da is None or db is None:
            continue  # already auto-paired or no longer a transfer leg
        # normalize direction: the outflow leg is the debit
        if Decimal(str(da.tx["amount"])) < 0:
            da, db = db, da
        pairs.append((da, db))
        paired_ids.update({str(da.tx["transaction_id"]),
                           str(db.tx["transaction_id"])})
        open_legs.pop(str(a), None)
        open_legs.pop(str(b), None)

    # every leg stays in the result (in the original sorted order): paired
    # legs are marked, unpaired legs keep kind "transfer" and are rendered
    # through their destination (InTransit when unknown)
    for c in legs:
        if str(c.tx["transaction_id"]) in paired_ids:
            c.kind = "transfer-paired"
    unpaired = [c for c in cats if c.kind == "transfer"
                and str(c.tx["transaction_id"]) not in marked
                and str(c.tx["transaction_id"]) not in self_ids]
    one_sided_legs = [c for c in cats if c.kind == "transfer"
                      and str(c.tx["transaction_id"]) in marked]
    # stable pair id
    for i, (d, c) in enumerate(pairs, 1):
        d.pair_id = c.pair_id = f"pair-{i:04d}"
    return cats, pairs, unpaired, one_sided_legs


def _day_gap(a: str | None, b: str | None) -> int:
    try:
        return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)
    except (TypeError, ValueError):
        return 10 ** 6


# --- rendering -------------------------------------------------------------------


def build_blocks(cats: list[Categorized],
                 pairs: list[tuple[Categorized, Categorized]],
                 securities: dict[str, dict] | None = None,
                 ) -> tuple[list[list[str]], set[str], dict[str, Decimal],
                            render.Report, dict[str, dict]]:
    """Build the transaction blocks for every posted row.

    Returns (blocks, accounts, nets, report, inv_meta) where ``nets`` is the
    algebraic net posting per account path — the same numbers the ledger
    will contain, which the opening-balance derivation needs.
    """
    report = render.Report()
    blocks: list[list[str]] = []
    accounts: set[str] = set()
    nets: dict[str, Decimal] = {}
    intransit_net: dict[str, Decimal] = {}
    inv_meta: dict[str, dict] = {}
    _securities = securities or {}

    def net(path: str, amount: Decimal) -> None:
        nets[path] = nets.get(path, Decimal(0)) + amount

    # paired transfers: one transaction, two account postings, no clearing
    for d, c in pairs:
        amt = recipes.amount_of(d.tx)  # positive: outflow leg
        assert amt == -recipes.amount_of(c.tx), \
            f"pair {d.pair_id}: legs do not balance"
        txn_id = str(d.tx["transaction_id"])
        desc = render._bean_str(d.tx.get("name") or d.tx.get("official_name") or "transfer")
        lines = [f'{d.tx["date"]} * "{desc}"',
                 f'  plaid-txn-id: "{txn_id}"',
                 f'  plaid-txn-pair: "{txn_id}+{str(c.tx["transaction_id"])}"']
        if render._link_safe(txn_id):
            lines.append(f"  ^plaid-{txn_id}")
        cur = d.tx.get("iso_currency_code") or "USD"
        lines.append(f"  {d.account_path}  -{amt} {cur}")
        lines.append(f"  {c.account_path}  {amt} {cur}")
        lines.append("")
        blocks.append(lines)
        accounts.update({d.account_path, c.account_path})
        net(d.account_path, -amt)
        net(c.account_path, amt)
        report.posted += 1

    for c in cats:
        if c.kind in ("transfer-paired",):
            continue
        tx = c.tx
        if c.kind == "pending":
            report.pending += 1
            continue
        try:
            amt = recipes.amount_of(tx)
        except (KeyError, ValueError):
            raise ValueError(
                f"transaction {tx.get('transaction_id')}: "
                f"bad amount {tx.get('amount')!r}") from None
        cur = tx.get("iso_currency_code") or "USD"
        primary = -amt

        if c.kind == "investment":
            block = recipes.recipe_investment(tx, c.account_path, [])
            if block.skip:
                report.skipped_kinds.append(f"{tx.get('transaction_id')} ({block.kind})")
                continue
            report.posted += 1
            if block.kind:
                report.kinds[block.kind] = report.kinds.get(block.kind, 0) + 1
            inv_meta[str(tx.get("transaction_id"))] = {
                "kind": block.kind,
                "security": (_securities
                             .get(str(tx.get("security_id") or ""))
                             or {}).get("name"),
            }
            for p in block.postings:
                accounts.add(p.account)
                if p.amount is not None:
                    net(p.account, p.amount)
            blocks.append(render._transaction_block(tx, block, cur))
            continue

        if c.kind == "transfer":
            # unpaired leg. If the rule (or the liability fallback in
            # categorize_all) already names the destination, post there
            # directly; only a truly unknown destination goes through the
            # InTransit clearing account.
            if c.category in (None, transfers.INTRANSIT):
                offset = transfers.intransit_account(tx)
                intransit_net[offset] = intransit_net.get(offset, Decimal(0)) + amt
            else:
                offset = c.category
            report.posted += 1
            block = recipes.Block(postings=[
                recipes.Posting(c.account_path, primary),
                recipes.Posting(offset, -primary),
            ], intransit=offset if offset.startswith("Assets:InTransit") else None)
            blocks.append(render._transaction_block(tx, block, cur))
            accounts.update({c.account_path, offset})
            net(c.account_path, primary)
            net(offset, -primary)
            continue

        # expense / income / review / transfer-to-known-account
        offset = c.category
        block = recipes.Block(postings=[
            recipes.Posting(c.account_path, primary),
            recipes.Posting(offset, -primary),
        ], rule=c.rule)
        report.posted += 1
        if c.kind == "review":
            report.unrulled.append(tx.get("name") or tx.get("official_name") or "?")
        blocks.append(render._transaction_block(tx, block, cur))
        accounts.update({c.account_path, offset})
        net(c.account_path, primary)
        net(offset, -primary)

    report.one_sided_transfers = sorted(a for a, net_ in intransit_net.items()
                                        if net_ != 0)
    report.accounts = sorted(accounts)
    return blocks, accounts, nets, report, inv_meta


def render_ledger(cats: list[Categorized], pairs: list[tuple[Categorized, Categorized]],
                  balances: dict[str, tuple[str, object, str | None]],
                  meta: dict) -> tuple[str, render.Report]:
    """Build the .bean from categorized rows + paired transfers."""
    blocks, accounts, _nets, report, _inv = build_blocks(cats, pairs)
    text = render.assemble_bean(blocks, accounts, balances, meta, report)
    return text, report


# --- opening balances ---------------------------------------------------------------

# A derived opening larger than this multiple of the account's total
# window activity (or $1, whichever is greater) is implausible: it
# signals missing data or a sign-convention bug, and the report says so.
OPENING_SANITY_MULT = Decimal(10)


def _derive_openings(snapshots: dict[str, dict], cats: list[Categorized],
                     mappings: dict[str, str],
                     nets: dict[str, Decimal]) -> list[dict]:
    """Derive the opening balance for each mapped account with a snapshot.

    ``opening = reported_balance - net window activity`` — the exact
    posting that makes the account's ledger total equal the
    institution-reported balance. It is a pure function of raw data (the
    snapshot record + the activity rows), so a backfill that extends the
    window simply re-derives a smaller opening; nothing is ever entered
    by hand. Mapped accounts only: an unmapped placeholder is not a real
    account.
    """
    out: list[dict] = []
    for acct_id in sorted(snapshots):
        snap = snapshots[acct_id]
        path = mappings.get(acct_id)
        if not path:
            continue
        try:
            reported = Decimal(str(snap.get("balance")))
        except (InvalidOperation, TypeError, ValueError):
            continue
        # Beancount's algebraic balance for a liability is the NEGATIVE of
        # the amount owed (a purchase posts negative, a payment positive).
        # Assets are debit-positive as-is.
        target = -reported if path.startswith("Liabilities:") else reported
        activity = nets.get(path, Decimal(0))
        opening = target - activity
        if abs(opening) < Decimal("0.005"):
            continue  # already reconciles: nothing to derive
        # Window start = the account's first activity date; for an
        # account with no activity in the window, the snapshot's own date.
        dates = [c.tx.get("date") for c in cats
                 if c.account_path == path and c.tx.get("date")]
        date_ = (min(dates) if dates
                 else (str(snap.get("fetched_at") or "")[:10] or "1970-01-01"))
        warning = None
        if abs(opening) > OPENING_SANITY_MULT * max(abs(activity), Decimal(1)):
            warning = (f"implausible opening {path}: {opening} vs window "
                       f"activity {activity} — check for missing data")
        out.append({
            "path": path,
            "date": date_,
            "amount": str(render._money(opening)),
            "currency": snap.get("currency") or "USD",
            "reported": str(reported),
            "activity": str(activity),
            "snapshot_id": str(snap.get("snapshot_id") or ""),
            "warning": warning,
        })
    return out


# --- recompute ---------------------------------------------------------------------


def derived_dir(env: str) -> Path:
    return config.OUT_DIR / "derived" / env


def recompute(env: str) -> dict:
    """Rebuild every derived artifact from the raw log + current config.

    Returns a summary: {rows, posted, pending, review, transfers, ledger,
    changed, hash, report}.
    """
    st = state.load_state(env)
    items = state.items(st)
    # account briefs come from the state cache (no API call): recompute is
    # offline, deterministic, and instant.
    briefs: dict[str, dict] = {}
    for item in items.values():
        briefs.update(item.get("accounts") or {})
    mappings = config.load_account_map()
    rules = recipes.load_all_rules()

    # orders/receipts (fetch details) are served straight from the raw-log
    # replay by the /orders endpoint; they do not enter the ledger
    rows, inv_rows, snapshots, securities, _orders, _receipts, _stmt_bal = \
        rawlog._fold(env)
    # Cross-source dedup: the same event from two sources (live feed +
    # backfilled statement/CSV) is one event. Applied to the depository
    # rows only — investment rows from different sources are distinct
    # namespaces the kinds map already separates.
    rows, dedup_report = dedup_sources(rows, config.load_dedup())
    cats = categorize_all(rows, inv_rows, securities, briefs, mappings, rules)
    pcfg = config.load_pairs()
    cats, pairs, unpaired, one_sided_legs = pair_transfers(
        cats, manual_pairs=pcfg["manual_pairs"],
        one_sided=pcfg["one_sided"])

    # NOTE: no wall-clock values may enter the derived content — the ledger
    # and categorized.json must be a pure function of (raw log, config), so
    # recompute is byte-stable and no-op detection works. Fetch provenance
    # (timestamps, cursors) lives in state.last_sync / last_recompute only.
    meta = {
        "endpoint": "raw-log replay",
        "item_id": ",".join(sorted(items)),
        "env": env,
        "start": min((c.tx.get("date") for c in cats if c.tx.get("date")),
                     default="1970-01-01"),
        "end": max((c.tx.get("date") for c in cats if c.tx.get("date")),
                   default="1970-01-01"),
        "request_id": "",
    }
    balances = _balances(briefs, mappings)

    blocks, accounts, nets, report, inv_meta = build_blocks(cats, pairs,
                                                            securities)

    # Derived opening balances: for each mapped account with a raw balance
    # snapshot, post the exact delta that reconciles the ledger total to
    # the reported balance. Pure function of (raw log, config); a
    # backfill re-derives them, it never edits them.
    openings = _derive_openings(snapshots, cats, mappings, nets)
    for e in openings:
        blocks.append(render.opening_block(e))
        accounts.update({e["path"], "Equity:Opening-Balance"})
        report.openings.append(f'{e["path"]} {e["amount"]} {e["currency"]} @ {e["date"]}')
        if e["warning"]:
            report.opening_warnings.append(e["warning"])
    report.accounts = sorted(accounts)

    text = render.assemble_bean(blocks, accounts, balances, meta, report)

    # categorized.json — the machine-readable derived layer for the dashboard
    by_cat: dict[str, Decimal] = {}
    for c in cats:
        if c.kind in ("expense", "income") and c.category:
            by_cat[c.category] = by_cat.get(c.category, Decimal(0)) \
                + abs(recipes.amount_of(c.tx))
    cat_doc = {
        "env": env,
        "rows": [
            {
                "id": str(c.tx["transaction_id"]),
                "date": c.tx.get("date"),
                "name": c.tx.get("name") or c.tx.get("official_name") or "",
                "amount": str(recipes.amount_of(c.tx)),
                "account_id": str(c.tx.get("account_id")),
                "account_path": c.account_path,
                "category": c.category,
                "rule": c.rule,
                "rule_source": c.rule_source,
                "kind": c.kind,
                "pending": bool(c.tx.get("pending")),
                "pair_id": c.pair_id,
                # investment rows: the classified kind (buy/sell/
                # contribution/...) + security name — the spending view
                # uses these to offer investment outflows as a toggle
                "inv_kind": (inv_meta.get(
                    str(c.tx["transaction_id"])) or {}).get("kind")
                if c.kind == "investment" else None,
                "security": (inv_meta.get(
                    str(c.tx["transaction_id"])) or {}).get("security")
                if c.kind == "investment" else None,
            } for c in cats
        ],
        "summary": {
            "rows": len(cats),
            "posted": report.posted,
            "pending": report.pending,
            "review": len(report.unrulled),
            "transfers_paired": len(pairs),
            "transfers_unpaired": len(unpaired),
            "transfers_one_sided": len(one_sided_legs),
            "dedup_dropped": len(dedup_report),
            "by_category": {k: str(v) for k, v in
                            sorted(by_cat.items(), key=lambda kv: -kv[1])},
        },
        # Which rows lost the cross-source dedup and to whom — the
        # audit trail for "why is my statement row not in the ledger".
        # Capped: a first backfill can drop a few hundred, and the UI
        # wants the count, not the list.
        "dedup_drops": dedup_report[:200],
        "unpaired_transfers": [
            {"id": str(c.tx["transaction_id"]), "date": c.tx.get("date"),
             "name": c.tx.get("name"), "amount": str(recipes.amount_of(c.tx)),
             "account_path": c.account_path} for c in unpaired
        ],
        "one_sided_transfers": [
            {"id": str(c.tx["transaction_id"]), "date": c.tx.get("date"),
             "name": c.tx.get("name"), "amount": str(recipes.amount_of(c.tx)),
             "account_path": c.account_path} for c in one_sided_legs
        ],
        "openings": [
            {k: v for k, v in e.items() if k != "warning"} |
            ({"warning": e["warning"]} if e["warning"] else {})
            for e in openings
        ],
    }

    ddir = derived_dir(env)
    ddir.mkdir(parents=True, exist_ok=True)
    (ddir / "categorized.json").write_text(json.dumps(cat_doc, indent=1,
                                                      sort_keys=True) + "\n")
    ledger_path = ddir / "ledger.bean"
    ledger_path.write_text(text)

    digest = hashlib.sha256(text.encode()).hexdigest()[:16]
    prev = (st.get("last_recompute") or {}).get("hash")
    changed = prev != digest
    st["last_recompute"] = {
        "hash": digest,
        "rows": len(cats),
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    state.save_state(env, st)

    return {
        "env": env,
        "rows": len(cats),
        "posted": report.posted,
        "pending": report.pending,
        "review": len(report.unrulled),
        "transfers_paired": len(pairs),
        "transfers_unpaired": len(unpaired),
        "transfers_one_sided": len(one_sided_legs),
        "dedup_dropped": len(dedup_report),
        "one_sided": report.one_sided_transfers,
        "openings": openings,
        "opening_warnings": report.opening_warnings,
        "ledger": str(ledger_path),
        "changed": changed,
        "hash": digest,
        "report": report.summary(),
    }


def _balances(briefs: dict[str, dict],
              mappings: dict[str, str]) -> dict[str, tuple[str, object, str | None]]:
    out = {}
    for acct_id, brief in briefs.items():
        path = mappings.get(acct_id) or config.unmapped_path(
            brief.get("type"), brief.get("mask"))
        out[acct_id] = (path, brief.get("balance"), brief.get("currency"))
    return out
