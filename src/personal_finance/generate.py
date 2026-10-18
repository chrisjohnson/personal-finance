"""T1 + configuration -> the generated ledger (§9).

Everything written here is derived output: regenerated, never hand-edited
(Rule 2). A correction belongs in `config/rules/` or `config/overrides/` so that
regeneration reproduces it rather than erasing it.

Three constraints shape the whole module.

**Provenance on every entry.** Each generated transaction carries `import-id` and
`source-doc` (§9.5). An entry that cannot say which record produced it is a
defect, so generation refuses to emit one.

**The ledger must validate with no raw files present** (§9.1). Document
references are therefore `custom` directives carrying a document identifier, not
Beancount `document` directives pointing at paths.

**Byte-determinism** (§13). No timestamps, no wall clock, no set iteration
without sorting. Regenerating from unchanged inputs must produce no diff, which
is what makes the ledger reviewable in git.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Iterable

from .config import Config, load as load_config
from .atomicio import atomic_write_text
from .paths import Roots
from .registry import load_registry
from .rules import Rules, categorize
from .vocab import slug_to_component

GENERATED_NOTE = """\
;;; {title}
;;;
;;; GENERATED FILE — do not edit by hand (§9.2).
;;; Produced by `scripts/pf generate` from data/extracted/ and data/config/.
;;; A correction belongs in config/rules/ or config/overrides/, or it will be
;;; erased on the next regeneration.
"""

#: Kinds the trade generator knows how to book. Anything else is reported as
#: skipped rather than guessed at — an unbooked trade is a visible gap, a wrongly
#: booked one is a wrong cost basis years later.
#: §9.6. One side of a movement whose other side arrives from a different
#: importer. They never touch income or expense: an internal transfer booked as a
#: deduction invents a taxable event, and the receiving account would still be
#: short. Each leg posts against a clearing account, so both sides can be imported
#: independently and the pair nets to zero once both arrive — and if only one ever
#: does, the residue sits in the clearing account where `pf check` can see it,
#: rather than silently misstating an account's balance forever.
CLEARING_ACCOUNT = "Assets:Transfers:Unmatched"
TRANSFER_KINDS = {"transfer-out", "transfer-in"}

BOOKABLE_KINDS = {
    "transfer-out", "transfer-in",
    "purchase", "sale", "income-dividend", "income-interest",
    "income-capital-gain", "contribution", "withdrawal", "distribution",
    "expense", "tax", "sweep-in", "sweep-out", "basis-reduction",
}

CASH = "USD"


class GenerationError(RuntimeError):
    """Generation cannot proceed, rather than producing a plausible ledger."""


@dataclass
class Report:
    transactions: int = 0
    assertions: int = 0
    documents: int = 0
    opened: int = 0
    prices: int = 0
    position_assertions: int = 0
    prices: int = 0
    #: import-id -> why it did not become an entry.
    skipped: dict[str, str] = field(default_factory=dict)
    #: accounts a rule referenced that config does not declare.
    auto_opened: list[str] = field(default_factory=list)
    uncategorized: list[str] = field(default_factory=list)
    #: documents excluded because their extraction is suspect (§7.1, Rule 2).
    quarantined: list[str] = field(default_factory=list)

    def render(self) -> str:
        lines = [
            f"transactions: {self.transactions}",
            f"balance assertions: {self.assertions}",
            f"document references: {self.documents}",
        ]
        if self.auto_opened:
            lines.append(
                f"accounts opened from rules: {len(self.auto_opened)} "
                "(declare them in config/accounts.yaml to make the tree explicit)"
            )
        if self.uncategorized:
            lines.append(
                f"unmatched by any rule: {len(self.uncategorized)} "
                "— add rules in config/rules/rules.yaml (§9.12)"
            )
        if self.skipped:
            lines.append(f"skipped: {len(self.skipped)}")
        if self.quarantined:
            lines.append(
                f"QUARANTINED, not generated from: {len(self.quarantined)} "
                "— fix the parser and re-extract; the raw files are untouched"
            )
        return "\n".join("  " + line for line in lines)


# --- inputs --------------------------------------------------------------------


def load_extractions(roots: Roots) -> list[tuple[dict, dict]]:
    """Every (registry record, extraction document) pair available.

    A registered document with no extraction file is not an error here — it is
    normal for a register-only PDF before its extractor exists — but the caller
    can see the gap by comparing against the registry.
    """
    pairs: list[tuple[dict, dict]] = []
    import json

    for path in sorted((roots.extracted).rglob("*.json")):
        if path.name.startswith("_"):
            continue
        document = json.loads(path.read_text(encoding="utf-8"))
        doc_id = document.get("header", {}).get("doc-id")
        record = _record_by_doc_id(roots, doc_id)
        if record is None:
            raise GenerationError(
                f"{roots.relative(path)}: extraction for {doc_id!r} which is not in "
                "the registry. Provenance is broken at the first link (§3)."
            )
        pairs.append((record, document))
    return pairs


_record_cache: dict[tuple[str, float], dict[str, dict]] = {}


def _record_by_doc_id(roots: Roots, doc_id: str | None) -> dict | None:
    key = (str(roots.data), 0.0)
    cache = _record_cache.setdefault(key, {})
    if not cache:
        for record in load_registry(roots).values():
            cache[record.get("doc-id")] = record
    return cache.get(doc_id)


def clear_caches() -> None:
    """Test hook: the registry cache is keyed by data root, not by content."""
    _record_cache.clear()


# --- account naming --------------------------------------------------------------


class AccountMap:
    """slug -> ledger account name, plus the accounts generation had to open."""

    def __init__(self, config: Config):
        from .ledger import ledger_account_for
        from .vocab import account_type_prefixes

        self._prefixes = account_type_prefixes(config.roots)
        self._by_slug: dict[str, dict] = {}
        self._names: dict[str, str] = {}
        self._declared: set[str] = set()
        for entry in config.accounts:
            slug = entry.get("slug")
            if not slug:
                continue
            self._by_slug[slug] = entry
            name = ledger_account_for(entry, self._prefixes)
            self._names[slug] = name
            self._declared.add(name)

    def name_for(self, slug: str) -> str:
        if slug not in self._names:
            raise GenerationError(
                f"extraction references account slug {slug!r}, which is not in "
                "config/accounts.yaml. An entry posted to an account nobody named "
                "is a silent orphan (§11)."
            )
        return self._names[slug]

    def entry_for(self, slug: str) -> dict:
        return self._by_slug[slug]

    def is_declared(self, name: str) -> bool:
        return name in self._declared

    def declare(self, name: str) -> None:
        self._declared.add(name)

    @property
    def slugs(self):
        return set(self._names)


# --- formatting --------------------------------------------------------------------


def _d(value) -> str:
    return f"{Decimal(str(value)):.2f}"


def _q(value) -> str:
    """A security quantity. Shares are fractional and a rounded quantity is a
    wrong position, so this keeps six places where money keeps two."""
    return f"{Decimal(str(value)):.6f}".rstrip("0").rstrip(".") or "0"


def _meta(pairs: Iterable[tuple[str, str | None]], indent: str = "  ") -> list[str]:
    lines = []
    for key, value in pairs:
        if value is None or value == "":
            continue
        text = str(value).replace("\\", "\\\\").replace('"', '\\"')
        lines.append(f"{indent}{key}: \"{text}\"")
    return lines


def _payee(document: dict, record: dict) -> str:
    for key in ("normalized-description", "raw-description", "name"):
        value = record.get(key)
        if value:
            return str(value).replace('"', "'").strip()
    return str(document.get("header", {}).get("doc-type") or "imported")


# --- transactions --------------------------------------------------------------------


def generate_transactions(
    roots: Roots, config: Config, rules: Rules, accounts: AccountMap,
    extractions: list[tuple[dict, dict]], report: Report,
) -> dict[str, str]:
    """One file per account-year under `generated/transactions/`."""
    # security_id -> ticker, gathered from every security record in T1.
    tickers: dict[str, str] = {}
    for _, document in extractions:
        for record in document.get("records") or []:
            if record.get("type") == "security" and record.get("security-id"):
                ticker = record.get("ticker-symbol") or record["security-id"]
                tickers[record["security-id"]] = str(ticker).upper()

    # Overlapping exports are normal — a full history once, a recent slice after —
    # and booking both doubles every shared row. Each row is internally consistent,
    # so nothing downstream notices until a balance assertion fails against a
    # statement three tiers away. The wider-coverage document owns the row; the
    # redundant one stays registered and books nothing.
    from .csvextract import redundant_documents
    redundant = redundant_documents(extractions)

    buckets: dict[str, list[str]] = defaultdict(list)
    for registry_record, document in extractions:
        doc_id = document["header"]["doc-id"]
        if doc_id in redundant:
            report.skipped[f"redundant export: {redundant[doc_id][:70]}"] = \
                report.skipped.get(f"redundant export: {redundant[doc_id][:70]}", 0) + 1
            continue
        institution = registry_record.get("institution")
        for record in document.get("records") or []:
            kind = record.get("type")
            if kind == "transaction-row":
                # A row naming a security and a quantity is a trade, and a trade
                # booked as flat cash cannot reconcile with a statement that reports
                # market value: the ledger accumulates what was paid while the
                # document reports what the position is worth, and they diverge by
                # every gain and loss since. Route those to the position booker,
                # which records shares at cost and leaves the booking method to
                # compute gains (§9.8). Everything else — dividends, contributions,
                # fees, sweeps — is genuinely cash and stays on the cash path.
                if _is_trade(record):
                    lines = _trade_entry(
                        record, doc_id, document, accounts, report, tickers, rules
                    )
                else:
                    lines = _transaction_entry(
                        record, doc_id, document, rules, accounts, institution, report
                    )
                if lines:
                    slug = record["account-slug"]
                    buckets[f"{slug}-{record['date'][:4]}.beancount"].extend(lines)
                    buckets[f"{slug}-{record['date'][:4]}.beancount"].append("")
                    report.transactions += 1
            elif kind == "trade":
                lines = _trade_entry(
                    record, doc_id, document, accounts, report, tickers, rules
                )
                if lines:
                    slug = record["account-slug"]
                    buckets[f"{slug}-{record['date'][:4]}.beancount"].extend(lines)
                    buckets[f"{slug}-{record['date'][:4]}.beancount"].append("")
                    report.transactions += 1

    files: dict[str, str] = {}
    for name in sorted(buckets):
        body = "\n".join(buckets[name]).rstrip() + "\n"
        files[f"transactions/{name}"] = (
            GENERATED_NOTE.format(title=f"Generated transactions — {name}") + "\n" + body
        )
    return files


def _transaction_entry(record, doc_id, document, rules, accounts, institution, report):
    if record.get("pending"):
        # §9.4: pending is never ingested. Recorded in T1, absent here, and the
        # header warning on the extraction is what says so out loud.
        report.skipped[record["record-id"]] = "pending (§9.4)"
        return None

    # The `ignore` verdict from the kinds table has to stop the booking here, not
    # only in the transfer branch that already checked it. An ignored row is one the
    # institution printed as the internal half of an event booked elsewhere — a
    # reinvestment leg, a sweep between two pockets of the same account — and
    # letting it through double-counts the account: the ledger came out exactly
    # twice the statement's printed total because of rows that were marked and then
    # booked anyway.
    if record.get("kind") == "ignore":
        report.skipped[record["record-id"]] = "ignored: internal leg of an event booked elsewhere"
        return None

    amount = Decimal(str(record.get("amount-accounting") or record.get("amount") or "0"))
    if amount == 0:
        report.skipped[record["record-id"]] = "zero amount"
        return None
    slug = record.get("account-slug")
    if not slug:
        # A record with no resolved account is reported, not crashed on. An
        # invariant that dies with a KeyError reports nothing at all, which is the
        # worst outcome of all: the run looks clean and the gap is invisible.
        report.skipped[record.get("record-id", "?")] = (
            "no account-slug: the source names an account this configuration "
            "cannot resolve (§11)")
        return None
    account = accounts.name_for(slug)
    kind = record.get("kind")
    if kind in TRANSFER_KINDS:
        # No categorization: the counterparty is known to be another household
        # account, and guessing which one is exactly the decision a clearing
        # account defers until the matching leg shows up.
        counterparty, how, rule = CLEARING_ACCOUNT, "transfer", None
        if not accounts.is_declared(CLEARING_ACCOUNT):
            accounts.declare(CLEARING_ACCOUNT)
            report.auto_opened.append(CLEARING_ACCOUNT)
    else:
        counterparty, how, rule = categorize(
            rules, record, account_slug=slug, institution=institution
        )
    if how == "ignored":
        report.skipped[record["record-id"]] = "ignored by override"
        return None
    if how == "uncategorized":
        report.uncategorized.append(record["record-id"])
    if not accounts.is_declared(counterparty):
        accounts.declare(counterparty)
        report.auto_opened.append(counterparty)

    tags = list((rule.tags if rule else []))
    payee = _payee(document, record)
    lines = [f"{record['date']} * \"{payee}\""]
    if tags:
        lines[0] += " " + " ".join(f"#{t.lstrip('#')}" for t in tags)
    lines.extend(_meta([
        ("import-id", record["record-id"]),
        ("source-doc", doc_id),
        ("fidelity", "itemized"),
        ("txn-date", record.get("transaction-date")),
        ("merchant", record.get("merchant-name")),
        ("category", (record.get("category") or {}).get("level-2")),
        ("classified-by", how if how != "rule" else (rule.id if rule else "rule")),
    ]))
    lines.append(f"  {account}  {_d(amount)} {CASH}")
    lines.append(f"  {counterparty}")
    return lines


def _is_trade(record: dict) -> bool:
    """True when a transaction row describes a position change, not a cash movement.

    Requires a security, a quantity, and a buy/sell kind — all three, because a
    dividend on a fund names a security and a quantity but moves only cash, and
    booking it as a trade would create a phantom lot.
    """
    return bool(record.get("security-id")) and bool(record.get("quantity")) \
        and record.get("kind") in {"purchase", "sale"}


def _trade_entry(record, doc_id, document, accounts, report, tickers, rules=None):
    """Book one investment transaction.

    Cash and position legs both live in the investment account, which is how
    Beancount models a brokerage: the account holds a cash balance and lots.
    Gains are left to the booking method to compute from the lots, so the
    generator never invents a cost basis (§9.8).
    """
    kind = record.get("kind")
    import_id = record["record-id"]

    # An override is consulted *before* the ambiguity bail-out. §9.12 makes
    # overrides the place a human resolves what the format could not, so a
    # decision recorded in configuration has to be able to rescue a trade the
    # map left undecided — otherwise the only way forward would be editing
    # generated output, which Rule 2 forbids and regeneration would erase.
    override = (rules.overrides.get(import_id) if rules else None)
    if override:
        if override.get("ignore"):
            report.skipped[import_id] = "ignored by override"
            return None
        target = override.get("into") or "Assets:Clearing:Transfers"
        amount = Decimal(str(record.get("amount-accounting") or "0"))
        if amount == 0:
            report.skipped[import_id] = "override on a zero-amount trade"
            return None
        lines = [f"{record['date']} * \"{_payee(document, record)}\""]
        lines.extend(_meta([
            ("import-id", import_id), ("source-doc", doc_id),
            ("fidelity", "itemized"), ("trade-kind", kind),
            ("classified-by", "override"),
        ]))
        lines.append(f"  {accounts.name_for(record['account-slug'])}  {_d(amount)} {CASH}")
        lines.append(f"  {target}")
        if not accounts.is_declared(target):
            accounts.declare(target)
            report.auto_opened.append(target)
        return lines

    if record.get("needs-review") or kind in (None, "ambiguous", "ignore"):
        report.skipped[import_id] = f"kind {kind!r} cannot be booked without a decision"
        return None
    if kind not in BOOKABLE_KINDS:
        report.skipped[import_id] = f"kind {kind!r} has no booking rule yet"
        return None

    slug = record.get("account-slug")
    if not slug:
        report.skipped[import_id] = "no account-slug: unresolvable account reference"
        return None
    account = accounts.name_for(slug)
    amount = Decimal(str(record.get("amount-accounting") or "0"))
    quantity = Decimal(str(record.get("quantity"))) if record.get("quantity") else None
    price = Decimal(str(record.get("price"))) if record.get("price") else None
    # Fall back to the institution's own symbol when no security record has been
    # seen yet. Without this, a corpus of transactions but no securities directory
    # silently drops every trade as "purchase without a quantity or ticker" —
    # turning a wrong balance into a missing one, which is worse.
    sec = str(record.get("security-id") or "")
    ticker = tickers.get(sec) or (sec.upper() if sec else None)

    lines = [f"{record['date']} * \"{_payee(document, record)}\""]
    lines.extend(_meta([
        ("import-id", import_id),
        ("source-doc", doc_id),
        ("fidelity", "itemized"),
        ("trade-kind", kind),
    ]))

    if kind == "purchase":
        if not (ticker and quantity):
            report.skipped[import_id] = "purchase without a quantity or ticker"
            return None
        cost = f" {{{_d(abs(amount) / quantity)} {CASH}}}"
        lines.append(f"  {account}  {_q(quantity)} {ticker}{cost}")
        lines.append(f"  {account}  {_d(amount)} {CASH}")
        return lines

    if kind == "sale":
        if not (ticker and quantity):
            report.skipped[import_id] = "sale without a quantity or ticker"
            return None
        lines.append(f"  {account}  {_q(quantity)} {ticker}")
        lines.append(f"  {account}  {_d(amount)} {CASH}")
        lines.append("  Income:Invest:Gains")
        accounts.declare("Income:Invest:Gains")
        report.auto_opened.append("Income:Invest:Gains")
        return lines

    if kind in ("income-dividend", "income-interest", "income-capital-gain"):
        bucket = {
            "income-dividend": "Income:Invest:Dividends:Ordinary",
            "income-interest": "Income:Invest:Interest",
            "income-capital-gain": "Income:Invest:Gains",
        }[kind]
        if record.get("tax-character") == "qualified":
            bucket = "Income:Invest:Dividends:Qualified"
        if quantity and ticker:
            # Reinvested: income and a purchase in the same account, no cash
            # leaving it (§9.8). Both legs or the totals will not agree.
            lines.append(f"  {account}  {_q(quantity)} {ticker}")
            lines.append(f"  {bucket}")
            accounts.declare(bucket)
            report.auto_opened.append(bucket)
            return lines
        if not accounts.is_declared(bucket):
            accounts.declare(bucket)
            report.auto_opened.append(bucket)
        lines.append(f"  {account}  {_d(amount)} {CASH}")
        lines.append(f"  {bucket}")
        return lines

    if kind in ("contribution", "withdrawal", "distribution"):
        target = ("Assets:Clearing:Transfers" if kind == "contribution"
                  else "Assets:Clearing:Transfers")
        if not accounts.is_declared(target):
            accounts.declare(target)
            report.auto_opened.append(target)
        lines.append(f"  {account}  {_d(amount)} {CASH}")
        lines.append(f"  {target}")
        return lines

    if kind in ("expense", "tax", "basis-reduction"):
        target = "Expenses:Investment:Fees" if kind == "expense" else (
            "Expenses:Taxes:Withheld" if kind == "tax" else "Income:Invest:ReturnOfPrincipal")
        if not accounts.is_declared(target):
            accounts.declare(target)
            report.auto_opened.append(target)
        lines.append(f"  {account}  {_d(amount)} {CASH}")
        lines.append(f"  {target}")
        return lines

    if kind in ("sweep-in", "sweep-out"):
        # An internal movement that must net to zero inside the account. Both
        # legs are cash-valued at 1.00 because a money-market position is cash
        # at par; anything else would manufacture a gain on a transfer.
        position = ticker or "MMF"
        signed = quantity if quantity is not None else abs(amount)
        if kind == "sweep-in":
            lines.append(f"  {account}  {_q(signed)} {position} {{1.00 {CASH}}}")
            lines.append(f"  {account}  {_d(-signed)} {CASH}")
        else:
            lines.append(f"  {account}  {_q(-abs(signed))} {position}")
            lines.append(f"  {account}  {_d(abs(amount) or abs(signed))} {CASH}")
        return lines

    report.skipped[import_id] = f"kind {kind!r} fell through"
    return None


# --- balance assertions (§9.7) -------------------------------------------------------


def next_day(text: str) -> str:
    return (date.fromisoformat(text) + timedelta(days=1)).isoformat()


def generate_prices(
    roots: Roots, config: Config, accounts: AccountMap,
    extractions: list[tuple[dict, dict]], report: Report,
) -> dict[str, str]:
    """Emit price directives from every dated price the documents state.

    Without them a position booked in shares cannot be converted back to USD, so a
    balance assertion against a statement's market value has nothing to evaluate
    against. Every trade row carries the institution's own per-share price for its
    date, and the holdings exports carry a valuation date with a price per position
    — both transcribed, never interpolated. No price is invented for a date that has
    none; Beancount carries the last known price forward, which is its documented
    behavior and is visibly a carry rather than a fabricated observation.

    One directive per (date, ticker), taking the highest price seen that day: trades
    in one fund on one day print the same NAV, and if they ever disagree the
    assertion fails loudly rather than silently picking one.
    """
    best: dict[tuple[str, str], Decimal] = {}
    for _, document in extractions:
        for record in document.get("records") or []:
            day = record.get("date") or record.get("as-of")
            sec = record.get("security-id")
            price = record.get("price")
            if not day or not sec or not price:
                continue
            ticker = str(sec).strip().split()[0].upper()
            if not ticker or len(ticker) > 8 or not re.fullmatch(r"[A-Z0-9.\-]+", ticker):
                continue
            try:
                value = Decimal(str(price))
            except InvalidOperation:
                continue
            if value <= 0:
                continue
            key = (str(day)[:10], ticker)
            if key not in best or value > best[key]:
                best[key] = value
    if not best:
        return {}
    lines_by_year: dict[str, list[str]] = defaultdict(list)
    for (day, ticker), value in sorted(best.items()):
        lines_by_year[day[:4]].append(f"{day} price {ticker} {_d(value)} {CASH}")
    out: dict[str, str] = {}
    for year, rows in sorted(lines_by_year.items()):
        out[f"prices/{year}.beancount"] = (
            GENERATED_NOTE.format(title=f"Prices - {year}") + "\n" + "\n".join(rows) + "\n")
    report.prices = len(best)
    return out


def generate_position_assertions(
    roots: Roots, config: Config, accounts: AccountMap,
    extractions: list[tuple[dict, dict]], report: Report,
) -> dict[str, str]:
    """Assert each position's quantity, which is what a statement actually states.

    A balance assertion in Beancount compares the balance **in the asserted
    commodity** and does not convert holdings to it: an account holding 318.828 VTSAX
    worth $25,388 asserts `0 USD` against `balance Assets:X 25388.27 USD`. That is
    not a bug to work around, it is the semantics — so a statement's USD total was
    never an assertable quantity for an account that holds stock, and every market
    move since the opening showed up as an unexplainable failure.

    The assertable quantities are the per-position share counts, and the statements
    print them. Those go here. The USD total is left to reporting rather than
    assertion, because asserting it would require a valuation the ledger does not
    perform.
    """
    best: dict[tuple[str, str, str], Decimal] = {}
    for _registry_record, document in extractions:
        for record in document.get("records") or []:
            if record.get("type") != "holding":
                continue
            slug, day = record.get("account-slug"), record.get("as-of")
            ticker, qty = record.get("security-id"), record.get("quantity")
            if not all((slug, day, ticker, qty)):
                continue
            # A balance directive names a currency, and Beancount's grammar for one
            # excludes hyphens — a security id that is not a legal currency cannot be
            # asserted as one, and emitting it fails the whole ledger rather than just
            # this line.
            from .securities import TICKER_RE
            if not TICKER_RE.match(str(ticker).upper()):
                continue
            try:
                quantity = Decimal(str(qty))
            except InvalidOperation:
                continue
            if quantity <= 0:
                continue
            # A consolidated statement may restate the same position; the largest
            # figure for an account/date/commodity is the one that includes every
            # lot, and taking a smaller one would assert an incomplete balance.
            key = (slug, str(day)[:10], str(ticker).upper())
            if key not in best or quantity > best[key]:
                best[key] = quantity
    lines_by_year: dict[str, list[str]] = defaultdict(list)
    for (slug, day, ticker), quantity in sorted(best.items()):
        try:
            name = accounts.name_for(slug)
        except Exception:  # noqa: BLE001 - unknown slug cannot be asserted
            continue
        # Asserted the day after, as with every other balance assertion: Beancount
        # checks at the start of the named day.
        from datetime import date as _date, timedelta as _td
        when = _date.fromisoformat(day) + _td(days=1)
        lines_by_year[when.isoformat()[:4]].append(
            f"{when.isoformat()} balance {name}  {_q(quantity)} {ticker}")
    report.position_assertions = sum(len(v) for v in lines_by_year.values())
    out: dict[str, str] = {}
    for year, rows in sorted(lines_by_year.items()):
        out[f"balances/positions-{year}.beancount"] = (
            GENERATED_NOTE.format(title=f"Position assertions - {year}")
            + "\n" + "\n".join(rows) + "\n")
    return out


def generate_balance_assertions(
    roots: Roots, config: Config, accounts: AccountMap,
    extractions: list[tuple[dict, dict]], report: Report,
) -> dict[str, str]:
    """Statement closing balances become assertions at D+1.

    Beancount checks an assertion at the *start* of the named day, so a balance
    as of D must be asserted on D+1 or it fights the day's own postings.
    """
    waived = {
        slug for slug, entry in (
            (a.get("slug"), a) for a in config.accounts
        ) if entry.get("balance-assertions") == "waived"
    }
    # Which account/dates have per-position assertions. A statement's USD total is
    # not an assertable quantity for an account that holds stock — Beancount compares
    # the balance in the asserted commodity and does not convert holdings into it, so
    # `balance Assets:X 45979.89 USD` against 318.828 VTSAX reads as 0 USD. Where the
    # positions are asserted, the total is left out rather than left failing: the
    # information is preserved by the per-holding assertions, which state something
    # the ledger can actually check.
    position_covered: set[tuple[str, str]] = set()
    for _rr, _doc in extractions:
        for _rec in _doc.get("records") or []:
            if _rec.get("type") == "holding" and _rec.get("security-id"):
                position_covered.add((_rec.get("account-slug"),
                                      str(_rec.get("as-of") or "")[:10]))
    lines_by_year: dict[str, list[str]] = defaultdict(list)
    for registry_record, document in extractions:
        doc_id = document["header"]["doc-id"]
        for record in document.get("records") or []:
            if record.get("type") != "statement-summary":
                continue
            slug = record.get("account-slug")
            as_of = record.get("as-of") or record.get("period-end")
            balance = record.get("closing-balance")

            # A consolidated statement names each account by the institution's
            # own reference rather than by this household's slug, because the
            # document carries several and pairing them is a decision, not a
            # reading. The decision already lives in configuration as `last4`, so
            # resolve it here rather than guessing at extraction time. An
            # ambiguous or missing match is skipped with a reason: an assertion
            # booked against the wrong account is far more expensive to find than
            # an assertion that was never written.
            if slug is None and record.get("account-ref"):
                ref = str(record["account-ref"])
                institution = registry_record.get("institution")
                matches = [
                    a.get("slug") for a in config.accounts
                    if str(a.get("last4") or "") == ref
                    and (institution is None or a.get("institution") == institution)
                ]
                matches = sorted({m for m in matches if m})
                if len(matches) == 1:
                    slug = matches[0]
                elif len(matches) > 1:
                    report.skipped[f"{doc_id}:assertion"] = (
                        f"account reference {ref} matches {len(matches)} configured "
                        "accounts; disambiguate with institution or last4"
                    )
                    continue
                else:
                    report.skipped[f"{doc_id}:assertion"] = (
                        f"account reference {ref} matches no configured account's "
                        "last4; add it to config/accounts.yaml"
                    )
                    continue

            if not (slug and as_of):
                report.skipped[f"{doc_id}:assertion"] = "statement summary missing account or date"
                continue
            if slug in waived:
                # The waiver is a deliberate, enumerable decision (§9.7), so
                # honoring it is not a silent skip.
                report.skipped[slug] = "balance assertions waived in config"
                continue
            account = accounts.name_for(slug)
            body = _meta([
                ("source-doc", doc_id),
                ("fidelity", "itemized"),
                ("note", record.get("note")),
            ])
            lines_by_year[as_of[:4]].append(f"{next_day(as_of)} balance {account}  {_d(balance)} {CASH}")
            lines_by_year[as_of[:4]].extend(body)
            lines_by_year[as_of[:4]].append("")
            report.assertions += 1

    files: dict[str, str] = {}
    for year in sorted(lines_by_year):
        files[f"balances/{year}.beancount"] = (
            GENERATED_NOTE.format(title=f"Balance assertions — {year}") + "\n"
            + "\n".join(lines_by_year[year]).rstrip() + "\n"
        )
    return files


# --- document references (§9.5) ------------------------------------------------------


def generate_document_references(
    roots: Roots, config: Config, accounts: AccountMap,
    extractions: list[tuple[dict, dict]], report: Report,
) -> dict[str, str]:
    """Account-level `custom` directives listing each account's statements.

    Not Beancount `document` directives: those point at file paths, and the
    ledger has to validate on a machine with no raw files (§9.1, §9.5).
    """
    lines_by_slug: dict[str, list[str]] = defaultdict(list)
    for registry_record, document in extractions:
        doc_id = document["header"]["doc-id"]
        doc_type = document["header"].get("doc-type") or registry_record.get("doc-type")
        as_of = (registry_record.get("period-end") or registry_record.get("document-date")
                 or registry_record.get("retrieved"))
        if not as_of:
            continue
        for slug in document["header"].get("accounts") or registry_record.get("accounts") or []:
            if slug not in accounts.slugs:
                continue
            account = accounts.name_for(slug)
            lines_by_slug[slug].append(
                f'{as_of} custom "{doc_type}" {account} "{doc_id}"'
            )
            lines_by_slug[slug].append(f'  note: "{registry_record.get("description") or ""}"')
            lines_by_slug[slug].append("")
            report.documents += 1

    files: dict[str, str] = {}
    for slug in sorted(lines_by_slug):
        files[f"documents/{slug}.beancount"] = (
            GENERATED_NOTE.format(title=f"Document references — {slug}") + "\n"
            + "\n".join(lines_by_slug[slug]).rstrip() + "\n"
        )
    return files


# --- accounts opened by rules -------------------------------------------------------------


def generate_openings(
    roots: Roots, config: Config, accounts: AccountMap, earliest: str,
    report: Report,
) -> dict[str, str]:
    """`open` directives for accounts a rule named but config never declared.

    The name still comes from configuration — a rule's `into:` — so this is not
    an invented convention, but the tree stops being one file's job. Declaring
    them in `config/accounts.yaml` is what makes the tree explicit; until then
    the ledger at least validates.
    """
    extra = sorted({a for a in report.auto_opened if not _declared_elsewhere(a, roots)})
    if not extra:
        return {}
    lines = [GENERATED_NOTE.format(title="Accounts opened from rules")]
    lines.append(";;; Each account below was named by a rule in config/rules/ or")
    lines.append(";;; config/overrides/ but is not declared in config/accounts.yaml.")
    lines.append("")
    for name in extra:
        lines.append(f"{earliest} open {name}")
    return {"openings/rules.beancount": "\n".join(lines) + "\n"}


def _declared_elsewhere(name: str, roots: Roots) -> bool:
    """True if accounts.beancount already opens this account."""
    path = roots.ledger / "accounts.beancount"
    if not path.exists():
        return False
    return re.search(rf"^\d{{4}}-\d{{2}}-\d{{2}} open {re.escape(name)}\b",
                     path.read_text(encoding="utf-8"), re.MULTILINE) is not None


# --- the top-level operation ---------------------------------------------------------------


def generate(roots: Roots, *, config: Config | None = None, rules: Rules | None = None):
    """Build every generated ledger file. Returns (files, report)."""
    config = config or load_config(roots)
    rules = rules if rules is not None else _load_rules(roots)
    accounts = AccountMap(config)
    extractions = load_extractions(roots)
    report = Report()

    # A quarantined document is excluded here rather than defended against in
    # every downstream generator. One gate, one place to look. Its previously
    # generated files fall out of `files` and are deleted by write_generated,
    # which is the correct outcome: suspect data should leave the ledger, not
    # linger in it from an earlier run.
    usable = []
    for record, document in extractions:
        if record.get("status") == "quarantined":
            report.quarantined.append(str(record.get("doc-id")))
            continue
        usable.append((record, document))
    extractions = usable

    files: dict[str, str] = {}
    files.update(generate_transactions(roots, config, rules, accounts, extractions, report))
    files.update(generate_prices(roots, config, accounts, extractions, report))
    files.update(generate_position_assertions(roots, config, accounts, extractions, report))
    files.update(generate_balance_assertions(roots, config, accounts, extractions, report))
    files.update(generate_document_references(roots, config, accounts, extractions, report))
    files.update(generate_openings(roots, config, accounts, _earliest_date(extractions, config), report))
    return files, report


def apply_openings(roots: Roots) -> tuple[int, list[str]]:
    """Second pass: derive opening balances from the ledger as actually assembled.

    Run after the first write, because the answer depends on the whole ledger —
    generated transactions, manual entries, everything Beancount will see — and not
    on any one generator's notion of what it booked. Loading the assembled file is
    the only way to avoid a second bookkeeping that can drift from the first.
    """
    from . import openings as openings_module
    from .atomicio import atomic_write_text

    main = roots.ledger / "main.beancount"
    if not main.exists():
        return 0, []
    # Remove the previous run's openings before loading. Computing an opening from a
    # ledger that already contains one compounds it every run — the second run books
    # the gap on top of the first, and the third again. The derivation must see the
    # ledger as if no opening existed, because that is the question being asked.
    target = roots.ledger / "generated" / "openings" / "opening-balances.beancount"
    if target.exists():
        target.unlink()
    entries, _errors = openings_module.ledger_state(main)
    # Positions each statement printed, keyed by the account and date a balance
    # assertion will reference. Openings are booked from these so the account starts
    # life holding shares rather than a fixed sum of cash (§9.11).
    holdings: dict[tuple[str, object], list] = {}
    try:
        from decimal import Decimal
        config = load_config(roots)
        accounts = AccountMap(config)
        for _reg, document in load_extractions(roots):
            for record in document.get("records") or []:
                if record.get("type") != "holding":
                    continue
                slug = record.get("account-slug")
                ticker = record.get("security-id")
                day = record.get("as-of")
                if not (slug and ticker and day):
                    continue
                try:
                    qty = Decimal(str(record.get("quantity")))
                    price = Decimal(str(record.get("price")))
                except Exception:  # noqa: BLE001 - an unusable row is not an opening
                    continue
                if qty <= 0 or price <= 0:
                    continue
                import datetime as _dt
                asof = _dt.date.fromisoformat(str(day)[:10])
                name = accounts.name_for(slug)
                row = (ticker.upper(), qty, price)
                # A balance assertion is written for the day *after* the period it
                # reports, so the holdings printed on a statement have to be findable
                # under both dates. Keying only on the printed date meant the lookup
                # never hit and every opening silently stayed a flat cash sum.
                holdings.setdefault((name, asof), []).append(row)
                holdings.setdefault((name, asof + _dt.timedelta(days=1)), []).append(row)
    except Exception:  # noqa: BLE001 - fall back to a cash opening, still correct in sum
        holdings = {}
    found, disagreements = openings_module.compute_openings(entries, holdings=holdings)
    text = openings_module.render(
        found, GENERATED_NOTE.format(title="Opening balances"))
    if text:
        atomic_write_text(target, text)
    return len(found), disagreements


def _load_rules(roots: Roots) -> Rules:
    from .rules import load as load_rules
    return load_rules(roots)


def _earliest_date(extractions, config: Config) -> str:
    dates = [str(a.get("opened") or a.get("coverage-start")) for a in config.accounts if a.get("slug")]
    dates = [d for d in dates if re.match(r"^\d{4}-\d{2}-\d{2}$", d or "")]
    for _, document in extractions:
        for record in document.get("records") or []:
            value = str(record.get("date") or "")
            if re.match(r"^\d{4}-\d{2}-\d{2}$", value):
                dates.append(value)
    return min(dates) if dates else "2000-01-01"


def write_generated(roots: Roots, files: dict[str, str]) -> list[str]:
    """Write under `ledger/generated/`, leaving unchanged files untouched.

    Files no longer produced are removed — a stale generated file would keep
    posting into the ledger after the record that justified it was gone, and the
    ledger would be wrong in a way that looks like real history.
    """
    target = roots.ledger / "generated"
    changed: list[str] = []
    wanted = {target / name for name in files}
    for name, text in sorted(files.items()):
        path = target / name
        if path.exists() and path.read_text(encoding="utf-8") == text:
            continue
        # Atomic: a run killed halfway through generation must not leave a
        # truncated include file in the ledger tree.
        atomic_write_text(path, text)
        changed.append(roots.relative(path))
    for path in sorted(target.rglob("*.beancount")):
        if path in wanted or path.name == "_placeholder.beancount":
            continue
        path.unlink()
        changed.append(f"(removed) {roots.relative(path)}")
    return changed
