"""Beangulp-style recipes: one transaction -> two postings.

This is the beangulp model — a transaction is passed to a recipe that decides
the postings — with the *rules* kept as private data (``config/rules.json``,
gitignored, because payee names are relationship-revealing) and the *engine*
as public code. First matching rule wins; no match falls back to a visible,
type-aware default that never estimates a category silently:

  Assets (depository/investment):
      inflow  -> Income:Uncategorized
      outflow -> Expenses:Uncategorized
  Liabilities (credit/loan):
      debt down (payment)   -> Assets:Clearing:Plaid   (cash side unknown)
      debt up (accrual)     -> Expenses:Interest

Sign convention: Plaid reports positive = outflow from the owner's pocket.
The posting to the primary account (asset OR liability) is the negation:
``-plaid_amount``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

from . import config, kinds, transfers


@dataclass(frozen=True)
class Posting:
    account: str
    amount: Decimal | None = None      # None for position postings
    units: str | None = None           # e.g. "15 VTI @ 182.40 USD"


@dataclass(frozen=True)
class Block:
    """One rendered transaction: its postings plus how they were decided."""
    postings: list[Posting]
    rule: str | None = None            # matched recipe name, if any
    kind: str | None = None            # investment kind, if classified
    intransit: str | None = None       # InTransit account, for transfers
    skip: bool = False                 # no-post kind: drop and report


def amount_of(tx: dict) -> Decimal:
    return Decimal(str(tx["amount"])).quantize(Decimal("0.01"))


def _qty(qty: object) -> str:
    """Decimal quantity without trailing zeros (10.0000 -> 10, 1.5 -> 1.5)."""
    s = format(Decimal(str(qty)).quantize(Decimal("0.0001")), "f")
    return s.rstrip("0").rstrip(".")


def _description(tx: dict) -> str:
    return " ".join(str(tx.get(k) or "") for k in ("name", "official_name", "payee")).strip()


def _match_rule(tx: dict, rules: list[dict]) -> tuple[str, str] | None:
    text = _description(tx)
    for rule in rules:
        pattern = rule.get("match") or ""
        try:
            if re.search(pattern, text, re.IGNORECASE):
                return rule.get("name") or pattern, rule["account"]
        except re.error as e:
            raise ValueError(f"rule {rule.get('name')!r}: bad regex {pattern!r}: {e}") from None
    return None


def match_payee(rules: list[dict], text: str) -> tuple[str, str] | None:
    """Public wrapper: which rule (name, account) matches this description?

    Used by the web UI's rule tester so the UI and the renderer can never
    drift apart.
    """
    return _match_rule({"name": text}, rules)


def recipe_depository(tx: dict, account_path: str, rules: list[dict]) -> Block:
    """Bank / credit / loan rows (the common case)."""
    primary = -amount_of(tx)

    if transfers.is_transfer(tx):
        offset = transfers.intransit_account(tx)
        return Block(postings=[
            Posting(account_path, primary),
            Posting(offset, -primary),
        ], intransit=offset)

    matched = _match_rule(tx, rules)
    if matched:
        rule_name, offset = matched
    elif account_path.startswith("Liabilities:"):
        rule_name, offset = None, (
            "Assets:Clearing:Plaid" if primary > 0 else "Expenses:Interest"
        )
    else:
        rule_name, offset = None, (
            "Income:Uncategorized" if primary > 0 else "Expenses:Uncategorized"
        )
    return Block(postings=[
        Posting(account_path, primary),
        Posting(offset, -primary),
    ], rule=rule_name)


def recipe_investment(tx: dict, account_path: str, rules: list[dict]) -> Block:
    """Investment-account rows, classified by the reference kind map."""
    inv = (tx.get("investments") or [{}])[0]
    symbol = str(inv.get("symbol") or "UNKNOWN")
    quantity = inv.get("quantity")
    price = inv.get("price")
    kind = kinds.classify(
        tx.get("type") or "", tx.get("subtype"), name=tx.get("name")
    )

    if kind.kind in kinds.NO_POST_KINDS:
        # Skipped, not guessed: the renderer reports these.
        return Block(postings=[], kind=kind.kind, skip=True)

    if quantity is not None and price is not None:
        q = Decimal(str(quantity)).quantize(Decimal("0.0001"))

        if kind.kind in kinds.POSITION_KINDS:
            # purchase: cash out, position up. sale: cash in, position down.
            primary = -amount_of(tx)
            pos = q if kind.kind == "purchase" else -q
            return Block(postings=[
                Posting(account_path, primary),
                Posting(f"Assets:Investments:Positions:{symbol}", None,
                        units=f"{_qty(pos)} {symbol} @ {price:g} USD"),
            ], kind=kind.kind)

        if kind.kind == "income-dividend" and kind.reinvested:
            # Dividend reinvestment: no cash moves; the position grows and
            # the income leg is the value of the shares received.
            value = (q * Decimal(str(price))).quantize(Decimal("0.01"))
            return Block(postings=[
                Posting(f"Assets:Investments:Positions:{symbol}", None,
                        units=f"{_qty(q)} {symbol} @ {price:g} USD"),
                Posting("Income:Investments:Dividends", -value),
            ], kind=kind.kind)

    primary = -amount_of(tx)
    offset = kinds.KIND_OFFSETS.get(kind.kind)
    if offset is None:
        raise ValueError(
            f"investment transaction {tx.get('transaction_id')}: "
            f"no posting rule for kind {kind.kind!r}"
        )
    return Block(postings=[
        Posting(account_path, primary),
        Posting(offset, -primary),
    ], kind=kind.kind)


def recipe_for(tx: dict, account_path: str, account_type: str | None,
               rules: list[dict]) -> Block:
    """Dispatch: investment accounts classify; everything else uses the
    depository recipe."""
    if account_type == "investment":
        return recipe_investment(tx, account_path, rules)
    return recipe_depository(tx, account_path, rules)
