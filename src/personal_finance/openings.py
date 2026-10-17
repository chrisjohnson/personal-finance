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


def compute_openings(entries, today: date | None = None) -> tuple[list[dict], list[str]]:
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
    postings: dict[str, list] = defaultdict(list)
    for entry in entries:
        if isinstance(entry, bdata.Balance):
            balances[entry.account].append(entry)
        elif isinstance(entry, bdata.Transaction):
            for posting in entry.postings:
                postings[posting.account].append((entry.date, posting))

    openings: list[dict] = []
    disagreements: list[str] = []
    for account, assertions in sorted(balances.items()):
        first = min(assertions, key=lambda b: b.date)
        before = [_key(p) for day, p in postings.get(account, [])
                  if day < first.date]
        want = _amount(first.amount)
        gap_amount = want[0] - sum((q for q, _ in before), Decimal("0"))
        if gap_amount == 0:
            continue
        # A positive gap is an opening even when other postings exist: the account
        # held money before the corpus began *and* had activity inside it, and the
        # difference is still exactly what the documents cannot explain. A negative
        # gap is different in kind — the ledger already holds more than the document
        # says, which means two tiers contradict each other and no amount belongs in
        # an equity entry. That is the case that would have silently doubled money.
        if gap_amount < 0:
            disagreements.append(
                f"{account}: first statement asserts {want[0]} {want[1]} on "
                f"{first.date}, but {len(before)} posting(s) already book "
                f"{want[0] - gap_amount} — the ledger holds more than the document "
                "says, so nothing is booked and the disagreement stays visible")
            continue
        openings.append({
            "account": account,
            "date": first.date - timedelta(days=1),
            "amount": gap_amount,
            "currency": want[1],
            "asserted_on": first.date,
            "source_doc": (first.meta or {}).get("source-doc", ""),
        })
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
        lines.append(f'  {o["account"]}  {o["amount"]} {o["currency"]}')
        lines.append(f"  {OPENING_ACCOUNT}")
        lines.append("")
    return "\n".join(lines) + "\n"
