"""Derived views: cash flow, net worth, and spending (phase 3).

All are pure functions of the derived document and the raw log — no
wall clock, exact Decimal, byte-stable over unchanged data.

Cash flow aggregates the categorized rows by month: expenses by top
category (outflow-positive amounts on ``Expenses:`` paths) and income
(inflow, negative amounts on ``Income:`` paths). Transfers and
uncategorized review rows are excluded — they are not spending and not
earning.

Net worth walks the raw balance snapshots in replay order, carrying
each account's latest known balance forward, and sums the mapped
accounts (liability paths subtract). The series accumulates from the
first sync of each source; a source with no snapshot contributes
nothing.

Spending buckets the categorized rows for the charts: expenses by
TOP-LEVEL category (``Expenses:Shopping:Amazon`` buckets as
``Shopping`` now and keeps its full path in the row detail, so future
sub-category sources — paystub withholdings, Amazon breakdowns — slot
in without view changes) and, optionally, investment outflows
(fund purchases + fees, bucketed per security).
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation


def _dec(value) -> Decimal:
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(0)


def cashflow_by_month(rows: list[dict]) -> dict[str, dict]:
    """Categorized rows -> {month: {income, expense_total, net, expenses}}."""
    out: dict[str, dict] = {}
    for r in rows:
        if r.get("pending") or r.get("kind") == "pending":
            continue
        date = str(r.get("date") or "")
        if len(date) < 7:
            continue
        month = date[:7]
        cat = str(r.get("category") or "")
        amt = _dec(r.get("amount"))
        m = out.setdefault(month, {"income": Decimal(0),
                                   "expense_total": Decimal(0),
                                   "expenses": {}})
        if cat.startswith("Expenses:") and amt > 0:
            top = cat.split(":", 2)[1]
            m["expenses"][top] = m["expenses"].get(top, Decimal(0)) + amt
            m["expense_total"] += amt
        elif cat.startswith("Income:") and amt < 0:
            m["income"] += -amt
    for m in out.values():
        m["net"] = m["income"] - m["expense_total"]
        m["income"] = str(m["income"])
        m["expense_total"] = str(m["expense_total"])
        m["net"] = str(m["net"])
        m["expenses"] = {k: str(v) for k, v in
                         sorted(m["expenses"].items(),
                                key=lambda kv: (-kv[1], kv[0]))}
    return out


def networth_series(snapshots: list[dict],
                    mappings: dict[str, str]) -> list[dict]:
    """All raw balance snapshots -> net-worth points over time.

    Each point is the sum of every mapped account's latest known
    balance at that moment; liability paths (``Liabilities:…``)
    subtract. Unmapped accounts are excluded (their path is unknown,
    so their sign is unknowable). Deterministic: replay order, exact
    Decimal, no wall clock.
    """
    ordered = sorted(snapshots,
                     key=lambda s: (str(s.get("fetched_at") or ""),
                                    str(s.get("account_id") or "")))
    latest: dict[str, Decimal] = {}
    points: list[dict] = []
    for snap in ordered:
        acct = str(snap.get("account_id") or "")
        path = mappings.get(acct)
        if not path:
            continue
        bal = _dec(snap.get("balance"))
        if path.startswith("Liabilities:"):
            bal = -bal  # algebraic: a liability's balance is -amount owed
        latest[acct] = bal
        points.append({
            "date": str(snap.get("fetched_at") or "")[:10],
            "total": str(sum(latest.values())),
            "accounts": len(latest),
        })
    return points


# Investment kinds counted as spending when the include-investments
# toggle is on: buying funds (outflow into positions) and fees. Sells
# and distributions are inflows; contributions are savings, not
# spending (they become explicit once paystubs model withholdings).
INVESTMENT_SPENDING_KINDS = {"purchase", "expense"}


def _month_range(end_ym: str, n: int) -> list[str]:
    """The n months ending at end_ym (inclusive), oldest first."""
    y, m = int(end_ym[:4]), int(end_ym[5:7])
    out = []
    for _ in range(n):
        out.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            m, y = 12, y - 1
    return list(reversed(out))


def spending_summary(rows: list[dict], months: int = 12,
                     include_investments: bool = False) -> dict:
    """Categorized rows -> {months, categories} for the charts.

    Each category carries its total, a zero-filled monthly series over
    the window, and its complete transaction list (date, name, amount,
    account path, full category path). The window is data-driven: the
    ``months`` months ending at the newest row date, so the output is
    a pure function of the data.
    """
    # data-driven "now": the newest month among non-pending rows
    end_ym = None
    for r in rows:
        if r.get("pending") or r.get("kind") == "pending":
            continue
        d = str(r.get("date") or "")
        if len(d) >= 7:
            end_ym = d[:7] if end_ym is None else max(end_ym, d[:7])
    if end_ym is None:
        return {"months": [], "categories": []}
    window = _month_range(end_ym, months)

    buckets: dict[str, dict] = {}

    def bucket(name: str) -> dict:
        b = buckets.get(name)
        if b is None:
            b = buckets[name] = {
                "total": Decimal(0),
                "series": {ym: Decimal(0) for ym in window},
                "rows": [],
            }
        return b

    for r in rows:
        if r.get("pending") or r.get("kind") == "pending":
            continue
        d = str(r.get("date") or "")
        if len(d) < 7:
            continue
        ym = d[:7]
        amt = _dec(r.get("amount"))
        name = None
        if r.get("kind") == "expense":
            cat = str(r.get("category") or "")
            if cat.startswith("Expenses:") and amt > 0:
                # top-level segment: sub-category sources (Amazon,
                # paystub withholdings) bucket at the top and keep
                # their full path in the row detail
                name = cat.split(":", 2)[1]
        elif (include_investments and r.get("kind") == "investment"
              and r.get("inv_kind") in INVESTMENT_SPENDING_KINDS
              and amt > 0):
            name = "Investments:" + (r.get("security") or "Unknown")
        if name is None:
            continue
        b = bucket(name)
        b["total"] += amt
        if ym in b["series"]:
            b["series"][ym] += amt
        b["rows"].append({
            "date": d,
            "name": str(r.get("name") or ""),
            "amount": str(amt),
            "account_path": str(r.get("account_path") or ""),
            "category": str(r.get("category") or name),
        })

    categories = []
    for name in sorted(buckets, key=lambda n: (-buckets[n]["total"], n)):
        b = buckets[name]
        categories.append({
            "name": name,
            "total": str(b["total"]),
            "series": {ym: str(b["series"][ym]) for ym in window},
            "rows": sorted(b["rows"],
                           key=lambda r: (r["date"], r["name"]),
                           reverse=True),
        })
    return {"months": window, "categories": categories}


def portfolio_allocation(rows: list[dict]) -> list[dict]:
    """Investment rows -> per-security allocation by net invested cost.

    Only fund-level flows count: purchases (outflow-positive) and
    sales (inflow-negative) net to each security's cost basis.
    Sweeps (internal cash shuttling), contributions (cash not yet
    allocated to a fund), dividends, fees, and withdrawals are
    excluded. Exact Decimal; sorted by net cost desc, then name;
    zero-net securities dropped.
    """
    net: dict[str, Decimal] = {}
    for r in rows:
        if r.get("kind") != "investment":
            continue
        if r.get("inv_kind") not in ("purchase", "sale"):
            continue
        sec = r.get("security") or "Unknown"
        net[sec] = net.get(sec, Decimal(0)) + Decimal(str(r["amount"]))
    return [
        {"security": s, "net_cost": str(v)}
        for s, v in sorted(net.items(), key=lambda kv: (-kv[1], kv[0]))
        if v != 0
    ]
