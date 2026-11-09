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
    skip_reason: str | None = None     # why, for the report


def amount_of(tx: dict) -> Decimal:
    return Decimal(str(tx["amount"])).quantize(Decimal("0.01"))


def _qty(qty: object) -> str:
    """Decimal quantity without trailing zeros (10.0000 -> 10, 1.5 -> 1.5)."""
    s = format(Decimal(str(qty)).quantize(Decimal("0.0001")), "f")
    return s.rstrip("0").rstrip(".")


def _description(tx: dict) -> str:
    return " ".join(str(tx.get(k) or "") for k in ("name", "official_name", "payee")).strip()


def _amount_rule_ok(rule: dict, amount: Decimal | None) -> bool:
    """Optional amount conditions on a rule. Absent condition = no bound."""
    if amount is None:
        return True
    if (low := rule.get("amount-lte")) is not None and amount > Decimal(str(low)):
        return False
    if (high := rule.get("amount-gt")) is not None and amount <= Decimal(str(high)):
        return False
    return True


def _match_rule_full(tx: dict, rules: list[dict]) -> tuple[str, str, str] | None:
    """(rule_name, account, source) for the first rule whose conditions hold."""
    text = _description(tx)
    amount = amount_of(tx) if tx.get("amount") is not None else None
    for rule in rules:
        pattern = rule.get("match") or ""
        try:
            if re.search(pattern, text, re.IGNORECASE):
                if _amount_rule_ok(rule, amount):
                    return (rule.get("name") or pattern, rule["account"],
                            rule.get("_source") or "user")
        except re.error as e:
            raise ValueError(f"rule {rule.get('name')!r}: bad regex {pattern!r}: {e}") from None
    return None


def _match_rule(tx: dict, rules: list[dict]) -> tuple[str, str] | None:
    m = _match_rule_full(tx, rules)
    return (m[0], m[1]) if m else None


def match_payee(rules: list[dict], text: str,
                amount: str | Decimal | None = None) -> tuple[str, str] | None:
    """Public wrapper: which rule (name, account) matches this description?

    Used by the web UI's rule tester and the live preview so the UI and the
    renderer can never drift apart. ``amount`` enables the amount-bound
    conditions (e.g. gas-station under $12 -> convenience).
    """
    tx = {"name": text}
    if amount is not None:
        tx["amount"] = str(Decimal(str(amount)).quantize(Decimal("0.01")))
    return _match_rule(tx, rules)


def load_all_rules() -> list[dict]:
    """User rules (private config) first, then bundled defaults.

    First match wins, so a user rule shadows a default with the same
    pattern. Each rule is tagged ``_source`` (user|default) for the UI.
    """
    import yaml
    rules = []
    for r in config.load_rules():
        r = dict(r)
        r["_source"] = "user"
        rules.append(r)
    try:
        default_file = config.reference_file("default-categorization-rules.yaml")
        for r in yaml.safe_load(default_file.read_text()) or []:
            r = dict(r)
            r["_source"] = "default"
            rules.append(r)
    except (FileNotFoundError, yaml.YAMLError):
        pass  # defaults are an enhancement, not a dependency
    return rules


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
    # beancount 3 unquoted unit symbols must be all uppercase with no
    # hyphens (mixed case is a lexer error), but account path segments
    # allow mixed case and hyphens — the same symbol serializes two ways.
    token = symbol.upper().replace("-", "_")
    quantity = inv.get("quantity")
    price = inv.get("price")
    kind = kinds.classify(
        tx.get("type") or "", tx.get("subtype"), name=tx.get("name")
    )

    if kind.kind in kinds.NO_POST_KINDS:
        # Skipped, not guessed: the renderer reports these.
        return Block(postings=[], kind=kind.kind, skip=True)

    if kind.kind in ("sweep-in", "sweep-out"):
        # Internal movement between the account's cash and its money-market
        # position: the payload reports quantity 0, price 1, so shares
        # equal the cash amount. It nets to zero within the account and
        # must never book as a contribution, withdrawal, or income.
        amt = amount_of(tx)
        p = Decimal(str(price)) if price else Decimal(1)
        # amt is signed (outflow-positive), so q carries the direction:
        # sweep-in (+) grows the position, sweep-out (-) shrinks it.
        q = (amt / p).quantize(Decimal("0.0001"))
        primary = -amt
        pos = q
        return Block(postings=[
            Posting(account_path, primary),
            Posting(f"{account_path}:Positions:{symbol}", None,
                    units=f"{_qty(pos)} {token} @ {p:g} USD"),
        ], kind=kind.kind)

    if quantity is not None and price is not None:
        # Magnitude: institutions may send signed quantities; the KIND
        # decides the direction (purchase up, sale down), so take abs.
        q = abs(Decimal(str(quantity))).quantize(Decimal("0.0001"))

        if kind.kind in kinds.POSITION_KINDS:
            # purchase: cash out, position up. sale: cash in, position down.
            # Positions live under the account path (the documented tree:
            # positions + cash per account), so each account's total is
            # cash + positions and net worth counts it once.
            #
            # Custodians round share counts (typically 3 decimals), so
            # quantity x reported price does not always equal the cash.
            # Book the position at the effective price (cash / shares) so
            # the transaction balances exactly — the price then records the
            # true average cost, which is what beancount's cost mechanism
            # is for.
            primary = -amount_of(tx)
            pos = q if kind.kind == "purchase" else -q
            eff = ((abs(primary) / q).quantize(Decimal("0.0001"))
                   if q else Decimal(str(price)))
            return Block(postings=[
                Posting(account_path, primary),
                Posting(f"{account_path}:Positions:{symbol}", None,
                        units=f"{_qty(pos)} {token} @ {_qty(eff)} USD"),
            ], kind=kind.kind)

        if kind.kind == "income-dividend" and kind.reinvested:
            # Dividend reinvestment: no cash moves; the position grows and
            # the income leg is the value of the shares received. Same
            # effective-price treatment as purchases so it balances.
            if q == 0:
                # The dividend amount is known but the share quantity is
                # missing from the payload, so the position leg cannot be
                # booked. Skip, not guess — the report carries the reason.
                return Block(postings=[], kind=kind.kind, skip=True,
                             skip_reason="reinvestment without share quantity")
            value = (q * Decimal(str(price))).quantize(Decimal("0.01"))
            eff = ((value / q).quantize(Decimal("0.0001"))
                   if q else Decimal(str(price)))
            return Block(postings=[
                Posting(f"{account_path}:Positions:{symbol}", None,
                        units=f"{_qty(q)} {token} @ {_qty(eff)} USD"),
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
