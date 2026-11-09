"""Derived views: cash flow and net worth (phase 3).

Both are pure functions of the derived document and the raw log — no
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
