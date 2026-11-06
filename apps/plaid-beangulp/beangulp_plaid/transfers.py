"""Transfer detection.

A transfer between the owner's own accounts shows up once per account, in
each account's fetch. Plaid tags those rows ``transaction_type: "TRANSFER"``
and, when both sides carry a wire reference, puts the same
``payment_reference_number`` on both — that shared reference is what lets us
match the two sides without guessing.

Posting rule: the offset is ``Assets:InTransit:<ref>`` (or
``Assets:InTransit:Unmatched`` when no reference is present). When both
sides of a reference are in the ledger, the InTransit account nets to zero —
the "transfers net to zero" invariant. A side whose partner never arrives
leaves a non-zero InTransit balance, which the nightly check reports.
"""

from __future__ import annotations

INTRANSIT = "Assets:InTransit"
UNMATCHED = f"{INTRANSIT}:Unmatched"


def is_transfer(tx: dict) -> bool:
    return tx.get("transaction_type") == "TRANSFER"


def transfer_ref(tx: dict) -> str | None:
    """The wire reference for a transfer row, if Plaid provided one."""
    if not is_transfer(tx):
        return None
    for payment in tx.get("payments") or []:
        ref = payment.get("payment_reference_number")
        if ref:
            return str(ref)
    return None


def intransit_account(tx: dict) -> str:
    ref = transfer_ref(tx)
    if ref:
        # Reference numbers may contain characters that are unsafe in a
        # beancount account path; sanitize to the beancount-3 segment
        # charset ([A-Za-z0-9-], uppercase-leading) conservatively.
        safe = "".join(c if (c.isalnum() or c == "-") else "-" for c in ref)
        safe = safe.strip("-")
        if safe:
            safe = safe[:1].upper() + safe[1:]
        else:
            safe = "Ref"
        return f"{INTRANSIT}:{safe}"
    return UNMATCHED
