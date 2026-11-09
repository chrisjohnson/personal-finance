"""Render posted Plaid transactions to a self-contained .bean document.

Self-contained means: open directives for every account used, provenance on
every transaction (plaid-txn-id key, always; ^plaid- link when the id is
link-safe). The document validates with ``bean-check`` on its own.

Balance assertions are OFF by default: each generated file is a *slice* of
history (a date range or one cursor run), not the full ledger, so the
account's accumulated total here does not equal the bank's current balance.
Pass ``meta['assert_balances'] = True`` to emit them when the slice genuinely
covers the account's whole life. The bank-stated balances are always included
as a comment for manual reconciliation.

Beancount 3.x constraints honored here (validated with bean-check):
  * keys and links come BEFORE the first posting
  * link tokens allow only [A-Za-z0-9-_.] (no colons)
  * metadata form is bare ``key: "value"``
  * amounts are exact decimals (no floats)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from . import config, recipes

SIGN_NOTE = ("plaid: positive=outflow -> primary posting = -plaid_amount; "             "transfers offset to Assets:InTransit, unmatched payees to "
             "Uncategorized; opening balances derived from raw balance "
             "snapshots post to Equity:Opening-Balance")


@dataclass
class Report:
    posted: int = 0
    pending: int = 0
    accounts: list[str] = field(default_factory=list)
    one_sided_transfers: list[str] = field(default_factory=list)
    unrulled: list[str] = field(default_factory=list)
    kinds: dict[str, int] = field(default_factory=dict)
    skipped_kinds: list[str] = field(default_factory=list)  # no-post kinds, txn id (kind)
    openings: list[str] = field(default_factory=list)
    opening_warnings: list[str] = field(default_factory=list)

    def summary(self) -> str:
        parts = [f"{self.posted} posted", f"{self.pending} pending skipped"]
        if self.one_sided_transfers:
            parts.append(f"{len(self.one_sided_transfers)} one-sided transfer(s)")
        if self.unrulled:
            parts.append(f"{len(self.unrulled)} unrulled payee(s)")
        if self.skipped_kinds:
            parts.append(f"{len(self.skipped_kinds)} no-post kind(s)")
        if self.openings:
            parts.append(f"{len(self.openings)} opening balance(s)")
        if self.opening_warnings:
            parts.append(f"WARNING: {len(self.opening_warnings)} implausible opening(s)")
        return ", ".join(parts)


def _bean_str(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _money(value: Decimal) -> str:
    """Exact decimal, 2-place quantized, for a plain (unitless) posting."""
    return str(value.quantize(Decimal("0.01")))


def opening_block(entry: dict) -> list[str]:
    """Render one derived opening-balance transaction.

    ``entry`` = {path, date, amount, currency, reported, activity,
    snapshot_id}. The amount is the exact delta that makes the account's
    ledger total equal the institution-reported balance; the counterpart
    is Equity:Opening-Balance, which is what pre-window history is.
    """
    amt = Decimal(str(entry["amount"]))
    return [
        f'{entry["date"]} * "opening balance (derived) {entry["path"]}"',
        '  opening: "derived"',
        f'  balance-snapshot: "{entry["snapshot_id"]}"',
        f'  reported-balance: "{_money(Decimal(str(entry["reported"])))}"',
        f'  window-activity: "{_money(Decimal(str(entry["activity"])))}"',
        f'  {entry["path"]}  {_money(amt)} {entry["currency"]}',
        f'  Equity:Opening-Balance  {_money(-amt)} {entry["currency"]}',
        "",
    ]


def _link_safe(token: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z0-9\-_/.]+", token))


def _posting_lines(postings: list[recipes.Posting], currency: str) -> list[str]:
    lines = []
    for p in postings:
        if p.units is not None:
            lines.append(f"  {p.account}  {p.units}")
        else:
            if p.amount is None:
                raise ValueError(f"incomplete posting for {p.account}")
            lines.append(f"  {p.account}  {p.amount} {currency}")
    return lines


def _transaction_block(tx: dict, block: recipes.Block, currency: str) -> list[str]:
    txn_id = str(tx["transaction_id"])
    desc = _bean_str(tx.get("name") or tx.get("official_name") or "")
    lines = [f'{tx["date"]} * "{desc}"', f'  plaid-txn-id: "{txn_id}"']
    if _link_safe(txn_id):
        lines.append(f"  ^plaid-{txn_id}")
    lines += _posting_lines(block.postings, currency)
    lines.append("")
    return lines


def render_bean(
    transactions: list[dict],
    account_briefs: dict[str, dict],
    mappings: dict[str, str],
    rules: list[dict],
    balances: dict[str, tuple[str, object, str | None]],
    meta: dict,
) -> tuple[str, Report]:
    """Render posted (non-pending) transactions.

    balances: plaid account id -> (beancount path, balance, currency) for
    assertion lines. Returns (text, report).
    """
    blocks: list[list[str]] = []
    accounts: set[str] = set()
    intransit_net: dict[str, Decimal] = {}
    report = Report()

    for tx in transactions:
        if tx.get("pending"):
            report.pending += 1
            continue
        try:
            recipes.amount_of(tx)
        except (KeyError, InvalidOperation):
            raise ValueError(
                f"transaction {tx.get('transaction_id')}: "
                f"bad amount {tx.get('amount')!r}"
            ) from None
        acct_id = str(tx.get("account_id"))
        brief = account_briefs.get(acct_id, {})
        path = mappings.get(acct_id) or config.unmapped_path(brief.get("type"), brief.get("mask"))
        block = recipes.recipe_for(tx, path, brief.get("type"), rules)
        if block.skip:
            reason = f" ({block.skip_reason})" if block.skip_reason else ""
            report.skipped_kinds.append(
                f"{tx.get('transaction_id')} ({block.kind}{reason})"
            )
            continue
        report.posted += 1
        if block.rule is None and block.intransit is None and block.kind is None:
            report.unrulled.append(tx.get("name") or tx.get("official_name") or "?")
        if block.kind:
            report.kinds[block.kind] = report.kinds.get(block.kind, 0) + 1
        for p in block.postings:
            accounts.add(p.account)
        if block.intransit:
            # The InTransit posting is the negation of the primary, i.e.
            # +plaid_amount: out-of-checking (+500) nets against
            # into-savings (−500) to zero.
            intransit_net[block.intransit] = (
                intransit_net.get(block.intransit, Decimal(0))
                + recipes.amount_of(tx)
            )
        blocks.append(_transaction_block(tx, block, tx.get("iso_currency_code") or "USD"))

    report.one_sided_transfers = sorted(
        a for a, net in intransit_net.items() if net != 0
    )
    report.accounts = sorted(accounts)
    return assemble_bean(blocks, accounts, balances, meta, report), report


def assemble_bean(
    blocks: list[list[str]],
    accounts: set[str],
    balances: dict[str, tuple[str, object, str | None]],
    meta: dict,
    report: Report,
) -> str:
    """Assemble the .bean document from pre-built transaction blocks.

    Shared by the direct render path and the recompute pipeline so both
    produce identical file structure (header, balance comments, open
    directives, optional assertions).
    """
    # balance-comment date = the data's own max date, never the wall clock:
    # derived content must be a pure function of (raw log, config).
    bal_date = meta.get("end") or "1970-01-01"
    lines = [
        "; generated by beangulp_plaid — do not edit by hand",
        f"; source: plaid {meta['endpoint']} item={meta.get('item_id') or '?'} env={meta['env']}",
        f"; range: {meta['start']}..{meta['end']}",
        f"; request-id: {meta.get('request_id') or '?'}  "
        f"cursor: {meta.get('cursor_before') or '(first)'} -> {meta.get('cursor_after') or '(unchanged)'}",
        f"; sign-convention: {SIGN_NOTE}",
    ]
    # Bank-stated balances as a comment (for manual reconciliation). Not
    # assertions: this file is a slice, so the totals won't match.
    for acct_id, (path, balance, ccy) in sorted(balances.items()):
        if balance is None:
            continue
        try:
            value = Decimal(str(balance)).quantize(Decimal("0.01"))
        except (InvalidOperation, TypeError, ValueError):
            continue
        lines.append(f"; bank balance {bal_date}: {path} {value} {ccy or 'USD'}")
    lines.append("")
    for acct in sorted(accounts):
        lines.append(f"{meta['start']} open {acct}")
    lines.append("")
    for block in blocks:
        lines += block

    # Balance assertions: opt-in (meta['assert_balances']). Only correct when
    # the slice covers the account's whole life; on a partial slice the
    # accumulated total won't match the current balance and bean-check fails.
    if meta.get("assert_balances"):
        assert_lines = []
        for acct_id, (path, balance, ccy) in sorted(balances.items()):
            try:
                value = Decimal(str(balance)).quantize(Decimal("0.01"))
            except (InvalidOperation, TypeError, ValueError):
                continue
            assert_lines.append(f"{bal_date} balance {path} {value} {ccy or 'USD'}")
        if assert_lines:
            lines.append("; balance assertions (from /accounts/get at fetch time)")
            lines += assert_lines
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"
