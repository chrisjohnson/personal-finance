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
(fund purchases + fees, bucketed per security). It also returns the
year-over-year overlay the monthly trend draws: the same calendar month
one year earlier, present only where the data reaches back that far.

Credit card status reads each mapped ``credit``-type account from the
raw balance snapshots (current balance and the change against the
previous snapshot day) plus the payment rows already in the derived
log — what the data CAN say about payoff, without inventing a due date
the aggregators do not provide.

Spend pace answers "am I spending too much?" without asking anyone for a
budget: it projects the current partial month to a full month at the
rate so far and compares that projection against the same month last
year and the mean of the three months before it. The baselines are the
household's own history, so the signal needs no configuration to exist
(a budget input can layer on top of it later).

Completeness folds per-account per-source month coverage (live feed vs
bank-statement CSV) into a month×account status matrix with
"verified through" dates, a draining goal list, and overall progress —
how far back the double-attested record goes and where the gaps are.
"""

from __future__ import annotations

import calendar
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation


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


def partial_month(rows: list[dict]) -> dict | None:
    """Same-period comparison for the newest (partial) month.

    The newest month in the data is usually mid-month, so comparing it
    to a full previous month misleads. This returns that month's
    spending/income through day D versus the previous month's spending
    and income through the SAME day D. Pure function of the rows.
    """
    best: dict | None = None
    for r in rows:
        if r.get("pending") or r.get("kind") == "pending":
            continue
        d = str(r.get("date") or "")
        if len(d) >= 10:
            best = d if best is None else max(best, d)
    if best is None:
        return None
    y, m, day = int(best[:4]), int(best[5:7]), int(best[8:10])
    days_in_month = [31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    if m == 2 and (y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)):
        days_in_month[1] = 29
    pm, py = (m - 1, y) if m > 1 else (12, y - 1)
    spent = income = Decimal(0)
    prev_spent = prev_income = Decimal(0)
    for r in rows:
        if r.get("pending") or r.get("kind") == "pending":
            continue
        d = str(r.get("date") or "")
        if len(d) < 10:
            continue
        ry, rm, rd = int(d[:4]), int(d[5:7]), int(d[8:10])
        amt = _dec(r.get("amount"))
        is_exp = (r.get("kind") == "expense"
                  and str(r.get("category") or "").startswith("Expenses:"))
        is_inc = str(r.get("category") or "").startswith("Income:")
        if ry == y and rm == m and rd <= day:
            if is_exp:
                spent += amt
            if is_inc:
                income += amt
        elif ry == py and rm == pm and rd <= day:
            if is_exp:
                prev_spent += amt
            if is_inc:
                prev_income += amt
    return {
        "month": f"{y:04d}-{m:02d}",
        "day": day,
        "days": days_in_month[m - 1],
        "spent": str(spent),
        "income": str(income),
        "prev_spent": str(prev_spent),
        "prev_income": str(prev_income),
    }


def networth_series(snapshots: list[dict],
                    mappings: dict[str, str]) -> list[dict]:
    """All raw balance snapshots -> net-worth points over time.

    Each point is the sum of every mapped account's latest known
    balance at that moment; liability paths (``Liabilities:…``)
    subtract. Unmapped accounts are excluded (their path is unknown,
    so their sign is unknowable). Multiple syncs in one day collapse
    to the day's final total, so the series is a genuine time series
    (one point per day), not a staircase of intra-day re-syncs.
    Deterministic: replay order, exact Decimal, no wall clock.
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
    # one point per day: the last sync of the day is the day's state
    by_date: dict[str, dict] = {}
    for p in points:
        by_date[p["date"]] = p
    return [by_date[d] for d in sorted(by_date)]


# Investment kinds counted as spending when the include-investments
# toggle is on: buying funds (outflow into positions) and fees. Sells
# and distributions are inflows; contributions are savings, not
# spending (they become explicit once paystubs model withholdings).
INVESTMENT_SPENDING_KINDS = {"purchase", "expense"}


def _ym_delta(start_ym: str, end_ym: str) -> int:
    """Whole months between two YYYY-MM strings (0 if equal)."""
    (sy, sm), (ey, em) = (map(int, start_ym.split("-")),
                          map(int, end_ym.split("-")))
    return (ey - sy) * 12 + (em - sm)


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
    """Categorized rows -> {months, categories, prior_year} for the charts.

    Each category carries its total, a zero-filled monthly series over
    the window, and its complete transaction list (date, name, amount,
    account path, full category path). The window is data-driven: the
    ``months`` months ending at the newest row date, so the output is
    a pure function of the data.

    ``prior_year`` is the year-over-year overlay for the monthly trend:
    for a window month ``YYYY-MM`` it holds the expense total of the
    SAME calendar month one year earlier, and only for those months —
    ``{"2026-11": {"total": "1234.56"}}`` when Nov 2025 has rows, no key
    at all when it does not. A month with no rows is a hole in the data,
    not a $0 month (the same rule :func:`spend_pace` applies to its
    year-over-year baseline), so the caller can draw a line through the
    overlapping months and leave the rest absent rather than inventing a
    cliff. Totals are counted over ALL rows with the same bucketing
    filter the categories use — including months outside the window,
    which is the whole point: the prior year is always older than the
    window's oldest month.
    """
    # data-driven "now": the newest month among non-pending rows
    end_ym = None
    start_ym = None
    for r in rows:
        if r.get("pending") or r.get("kind") == "pending":
            continue
        d = str(r.get("date") or "")
        if len(d) >= 7:
            ym = d[:7]
            end_ym = ym if end_ym is None else max(end_ym, ym)
            start_ym = ym if start_ym is None else min(start_ym, ym)
    if end_ym is None:
        return {"months": [], "categories": [], "prior_year": {}}
    # "all" arrives as a large sentinel: the whole span the data covers —
    # never an unbounded window. Normal windows keep their requested
    # length and are zero-filled (a month with no rows is a real zero).
    if start_ym is not None and months > 900:
        months = _ym_delta(start_ym, end_ym) + 1
    window = _month_range(end_ym, months)

    buckets: dict[str, dict] = {}
    # every counted month, inside the window or not — the year-over-year
    # overlay needs last year, which by definition sits outside it
    month_totals: dict[str, Decimal] = {}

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
        month_totals[ym] = month_totals.get(ym, Decimal(0)) + amt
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
    # year-over-year overlay, in window order so the output is
    # deterministic: a window month gets an entry only when the same
    # calendar month last year actually has counted rows
    prior_year: dict[str, dict] = {}
    for ym in window:
        src = f"{int(ym[:4]) - 1:04d}-{ym[5:7]}"
        if src in month_totals:
            prior_year[ym] = {"total": str(month_totals[src])}
    return {"months": window, "categories": categories,
            "prior_year": prior_year}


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


#: What counts as a card payment. ``pipeline.categorize_all`` books an
#: inflow to a liability (negative amount) as a transfer leg, and
#: ``pair_transfers`` relabels it once its counterparty is found — so a
#: payment is a posted negative transfer on a ``Liabilities:`` path.
#: A rule-matched refund is an ``expense`` row by classification, so it
#: is excluded here by construction rather than by a name filter.
PAYMENT_KINDS = frozenset({"transfer", "transfer-paired"})


def _days_between(later: str, earlier: str) -> int | None:
    """Calendar days from ``earlier`` to ``later`` (both YYYY-MM-DD).

    None when either string is not a real date. Negative is a valid
    answer and is kept: it means the payment is dated after the
    snapshot the balance came from, which is honest, not an error.
    """
    try:
        return (date.fromisoformat(later) - date.fromisoformat(earlier)).days
    except (TypeError, ValueError):
        return None


def credit_card_status(accounts: list[dict], snapshots: list[dict],
                       rows: list[dict]) -> list[dict]:
    """Credit-type accounts -> balance, trend vs the previous snapshot
    day, days since the last posted payment, and a computed reading.

    Derived only — account type from the Plaid ``type`` field (the same
    bucketing the hero composition uses), balances from the raw
    balance-snapshot records, payments from the categorized rows. No
    new data source, no wall clock, exact Decimal, so the result stays a
    pure function of (raw log, config) like every other view here.

    For each mapped ``credit`` account:

    ``balance`` / ``as_of``
        the latest snapshot's amount owed and the day it was fetched.
        ``None`` when the account has no snapshot at all, so the UI can
        say "no balance snapshot yet" instead of showing a zero.
    ``prev`` / ``delta`` / ``reading``
        the latest snapshot on a day STRICTLY earlier than ``as_of``
        (several same-day syncs collapse to the day's last one), the
        exact signed change, and its sign as a word: ``paying_down``,
        ``growing``, ``unchanged``. All ``None`` when there is no
        earlier snapshot day — a first snapshot has no trend, and
        pretending otherwise would be a fabricated number.
    ``last_payment``
        the newest posted payment row for the account (see
        ``PAYMENT_KINDS``), with ``days_since`` measured from ``as_of``
        so the answer does not move when nobody is looking. ``None``
        when the log holds no payment.

    Sorted by balance magnitude descending, then name, then account id
    (accounts with no snapshot sort last).
    """
    snaps_by_acct: dict[str, list[dict]] = {}
    for s in snapshots or []:
        aid = str(s.get("account_id") or "")
        if aid:
            snaps_by_acct.setdefault(aid, []).append(s)

    # newest payment per account, decided on (date, row id) so the
    # answer never depends on the order the rows arrived in
    pay_by_acct: dict[str, tuple[str, str]] = {}
    for r in rows or []:
        if r.get("pending") or r.get("kind") not in PAYMENT_KINDS:
            continue
        if not str(r.get("account_path") or "").startswith("Liabilities:"):
            continue
        if _dec(r.get("amount")) >= 0:
            continue  # a charge, not a payment
        d = str(r.get("date") or "")[:10]
        if len(d) < 10:
            continue
        key = (d, str(r.get("id") or ""))
        aid = str(r.get("account_id") or "")
        cur = pay_by_acct.get(aid)
        if cur is None or key > cur:
            pay_by_acct[aid] = key

    out: list[dict] = []
    for a in accounts or []:
        if str(a.get("type") or "") != "credit" or not a.get("mapped"):
            continue
        aid = str(a.get("id") or "")
        entry = {
            "account_id": aid,
            "name": str(a.get("name") or ""),
            "institution": str(a.get("institution") or ""),
            "path": str(a.get("path") or ""),
            "balance": None,
            "as_of": None,
            "prev": None,
            "delta": None,
            "reading": None,
            "last_payment": None,
        }
        # a snapshot record with no balance carries no information — it
        # is skipped, never read as a zero the institution never reported
        ordered = sorted((s for s in snaps_by_acct.get(aid, [])
                          if s.get("balance") is not None),
                         key=lambda s: str(s.get("fetched_at") or ""))
        if ordered:
            latest = ordered[-1]
            bal = _dec(latest.get("balance"))
            as_of = str(latest.get("fetched_at") or "")[:10]
            entry["balance"] = str(bal)
            entry["as_of"] = as_of or None
            earlier = [s for s in ordered
                       if str(s.get("fetched_at") or "")[:10] < as_of]
            if earlier:
                prev = earlier[-1]
                prev_bal = _dec(prev.get("balance"))
                prev_as_of = str(prev.get("fetched_at") or "")[:10]
                delta = bal - prev_bal
                entry["prev"] = {"balance": str(prev_bal),
                                 "as_of": prev_as_of}
                entry["delta"] = str(delta)
                entry["reading"] = ("paying_down" if delta < 0
                                    else "growing" if delta > 0
                                    else "unchanged")
        pay = pay_by_acct.get(aid)
        if pay is not None:
            pdate = pay[0]
            entry["last_payment"] = {
                "date": pdate,
                "days_since": (_days_between(entry["as_of"], pdate)
                               if entry["as_of"] else None),
            }
        out.append(entry)

    def sort_key(e: dict):
        # no-snapshot accounts last, then biggest balance first
        missing = 0 if e["balance"] is not None else 1
        mag = abs(_dec(e["balance"])) if not missing else Decimal(0)
        return (missing, -mag, e["name"], e["account_id"])

    out.sort(key=sort_key)
    return out


def _days_in_month(year: int, month: int) -> int:
    """Calendar days in ``YYYY-MM``, leap years included.

    Stdlib ``calendar.monthrange`` rather than a hand-rolled table, so the
    29-Feb case is the standard library's problem and not ours.
    """
    return calendar.monthrange(year, month)[1]


#: A projection this close to the baseline is noise, not a trend: three
#: months of personal spending swings by more than ten percent on its own.
PACE_IN_LINE_PCT = Decimal(10)


def spend_pace(rows: list[dict]) -> dict | None:
    """Budget-lite "am I spending too much?" signal, from history alone.

    No budget is configured, requested, or invented. The baseline is the
    household's own past spending, so the answer is a comparison rather
    than a target. Pure function of the rows: no wall clock (the "current"
    month is the newest month in the data), exact ``Decimal`` throughout,
    byte-stable over unchanged input.

    **Projection.** The newest month is usually mid-month, so its raw
    total cannot be read against a full month. ``projected`` scales what
    has been spent through day ``D`` to the whole month at the same rate::

        projected = spent * days_in_month / day

    where ``spent`` and ``day`` come from :func:`partial_month` and
    ``days_in_month`` from :func:`_days_in_month`. It is labelled a
    projection because that is all it is: a month that front-loads its
    rent projects high, and nothing here pretends otherwise.

    **Baselines.** ``yoy`` is the same calendar month last year, when the
    data has any rows for it. ``avg3`` is the mean expense total of the
    three calendar months immediately before the current one.

    **Gap rule.** A month with no rows at all is a hole in the data, not a
    $0 month, and is excluded from the average instead of averaged as
    zero — averaged as zero it drags the baseline down, so every month
    after the hole reads as overspending. ``months`` lists the three
    calendar months considered and ``months_used`` the ones that had
    data, so what was left out stays visible; when none had data ``avg3``
    is ``None`` and no baseline is claimed at all. A month that does have
    rows totalling $0 of expenses IS a real zero and does count.

    **Comparison.** ``delta_pct`` is ``((projected - base) / base) * 100``
    computed at full precision and quantized to 0.1 (ROUND_HALF_UP) for
    display; it is ``None`` when ``base`` is 0, since there is no
    percentage of zero to report. ``direction`` reads the quantized value:
    above ``+10`` is ``'above'``, below ``-10`` is ``'below'``, anything
    inside ±10 is ``'in_line'``. A zero baseline with positive projected
    spend is ``'above'`` with no percentage; both zero is ``'in_line'``.

    Returns ``None`` when there is no dated, non-pending row to speak for
    the present — the same condition under which :func:`partial_month`
    declines — and also when the newest row carries a date that cannot be
    a real day of a real month (see the guard below). Amounts are strings,
    as in every other view here.
    """
    part = partial_month(rows)
    if part is None:
        return None
    month = str(part["month"])
    year, mon = int(month[:4]), int(month[5:7])
    day = int(part["day"])
    if not 1 <= mon <= 12 or day < 1:
        # A date like 2026-00-05 or 2026-11-00 is not a real day of a real
        # month. partial_month tolerates such a row (it only compares and
        # indexes), but this view divides by `day` and asks monthrange for
        # `mon`, so decline instead of raising: one malformed record must
        # not turn /dashboard into a 500 that the views beside it survive.
        return None
    days = _days_in_month(year, mon)
    spent = _dec(part["spent"])
    projected = spent * Decimal(days) / Decimal(day)

    cf = cashflow_by_month(rows)

    def compare(base: Decimal) -> tuple[Decimal | None, str]:
        """``(delta_pct | None, direction)`` for projected vs one baseline."""
        if base == 0:
            return (None, "in_line" if projected == 0 else "above")
        pct = ((projected - base) / base * Decimal(100)).quantize(
            Decimal("0.1"), ROUND_HALF_UP)
        direction = ("above" if pct > PACE_IN_LINE_PCT
                     else "below" if pct < -PACE_IN_LINE_PCT
                     else "in_line")
        return (pct, direction)

    # (a) the same month last year — only if the data reaches back that far
    yoy: dict | None = None
    yoy_ym = f"{year - 1:04d}-{mon:02d}"
    if yoy_ym in cf:
        pct, direction = compare(_dec(cf[yoy_ym]["expense_total"]))
        yoy = {"month": yoy_ym,
               "total": cf[yoy_ym]["expense_total"],
               "delta_pct": None if pct is None else str(pct),
               "direction": direction}

    # (b) the mean of the three calendar months before this one, over the
    # months that have data (see the gap rule in the docstring)
    avg3: dict | None = None
    prev_ym = (f"{year:04d}-{mon - 1:02d}" if mon > 1
               else f"{year - 1:04d}-12")
    window = _month_range(prev_ym, 3)
    used = [ym for ym in window if ym in cf]
    if used:
        total = sum((_dec(cf[ym]["expense_total"]) for ym in used),
                    Decimal(0))
        average = total / Decimal(len(used))
        pct, direction = compare(average)
        avg3 = {"months": window,
                "months_used": used,
                # stored quantized for display; compared at full precision
                "average": str(average.quantize(Decimal("0.01"),
                                                ROUND_HALF_UP)),
                "delta_pct": None if pct is None else str(pct),
                "direction": direction}

    return {
        "month": month,
        "day": day,
        "days": days,
        "spent": str(spent),
        "projected": str(projected.quantize(Decimal("0.01"), ROUND_HALF_UP)),
        "yoy": yoy,
        "avg3": avg3,
    }


# ---------------------------------------------------------------------------
# Completeness: how much of the household's history is covered, per source
# ---------------------------------------------------------------------------

#: Cell statuses the completeness matrix can hold. A month is one of:
#: ``verified`` (live AND statement), ``live`` (live only — the statement
#: is still owed), ``statement`` (statement only), ``gap`` (neither,
#: inside the account's own data span), ``current`` (the newest data
#: month — its statement cannot exist yet), ``none`` (outside the
#: account's span: the account had no data to cover that month).
COMPLETENESS_STATUSES = ("verified", "live", "statement", "gap",
                        "current", "none")


def _prev_month(ym: str) -> str:
    y, m = int(ym[:4]), int(ym[5:7])
    return f"{y - 1:04d}-12" if m == 1 else f"{y:04d}-{m - 1:02d}"


def _months_between(start_ym: str, end_ym: str) -> list[str]:
    """Every calendar month from start_ym to end_ym inclusive, oldest
    first (empty when start is after end)."""
    out = []
    cur = start_ym
    while cur <= end_ym:
        out.append(cur)
        y, m = int(cur[:4]), int(cur[5:7])
        cur = f"{y + 1:04d}-01" if m == 12 else f"{y:04d}-{m + 1:02d}"
    return out


def _collapse_months(months: list[str]) -> list[list[str]]:
    """Sorted month list -> [[start, end], …] runs of consecutive months.
    A lone month collapses to [m, m]."""
    runs: list[list[str]] = []
    for m in sorted(set(months)):
        if runs and runs[-1][1] == _prev_month(m):
            runs[-1][1] = m
        else:
            runs.append([m, m])
    return runs


def completeness_view(accounts: list[dict],
                      coverage: dict[str, dict[str, set]]) -> dict:
    """Accounts + per-source month coverage -> the completeness matrix.

    A pure function of (raw log, state) folded into its inputs — no wall
    clock, no writes, byte-stable over unchanged data. The "current
    month" is the newest month present in the data (the app's
    data-driven window convention), never today's date.

    ``accounts``: the account list the /accounts handler builds — dicts
    with ``id``, ``name``, ``institution``, ``type``, ``path``,
    ``mapped``. ``coverage``: ``{account_id: {'live': set(YYYY-MM),
    'csv': set(YYYY-MM)}}`` — months each source's transaction stream
    touches for that account.

    Semantics (see the DATA_SOURCES.md decisions log, 2026-11-17):

    - A month is **statement-backed** when the account's CSV date span
      covers it: a bank statement that reaches from March to September
      attests to every month between, even a month with no rows (a
      statement with no activity is still a statement). The live source
      gets no such span-fill — a month Plaid has no rows for is a month
      Plaid has not delivered, which is exactly the gap being measured.
    - **verified** = live AND statement-backed.
    - The newest data month is **current** (when the account has data
      there) and is excluded from goals and progress counts: the
      statement for a month still in progress cannot exist yet, so
      counting it would be a goal nobody can complete.
    - ``verified_through`` (per account) is the oldest month M before
      the current one such that every month from M through the month
      before the current one is verified — the start of the contiguous
      double-attested run that reaches the present, i.e. how far back
      the verified record goes. None when the month before the current
      one is not verified (the run is empty).
    - ``verified_through`` (overall) is the household-wide version of
      the same walk: the oldest M such that every account that has any
      data at all is verified for every month from M through the month
      before the current one.
    - Goals: an account's in-scope ``live`` months are a
      ``statements-needed`` goal (download those statements); its
      ``gap`` months are a ``no-data`` goal (neither source reaches
      there). Consecutive months collapse to [start, end] ranges, one
      goal per account per kind.

    Output is JSON-serializable with deterministic ordering: months
    oldest→newest, accounts in input order, goals sorted by account
    name then kind.
    """
    # normalize coverage: live months as-is; csv months span-filled.
    # Accounts are deduped by id (first occurrence wins): the same real
    # account can be listed under two items — the live one and the CSV
    # item whose statements attest it — and the heatmap shows one row.
    live_by: dict[str, set[str]] = {}
    csv_by: dict[str, set[str]] = {}
    seen_ids: set[str] = set()
    acct_rows: list[dict] = []
    for a in accounts or []:
        aid = str(a.get("id") or "")
        if aid in seen_ids:
            continue
        seen_ids.add(aid)
        acct_rows.append(a)
        cov = coverage.get(aid) or {}
        live = {str(m) for m in (cov.get("live") or set())}
        raw_csv = {str(m) for m in (cov.get("csv") or set())}
        csv = (set(_months_between(min(raw_csv), max(raw_csv)))
               if raw_csv else set())
        live_by[aid] = live
        csv_by[aid] = csv

    all_months = set()
    for aid in live_by:
        all_months |= live_by[aid] | csv_by[aid]
    # global gap-filled axis: every calendar month from the oldest to
    # the newest month the data touches (a month nobody has rows for is
    # still a month on the map — that is how a gap becomes visible)
    months = (_months_between(min(all_months), max(all_months))
              if all_months else [])
    current = months[-1] if months else None

    out_accounts: list[dict] = []
    goals: list[dict] = []
    counts = {"verified": 0, "live_only": 0, "statement_only": 0, "gap": 0}
    # per-account cell lookup for the overall pass: aid -> {month: status}
    cells_by: dict[str, dict[str, str]] = {}
    has_data: list[str] = []

    for a in acct_rows:
        aid = str(a.get("id") or "")
        live, csv = live_by[aid], csv_by[aid]
        own = live | csv
        first = min(own) if own else None
        last = max(own) if own else None
        cells: dict[str, str] = {}
        for m in months:
            if first is None or m < first or m > last:
                cells[m] = "none"
            elif m == current:
                cells[m] = "current"
            elif m in live and m in csv:
                cells[m] = "verified"
            elif m in live:
                cells[m] = "live"
            elif m in csv:
                cells[m] = "statement"
            else:
                cells[m] = "gap"
        cells_by[aid] = cells
        if own:
            has_data.append(aid)

        # verified_through: oldest M < current with M..month-before-
        # current all verified (walk back from the month before current
        # while the run holds; the last month reached is the run start)
        verified_through = None
        if first and current:
            probe = _prev_month(current)
            while probe >= first and cells.get(probe) == "verified":
                verified_through = probe
                probe = _prev_month(probe)

        in_scope = [m for m in months
                    if cells[m] in ("verified", "live", "statement", "gap")]
        verified_n = sum(1 for m in in_scope if cells[m] == "verified")
        for m in in_scope:
            s = cells[m]
            counts[{"verified": "verified", "live": "live_only",
                    "statement": "statement_only", "gap": "gap"}[s]] += 1

        # goals: in-scope live months -> statements-needed; gaps -> no-data
        for kind, status in (("statements-needed", "live"),
                             ("no-data", "gap")):
            ms = [m for m in in_scope if cells[m] == status]
            if ms:
                goals.append({
                    "account_id": aid,
                    "name": str(a.get("name") or ""),
                    "kind": kind,
                    "ranges": _collapse_months(ms),
                    "months": len(ms),
                })

        out_accounts.append({
            "id": aid,
            "name": str(a.get("name") or ""),
            "institution": str(a.get("institution") or ""),
            "type": str(a.get("type") or ""),
            "path": str(a.get("path") or ""),
            "mapped": bool(a.get("mapped")),
            "cells": cells,
            "verified_through": verified_through,
            "in_scope_months": len(in_scope),
            "verified_months": verified_n,
        })

    # overall verified_through: walk back from the month before the
    # current one while EVERY account that has any data is verified —
    # the oldest month of the household-wide contiguous run
    overall_through = None
    if has_data and current:
        probe = _prev_month(current)
        while (probe >= months[0]
               and all(cells_by[aid].get(probe) == "verified"
                       for aid in has_data)):
            overall_through = probe
            probe = _prev_month(probe)

    total = sum(counts.values())
    pct = (Decimal(counts["verified"]) * 100 / Decimal(total)
           ).quantize(Decimal("0.01")) if total else Decimal("0.00")

    goals.sort(key=lambda g: (g["name"], g["kind"]))
    return {
        "months": months,
        "current_month": current,
        "accounts": out_accounts,
        "goals": goals,
        "overall": {
            "verified_through": overall_through,
            "verified": counts["verified"],
            "live_only": counts["live_only"],
            "statement_only": counts["statement_only"],
            "gap": counts["gap"],
            "total": total,
            "pct": str(pct),
        },
    }
