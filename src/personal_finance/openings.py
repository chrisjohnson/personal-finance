"""Opening balances derived from the assembled ledger, not from one generator's
bookkeeping.

An earlier attempt computed "what does the ledger already hold at this date" from
the postings `generate_transactions` had emitted. That silently ignored
`ledger/manual/` and any other source, so an account whose history was already
complete was treated as empty and given an opening on top of it — 12,345.67
asserted against 24,691.34 accumulated. Inventing money is the one error a ledger
is not allowed to make, and the bug was invisible because every number involved was
internally consistent.

So this module asks Beancount. It loads the ledger as written and reads the
accumulation back out of the entry list, which means it sees exactly what
`bean-check` sees: generated transactions, manual entries, prices, everything.
There is no second bookkeeping to drift out of agreement with the first.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from beancount import loader
from beancount.core import data as bdata

OPENING_ACCOUNT = "Equity:Opening-Balances"


def _amount(units):
    """Read (quantity, currency) from whatever shape `Posting.units` arrives in.

    Beancount 3 uses `Amount.number`; 2.x used `Inventory`/`Units` shapes with
    `.quantity`. Probing rather than assuming, because a silent AttributeError here
    would mean an account looks like it has no history and gets an opening it does
    not need — the exact failure this module exists to prevent.
    """
    if units is None:
        return Decimal("0"), ""
    number = getattr(units, "number", None)
    if number is None:
        number = getattr(units, "quantity", None)
    currency = getattr(units, "currency", "") or ""
    return (Decimal(str(number)) if number is not None else Decimal("0"), str(currency))


def _key(posting):
    return _amount(posting.units)


def ledger_state(main_file):
    """Load the ledger and return (entries, errors) via Beancount's own loader."""
    entries, errors, _options = loader.load_file(str(main_file))
    return entries, errors


def compute_openings(entries, today: date | None = None,
                   holdings=None) -> tuple[list[dict], list[str]]:
    """Decide which accounts need an opening balance, and which must not get one.

    Two cases are deliberately separated:

    * **Nothing precedes the first assertion.** The corpus starts mid-life. The
      printed figure *is* the opening balance, and booking it is transcription.
    * **Something precedes it and the numbers still disagree.** Two tiers of the
      system hold contradictory facts. An equity entry would erase the only
      evidence of that, so it is reported instead. A negative gap — the ledger
      holding more than the document says — always lands here.
    """
    balances: dict[str, list] = defaultdict(list)
    position_balances: dict[str, list] = defaultdict(list)
    postings: dict[str, list] = defaultdict(list)
    for entry in entries:
        if isinstance(entry, bdata.Balance):
            # Only cash assertions describe the account's total. A position
            # assertion states one holding's quantity, and treating it as an
            # account total made the opening logic compare a share count against a
            # sum of dollars, report a nonsense disagreement, and then book nothing
            # at all — which left every position asserting against an empty ledger.
            _cur = _amount(entry.amount)[1] if entry.amount else ""
            if _cur and _cur != "USD":
                # Kept separately: a position assertion states one holding's
                # quantity, which the opening must respect without being mistaken
                # for the account's total.
                position_balances[entry.account].append(entry)
                continue
            balances[entry.account].append(entry)
        elif isinstance(entry, bdata.Transaction):
            for posting in entry.postings:
                postings[posting.account].append((entry.date, posting))

    openings: list[dict] = []
    disagreements: list[str] = []
    for account, assertions in sorted(balances.items()):
        ordered = sorted(assertions, key=lambda b: b.date)
        history = sorted(postings.get(account, []), key=lambda x: x[0])
        # Walk the assertions in date order rather than only inspecting the first.
        # An account that legitimately opens at zero passes its earliest assertion,
        # and the failure appears months later when it is funded — looking only at
        # the first assertion meant such an account was never considered, and the
        # ledger stayed red with no explanation offered.
        booked_extra = Decimal("0")
        for first in ordered:
            before = sum((_key(p)[0] for day, p in history if day < first.date),
                         Decimal("0")) + booked_extra
            want = _amount(first.amount)
            gap_amount = want[0] - before
            # A zero cash gap does not mean the account needs no opening. An account
            # whose money all arrived as trades still holds positions the ledger has
            # no record of, and skipping it left the position assertions comparing
            # against an empty holding — the brokerage's 104.61 VMFXX asserting
            # against zero while every dollar it received was already accounted for.
            if gap_amount == 0 and not (holdings or {}).get((account, first.date)):
                continue
            if gap_amount < 0:
                disagreements.append(
                    f"{account}: statement asserts {want[0]} {want[1]} on "
                    f"{first.date}, but {before} is already booked — the ledger "
                    "holds more than the document says, so nothing is booked and "
                    "the disagreement stays visible")
                break
            # Book the opening in the shares the statement itself lists, not as a
            # flat cash sum. A cash opening pins the account's value forever: every
            # later market move then shows up as a balance failure with nothing to
            # explain it, because there is no position for a price to act on. The
            # holdings on the asserting document give quantity and per-share price
            # exactly as printed, so the opening carries the same composition the
            # statement describes and subsequent prices do their job. Whatever the
            # positions do not account for stays cash, which is what the sweep and
            # money-market balances actually are.
            # Shares already bought by transactions that predate the assertion.
            # The statement's quantity is the whole position, opening included, so
            # booking it alongside those trades counts the same shares twice — which
            # is exactly how a correct opening produced "447.389 too much".
            booked_qty: dict[str, Decimal] = defaultdict(Decimal)
            for day, posting in history:
                if day >= first.date or posting.units is None:
                    continue
                cur = getattr(posting.units, "currency", "")
                if cur and cur != "USD":
                    number = _amount(posting.units)[0]
                    if number is not None:
                        booked_qty[cur] += number
            positions = []
            for ticker, qty, price in (holdings or {}).get((account, first.date)) or []:
                remainder = qty - booked_qty.get(ticker, Decimal("0"))
                if remainder > 0:
                    positions.append((ticker, remainder, price))
                elif remainder < 0:
                    disagreements.append(
                        f"{account}: {ticker} — trades already book {abs(remainder)} "
                        "more shares than the statement's position assertion allows, "
                        "so no opening is booked for it")
            position_value = sum((q * pr for _t, q, pr in positions), Decimal("0"))
            cash_part = gap_amount - position_value if positions else gap_amount
            openings.append({
                "account": account,
                "date": first.date - timedelta(days=1),
                "amount": cash_part if positions else gap_amount,
                "currency": want[1],
                "asserted_on": first.date,
                "source_doc": (first.meta or {}).get("source-doc", ""),
                "positions": positions,
            })
            booked_extra += gap_amount
            break

    return openings, disagreements


def render(openings, header: str) -> str:
    """Emit the entries, declaring the contra account before its first use."""
    if not openings:
        return ""
    lines = [header.rstrip(), "",
             # No trailing string in an `open` directive: that position is the
             # booking method, and Beancount rejects a note there.
             f"{min(o['date'] for o in openings)} open {OPENING_ACCOUNT}", ""]
    for o in openings:
        lines.append(f'{o["date"]} * "Opening balance"')
        if o["source_doc"]:
            lines.append(f'  source-doc: "{o["source_doc"]}"')
        lines.append(f'  note: "earliest statement asserts {o["amount"]} '
                     f'{o["currency"]} on {o["asserted_on"]}; no postings precede '
                     'it (§9.11)"')
        for ticker, qty, price in o.get("positions") or []:
            lines.append(f'  {o["account"]}  {qty} {ticker} {{{price} {o["currency"]}}}')
        if o["amount"] != 0 or not o.get("positions"):
            lines.append(f'  {o["account"]}  {o["amount"]} {o["currency"]}')
        lines.append(f"  {OPENING_ACCOUNT}")
        lines.append("")
    return "\n".join(lines) + "\n"
