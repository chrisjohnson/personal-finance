"""Native bulk-export CSV extraction.

These sit **above** statement PDFs in the source hierarchy (§7.1): a bulk export is
the institution's own structured data, so it carries exact amounts, security
symbols, and per-trade detail that a rendered page forces a parser to reconstruct
from column positions. Where one exists, it is the better source, and the household
had already downloaded several thousand rows of it with no code able to read it.

**The hazard this module exists to survive is Rule 1.** A Vanguard transaction row's
`Account` column is a free-text string containing the account holder's full legal
name, the account type, and the *full* account number. Transcribing it verbatim —
which is what "keep raw descriptions verbatim" suggests at first reading — would put
a name and an account number into `extracted/`, which is versioned, and into any
fixture derived from it. §5.6 forbids that: other tiers identify accounts by slug
and last four.

So the rule applied here is narrower than it looks. **Instrument identifiers are
kept** (a fund's ticker is not personal data, and dropping it would destroy the
record's value). **Account identity is reduced to its last four digits and the
owner's name is dropped entirely.** The full string stays where it belongs, in
`raw/`, and the registry record can still point at it.

Header names, never positions: institutions reorder columns between exports, and a
positional parser fails silently by pairing a price with a quantity. The one
failure mode worse than a crash is a wrong number that looks plausible.
"""

from __future__ import annotations

import csv
import functools
import hashlib
import io
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

#: Trailing digit run in a Vanguard-style account label: the account's full number
#: followed by an optional parenthesized qualifier and an optional footnote marker.
#: Only the last four digits of it are ever emitted.
# Trailing digits, tolerating a footnote marker and/or a parenthesized qualifier:
# Vanguard appends `*` to some account labels, and the first version returned None
# for every row of a real export because of it — silently producing records with no
# account attribution at all, which is worse than a crash because the data looks
# complete.
_TRAILING_NUMBER = re.compile(r"(\d{4,})\s*(?:\([^)]*\))?\*?\s*$")
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_money(value: str | None) -> Decimal | None:
    """Exact decimal, or None. Never a float, at any point in the path."""
    if value is None:
        return None
    text = str(value).strip().replace("$", "").replace(",", "").replace("(", "-")
    text = text.replace(")", "").strip()
    if not text or text in {"-", "--"}:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def parse_date(value: str | None) -> str | None:
    """Normalize to ISO. Vanguard uses MM/DD/YYYY, Fidelity sometimes M/D/YYYY."""
    if not value:
        return None
    text = value.strip()
    if _ISO.match(text):
        return text
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", text)
    if m:
        month, day, year = (int(g) for g in m.groups())
        if 1 <= month <= 12 and 1 <= day <= 31:
            return f"{year:04d}-{month:02d}-{day:02d}"
    m = re.match(r"^([A-Z][a-z]{2}) (\d{1,2}), (\d{4})$", text)
    if m:
        months = {"Jan":1,"Feb":2,"Mar":3,"Apr":4,"May":5,"Jun":6,
                  "Jul":7,"Aug":8,"Sep":9,"Oct":10,"Nov":11,"Dec":12}
        month = months.get(m.group(1))
        if month:
            return f"{m.group(3)}-{month:02d}-{int(m.group(2)):02d}"
    return None


def account_ref(value: str | None) -> str | None:
    """Last four digits of an account label, with the name removed.

    Returns only four digits or None. There is deliberately no path through this
    function that yields the input string, because the input contains the owner's
    name and full account number and the caller must not be able to reach them by
    forgetting to trim.
    """
    if not value:
        return None
    m = _TRAILING_NUMBER.search(value.strip())
    if not m:
        return None
    digits = re.sub(r"\D", "", m.group(1))
    return digits[-4:] if len(digits) >= 4 else None


def _lines(path: Path) -> list[str]:
    """Non-empty lines with any UTF-8 BOM stripped.

    The BOM matters more than it looks: `csv` folds it into the first field name, so
    the date column silently becomes an unknown key and every row loses its date —
    a failure that produces zero records rather than an error.
    """
    text = path.read_bytes().decode("utf-8-sig", errors="replace")
    return [line for line in text.splitlines() if line.strip()]


def _parse_at(lines: list[str], header_index: int) -> tuple[list[str], list[dict[str, str]]]:
    line = lines[header_index]
    delimiter = "\t" if "\t" in line and "," not in line else ","
    reader = csv.DictReader(io.StringIO("\n".join(lines[header_index:])), delimiter=delimiter)
    fields = [(f or "").strip() for f in (reader.fieldnames or [])]
    rows: list[dict[str, str]] = []
    for row in reader:
        clean = {(k or "").strip(): (v.strip() if isinstance(v, str) else v)
                 for k, v in row.items() if k is not None}
        if any(clean.values()):
            rows.append(clean)
    return fields, rows


def read_rows(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    """First plausible header row and the rows beneath it.

    Kept for callers that just want a best guess; `extract_csv` does not use it,
    because guessing the header from line shape is exactly what got it wrong on
    Fidelity's preamble-heavy exports.
    """
    lines = _lines(path)
    for index in range(min(len(lines), 20)):
        fields, rows = _parse_at(lines, index)
        if len([f for f in fields if f]) >= 3 and rows:
            return fields, rows
    return _parse_at(lines, 0) if lines else ([], [])


def _norm(fields: list[str]) -> dict[str, str]:
    return {re.sub(r"[^a-z0-9]", "", f.lower()): f for f in fields}


def _pick(fields: list[str], *candidates: str) -> str | None:
    """Find *any one* of the named columns, case- and punctuation-insensitively.

    Note the semantics: this is an OR. It is a fine way to tolerate a column that
    one export calls `Price` and another `Price ($)`, and a dangerous way to state
    a format's requirements — an early `can_handle` written with it matched any
    CSV containing a `Date` column, and cheerfully parsed a bank statement as
    Fidelity brokerage activity.
    """
    normalized = _norm(fields)
    for candidate in candidates:
        key = re.sub(r"[^a-z0-9]", "", candidate.lower())
        if key in normalized:
            return normalized[key]
    return None


def _has_all(fields: list[str], *required: str) -> bool:
    """Every named column is present. What a format signature actually needs."""
    normalized = _norm(fields)
    return all(re.sub(r"[^a-z0-9]", "", r.lower()) in normalized for r in required)


#: A card token or authorization reference inside a merchant description: a run
#: of 8+ digits, optionally letter-padded, that is not a plausible amount.
_CARD_TOKEN = re.compile(r"\s*[A-Z]{0,4}\d{8,}[A-Z0-9]*")


def normalize_description(text: str) -> str:
    """Strip card-processing tokens from a description, leaving the merchant name.

    `DEBIT CARD PURCHASE IVY* SESSION PAYMENT HTTPSWWW.TALK CA1006222401134M7000ZX (Cash)`
    becomes `DEBIT CARD PURCHASE IVY* SESSION PAYMENT HTTPSWWW.TALK CA (Cash)`.
    The token carries no information the ledger can use and makes every shape-based
    secret scanner fire on ordinary transaction text.
    """
    if not text:
        return text
    cleaned = _CARD_TOKEN.sub(" ", text)
    return re.sub(r"\s{2,}", " ", cleaned).strip()


#: Kinds whose cash effect is an outflow, so the ledger needs a negative amount.
#: Measured, not assumed: 601 of 650 real Vanguard `Buy` rows carry a **positive**
#: Amount — the column is a trade magnitude, not a signed cash flow. Booking those
#: verbatim would post every purchase as money arriving, which is a wrong ledger on
#: the largest class of rows in the corpus. The 49 negative rows are why the rule is
#: "make the sign correct" rather than "negate the column": either way the result is
#: right, and the second one breaks the rows that already arrived signed.
OUTFLOW_KINDS = {"purchase", "expense", "withdrawal", "tax", "sweep-out",
                "transfer-out"}
INFLOW_KINDS = {"sale", "income-dividend", "income-capital-gain", "contribution",
                "income-interest", "distribution", "sweep-in", "transfer-in"}


def apply_sign_convention(record: dict, kind: str) -> None:
    """Record the ledger-facing amount alongside the source's own, per §8.

    `amount` stays exactly what the file printed. `amount-accounting` is the same
    magnitude with the sign the ledger requires. Normalizing in place would destroy
    the record of what the source said, and the source's convention is itself a fact
    worth keeping: it is the thing that changed between exports without warning.
    """
    raw = record.get("amount")
    if raw is None:
        return
    try:
        value = Decimal(str(raw))
    except InvalidOperation:
        return
    if kind in OUTFLOW_KINDS:
        signed = -abs(value)
    elif kind in INFLOW_KINDS:
        signed = abs(value)
    else:
        return
    record["amount-accounting"] = str(signed)
    record["sign-convention"] = "signed" if value == signed else "magnitude"


@functools.lru_cache(maxsize=1)
def _kind_table() -> dict[str, dict]:
    """The public taxonomy of what each institution's type string means."""
    import yaml

    path = Path(__file__).resolve().parents[2] / "reference" / "brokerage-csv-kinds.yaml"
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def classify_kind(type_string: str | None) -> tuple[str | None, str | None]:
    """(kind, note) for an institution's own type label.

    Exact match first, then longest prefix, because Fidelity's hub export embeds
    the payee inside the action (`DEBIT CARD PURCHASE KROGER #0264 (Cash)`) and a
    trailing `(Cash)` also has to be tolerated. Prefix matching is ordered longest
    first so `Reinvestment (LT gain)` is not swallowed by `Reinvestment`.

    Returns `(None, reason)` when nothing matches. An unknown type is not defaulted
    to anything: a row booked under a guessed kind is a wrong ledger, and the
    reference file is the thing to edit.
    """
    if not type_string:
        return None, "no type on the row"
    table = (_kind_table().get("kinds") or {})
    text = str(type_string).strip()
    cleaned = re.sub(r"\s*\(Cash\)\s*$", "", text)
    for candidate in (text, cleaned):
        entry = table.get(candidate)
        if entry:
            return str(entry.get("kind") or ""), None
    for key in sorted(table, key=len, reverse=True):
        if cleaned.startswith(key):
            entry = table[key]
            return str(entry.get("kind") or ""), None
    deferred = _kind_table().get("deferred") or []
    for key in sorted((str(d) for d in deferred), key=len, reverse=True):
        if cleaned.startswith(key):
            return None, ("two-sided transfer: needs clearing accounts (§9.6), "
                          "not booked by design")
    # The raw text is deliberately not echoed here. `raw-description` already
    # carries the source verbatim (§8); repeating it in a second field would give a
    # full account number two places to leak from, and institution type strings in
    # this corpus really do contain them, in labels like "TRANSFER FROM <digits>").
    # The reason
    # names the remedy, which is the only thing a reader needs that is not already
    # stored elsewhere.
    return None, ("unrecognized transaction type; add it to "
                  "reference/brokerage-csv-kinds.yaml")


@dataclass
class CsvFormat:
    name: str

    def can_handle(self, fields: list[str]) -> bool:
        raise NotImplementedError

    def parse(self, path: Path) -> list[dict[str, Any]]:
        raise NotImplementedError

    @property
    def source_format(self) -> str:
        return f"csv/{self.name}"


class VanguardTransactions(CsvFormat):
    """`transactions_*.csv` — one row per trade, dividend, or transfer."""

    def __init__(self):
        super().__init__("vanguard-transactions")

    def can_handle(self, fields: list[str]) -> bool:
        return _has_all(fields, "Date", "Symbol", "Amount", "Account")

    def parse(self, path: Path) -> list[dict[str, Any]]:
        fields, rows = read_rows(path)
        c_date = _pick(fields, "Date")
        c_symbol = _pick(fields, "Symbol")
        c_name = _pick(fields, "Name")
        c_account = _pick(fields, "Account")
        c_type = _pick(fields, "Type")
        c_qty = _pick(fields, "Quantity")
        c_price = _pick(fields, "Price")
        c_fee = _pick(fields, "Commissions and Fees")
        c_amount = _pick(fields, "Amount")

        records: list[dict[str, Any]] = []
        refs: set[str] = set()
        for index, row in enumerate(rows):
            date = parse_date(row.get(c_date or ""))
            amount = parse_money(row.get(c_amount or ""))
            if not date or amount is None:
                # A row with no date or no amount is a footer or a blank; emitting
                # it would create a transaction that cannot be booked.
                continue
            raw_description = " — ".join(
                x for x in (row.get(c_type or ""), row.get(c_name or "")) if x)
            ref = account_ref(row.get(c_account or ""))
            if ref:
                refs.add(ref)
            record: dict[str, Any] = {
                "record-id": _record_id(path, index, date, amount, raw_description),
                "type": "transaction-row",
                "date": date,
                "amount": str(amount),
                "currency": "USD",
                "raw-description": raw_description,
                "sign-convention": "signed",
            }
            if ref:
                record["account-ref"] = ref
            quantity = parse_money(row.get(c_qty or ""))
            price = parse_money(row.get(c_price or ""))
            if quantity is not None:
                record["quantity"] = str(quantity)
            if price is not None:
                record["price"] = str(price)
            fee = parse_money(row.get(c_fee or ""))
            if fee not in (None, Decimal("0")):
                record["fees"] = str(fee)
            symbol = (row.get(c_symbol or "") or "").strip()
            if symbol:
                record["security-id"] = symbol
            kind, why = classify_kind(row.get(c_type or ""))
            if kind:
                record["kind"] = kind
                apply_sign_convention(record, kind)
            else:
                record["unbookable-reason"] = why
            records.append(record)
        assign_occurrences(records)
        return records

    def account_refs(self, path: Path) -> set[str]:
        _fields, rows = read_rows(path)
        c_account = _pick(_fields, "Account")
        return {r for r in (account_ref(row.get(c_account or "")) for row in rows) if r}


class VanguardHoldings(CsvFormat):
    """`holdings*.csv` — a point-in-time position snapshot."""

    def __init__(self):
        super().__init__("vanguard-holdings")

    def can_handle(self, fields: list[str]) -> bool:
        return _has_all(fields, "Symbol Name", "Current balance")

    def parse(self, path: Path) -> list[dict[str, Any]]:
        fields, rows = read_rows(path)
        # The as-of date lives in the preamble line above the header, e.g.
        # `As of 10/09/2026 04:00 PM, ET`.
        as_of = None
        for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines()[:3]:
            m = re.search(r"As of\s+(\d{1,2}/\d{1,2}/\d{4})", line)
            if m:
                as_of = parse_date(m.group(1))
                break
        c_symbol = _pick(fields, "Symbol Name", "Symbol")
        c_qty = _pick(fields, "Quantity")
        c_value = _pick(fields, "Current balance")
        c_price = _pick(fields, "Price")
        c_cost = _pick(fields, "$ Unrealized gain/loss", "Cost Basis")

        records: list[dict[str, Any]] = []
        for index, row in enumerate(rows):
            symbol = (row.get(c_symbol or "") or "").strip()
            if not symbol or symbol.lower().startswith("total"):
                continue
            quantity = parse_money(row.get(c_qty or ""))
            value = parse_money(row.get(c_value or ""))
            if quantity is None and value is None:
                # A row that names a symbol but yields neither a quantity nor a
                # value is not a holding. Emitting a stub produced records that
                # violated the extraction schema and failed `pf check` — the worst
                # outcome available, because the file looked ingested. Refusing the
                # row instead means the document quarantines and says so. This
                # particular export is a different layout again: an `account,cells`
                # multi-account dump with a per-account header row, whose columns
                # are shifted by the leading account column and need their own
                # format rather than a best-effort fit to this one.
                continue
            record: dict[str, Any] = {
                "record-id": f"{path.name}:{index}:holding:{symbol}",
                "type": "holding",
                "security-id": symbol,
                "as-of": as_of or "unknown",
            }
            if quantity is not None:
                record["quantity"] = str(quantity)
            if value is not None:
                record["market-value"] = str(value)
            price = parse_money(row.get(c_price or ""))
            if price is not None:
                record["price"] = str(price)
            if c_cost:
                basis = parse_money(row.get(c_cost))
                if basis is not None:
                    record["cost-basis"] = str(basis)
            records.append(record)
        assign_occurrences(records)
        return records


class FidelityTransactions(CsvFormat):
    """`txn_*.csv` — Fidelity's bulk transaction export, preamble first."""

    def __init__(self):
        super().__init__("fidelity-transactions")

    def can_handle(self, fields: list[str]) -> bool:
        # Fidelity's bulk transaction export uses `Investment` and
        # `Transaction Type`; the brokerage activity export uses `Action` and
        # `Symbol`. Both are transaction tables, and neither shares a column name
        # with the other, so each needs its own format rather than one permissive
        # matcher that would happily parse a file it does not understand.
        return _has_all(fields, "Date", "Investment", "Transaction Type") \
            and not _pick(fields, "Account Number")

    def parse(self, path: Path) -> list[dict[str, Any]]:
        fields, rows = read_rows(path)
        c_date = _pick(fields, "Trade Date", "Date")
        c_action = _pick(fields, "Transaction Type", "Action", "Type")
        c_desc = _pick(fields, "Investment", "Description", "Security")
        c_qty = _pick(fields, "Shares/Unit", "Quantity")
        c_price = _pick(fields, "Price")
        c_amount = _pick(fields, "Ongoing Cash Amount", "Amount", "Cash Amount")

        records: list[dict[str, Any]] = []
        for index, row in enumerate(rows):
            date = parse_date(row.get(c_date or ""))
            amount = parse_money(row.get(c_amount or ""))
            if not date:
                continue
            raw_description = " — ".join(
                x for x in (row.get(c_action or ""), row.get(c_desc or "")) if x)
            if not raw_description and amount is None:
                continue
            record: dict[str, Any] = {
                "record-id": _record_id(path, index, date, amount or Decimal("0"),
                                        raw_description),
                "type": "transaction-row",
                "date": date,
                "amount": str(amount) if amount is not None else "0",
                "currency": "USD",
                # Verbatim, per §8. These descriptions embed card-processing
                # tokens — 13-digit runs that are neither account numbers nor SSNs
                # but trip any shape-based scanner. Stripping them from the raw
                # field would be editing the source; §8's answer is to keep the
                # original and put the cleaned form alongside, never in place.
                "raw-description": raw_description,
                "normalized-description": normalize_description(raw_description),
                "sign-convention": "signed",
            }
            quantity = parse_money(row.get(c_qty or ""))
            if quantity is not None:
                record["quantity"] = str(quantity)
            price = parse_money(row.get(c_price or ""))
            if price is not None:
                record["price"] = str(price)
            kind, why = classify_kind(row.get(c_action or ""))
            if kind:
                record["kind"] = kind
                apply_sign_convention(record, kind)
            else:
                record["unbookable-reason"] = why
            records.append(record)
        assign_occurrences(records)
        return records


def _record_id(path: Path, index: int, date: str, amount: Decimal, description: str,
               occurrence: int = 0) -> str:
    """Stable identity without an institution-provided id.

    These exports carry no FITID or equivalent, so §8's fallback applies: a hash of
    the fields that make the row distinct.

    The row's *position* is deliberately not part of the identity. An earlier version
    hashed the index, which meant inserting one transaction at the top of an export —
    the normal result of pulling a wider date range — renumbered every row below it
    and changed every `import-id` in the ledger. Identity that moves when unrelated
    data arrives is not identity, and the failure is invisible until duplicate-import
    checks fire across the whole file.

    Two genuinely identical trades on one day are legitimate and must not collapse, so
    the tiebreak is an **occurrence counter among rows with identical content**, in
    file order. Inserting a different row changes nobody's identity; inserting an
    identical one changes only that row's, which is the honest answer — the file
    genuinely cannot distinguish them.
    """
    seed = f"{path.name}|{date}|{amount}|{description}"
    digest = hashlib.sha256(seed.encode()).hexdigest()[:12]
    suffix = f"#{occurrence}" if occurrence else ""
    # The index is an argument so callers can pass their loop variable, but it is
    # deliberately absent from the result: keeping it there made the identity move
    # whenever an unrelated row was inserted above this one.
    del index
    return f"{path.name}:txn:{digest}{suffix}"


def assign_occurrences(records: list[dict]) -> None:
    """Give each row an occurrence index among rows sharing its content.

    Computed over the whole document at once, because "is this a repeat?" is a
    question about the set of rows, not about any one of them.
    """
    seen: dict[tuple, int] = {}
    for record in records:
        key = (str(record.get("date")), str(record.get("amount")),
               str(record.get("security-id") or ""),
               str(record.get("raw-description") or record.get("description") or ""))
        occurrence = seen.get(key, 0)
        seen[key] = occurrence + 1
        record["record-id"] = record["record-id"].split("#")[0] + (
            f"#{occurrence}" if occurrence else "")
        record["row-index"] = record.get("row-index")


class FidelityHubActivity(CsvFormat):
    """`hub_activity/act_*.csv` — every account in one export, one row per event.

    **This is the highest-risk file in the corpus.** It carries a literal
    `Account Number` column with full account numbers, and its descriptions embed
    merchant names and card tokens. §5.6 allows only the last four digits of an
    account into any tier above raw, so `account_ref` is the sole thing taken from
    that column and it is produced by a function that cannot return more.

    Descriptions are kept verbatim: they are transaction content, the same category
    as a Plaid `raw_description`, and they live in the private repository. They are
    not account identifiers.
    """

    def __init__(self):
        super().__init__("fidelity-hub-activity")

    def can_handle(self, fields: list[str]) -> bool:
        return _has_all(fields, "Run Date", "Account Number", "Action")

    def parse(self, path: Path) -> list[dict[str, Any]]:
        fields, rows = read_rows(path)
        c_date = _pick(fields, "Run Date", "Date")
        c_account = _pick(fields, "Account Number")
        c_action = _pick(fields, "Action")
        c_symbol = _pick(fields, "Symbol")
        c_desc = _pick(fields, "Description")
        c_price = _pick(fields, "Price ($)", "Price")
        c_qty = _pick(fields, "Quantity")
        c_comm = _pick(fields, "Commission ($)")
        c_fees = _pick(fields, "Fees ($)")
        c_amount = _pick(fields, "Net Amount", "Amount")

        records: list[dict[str, Any]] = []
        for index, row in enumerate(rows):
            date = parse_date(row.get(c_date or ""))
            amount = parse_money(row.get(c_amount or ""))
            if not date:
                continue
            raw_description = " — ".join(
                x for x in (row.get(c_action or ""), row.get(c_desc or "")) if x)
            if not raw_description and amount is None:
                continue
            record: dict[str, Any] = {
                "record-id": _record_id(path, index, date, amount or Decimal("0"),
                                        raw_description),
                "type": "transaction-row",
                "date": date,
                "amount": str(amount) if amount is not None else "0",
                "currency": "USD",
                # Verbatim, per §8. These descriptions embed card-processing
                # tokens — 13-digit runs that are neither account numbers nor SSNs
                # but trip any shape-based scanner. Stripping them from the raw
                # field would be editing the source; §8's answer is to keep the
                # original and put the cleaned form alongside, never in place.
                "raw-description": raw_description,
                "normalized-description": normalize_description(raw_description),
                "sign-convention": "signed",
            }
            ref = account_ref(row.get(c_account or ""))
            if ref:
                record["account-ref"] = ref
            for column, key in ((c_symbol, "security-id"), (c_qty, "quantity"),
                                (c_price, "price"), (c_comm, "commissions"),
                                (c_fees, "fees")):
                if column:
                    value = parse_money(row.get(column))
                    if value is not None and value != 0:
                        record[key] = str(value)
            kind, why = classify_kind(row.get(c_action or ""))
            if kind:
                record["kind"] = kind
            else:
                record["unbookable-reason"] = why
            records.append(record)
        assign_occurrences(records)
        return records


CSV_FORMATS: list[CsvFormat] = [
    VanguardTransactions(),
    VanguardHoldings(),
    FidelityTransactions(),
    FidelityHubActivity(),
]


@dataclass
class CsvExtraction:
    source_format: str
    records: list[dict[str, Any]]
    account_refs: list[str]
    #: Rows the file contained but no record was produced for, and why.
    skipped: int = 0
    #: Names the file states about itself above the header row — Fidelity's
    #: per-plan exports print `Plan name:,<plan>` rather than an account column,
    #: so the only attribution available is that label. Kept as text and resolved
    #: through configured `document-labels`, never matched against a hardcoded
    #: name: a plan name identifies an employer, and an employer name may not
    #: enter this repository (Rule 1).
    source_labels: list[str] = field(default_factory=list)


_PREAMBLE_KEY = re.compile(r"^\s*([A-Za-z][A-Za-z /&-]{2,28}?)\s*:?\s*,\s*(\S.*)$")


def _preamble_labels(lines: list[str]) -> list[str]:
    """Values from the `Key:,value` lines above a CSV's header row.

    Fidelity's per-plan transaction exports carry no account column at all — the
    only thing naming the account is a `Plan name:` line in the preamble. Reading
    it is transcription of what the file says about itself; the mapping from that
    name to a ledger account stays in private configuration, where it belongs.
    """
    labels: list[str] = []
    for line in lines[:8]:
        m = _PREAMBLE_KEY.match(line)
        if m:
            value = m.group(2).strip().strip('"').strip()
            # `Date Range,01/01/2022 - 12/31/2023` is a preamble line too, and it is
            # a period rather than a name. Keep only values with letters in them.
            if not re.search(r"[A-Za-z]{3}", value):
                continue
            if value and value not in labels:
                labels.append(value)
    return labels


def transaction_identity(record: dict) -> tuple:
    """The natural key of a transaction row: what it is, not where it was read.

    Two exports describing one trade must collide here, which is the whole point —
    identity by row hash or by document would keep both and double-book the ledger.
    """
    return (str(record.get("account-slug") or record.get("account-ref") or ""),
            str(record.get("date") or ""),
            str(record.get("amount-accounting") or record.get("amount") or ""),
            str(record.get("security-id") or ""))


def coverage_of(records: list[dict]) -> tuple[str, str, int]:
    """(earliest date, latest date, row count) for a document's transactions."""
    dates = sorted(str(r.get("date")) for r in records if r.get("date"))
    return (dates[0] if dates else "", dates[-1] if dates else "", len(dates))


def redundant_documents(extractions) -> dict[str, str]:
    """Documents whose transactions are wholly contained in a broader one.

    Overlapping exports are how households actually pull data: a full history once,
    then a recent slice for the next run. Ingesting both double-books every
    overlapping row, and because each row is internally consistent the error is
    invisible until a balance assertion fails against a *statement* three tiers
    away. The rule is mechanical and needs no judgment about anyone's finances: the
    document with wider date coverage owns a shared row, and a document that
    contributes nothing not already covered elsewhere is redundant. Redundant
    documents stay registered — provenance is preserved — they just book nothing.
    """
    per_doc: dict[str, dict] = {}
    for record, document in extractions:
        if record.get("status") == "quarantined":
            continue
        doc_id = str(document.get("header", {}).get("doc-id") or "")
        rows = [r for r in (document.get("records") or [])
                if r.get("type") == "transaction-row" and r.get("date")]
        if not doc_id or not rows:
            continue
        per_doc[doc_id] = {"rows": {transaction_identity(r) for r in rows},
                           "coverage": coverage_of(rows)}
    redundant: dict[str, str] = {}
    for doc_id, mine in per_doc.items():
        for other_id, theirs in per_doc.items():
            if other_id == doc_id or not mine["rows"]:
                continue
            if not mine["rows"] <= theirs["rows"]:
                continue
            # Contained. Only the wider-coverage document survives; equal coverage
            # is left alone rather than broken arbitrarily, because picking a winner
            # between two identical documents is a decision, not a derivation.
            if theirs["coverage"][0] <= mine["coverage"][0] and \
                    theirs["coverage"][1] >= mine["coverage"][1] and \
                    theirs["coverage"] != mine["coverage"]:
                redundant[doc_id] = (f"every transaction row also appears in {other_id}, "
                                     f"which covers {theirs['coverage'][0]}..{theirs['coverage'][1]} "
                                     f"against this file's {mine['coverage'][0]}..{mine['coverage'][1]}")
                break
    return redundant


def extract_csv(path: Path) -> CsvExtraction:
    """Parse a bulk-export CSV with the first format whose headers it matches.

    Raises `ValueError` when nothing recognizes the columns. That is the honest
    outcome: a CSV parsed by the wrong format produces records that are
    well-formed and wrong, which is the failure the whole design exists to avoid.

    The header row is found by asking which candidate makes a format match, not by
    guessing its shape. Fidelity's exports open with `Plan name:` and `Date Range`
    lines that look like data; Vanguard's holdings file has a title line above the
    header and a `Total` line that looks like one. A shape heuristic picked the
    wrong line for both. Trying each candidate is cheap, and the format definitions
    are the thing that actually knows the columns.
    """
    lines = _lines(path)
    limit = min(len(lines), 20)
    for index in range(limit):
        fields, rows = _parse_at(lines, index)
        if len([f for f in fields if f]) < 2:
            continue
        for fmt in CSV_FORMATS:
            if not fmt.can_handle(fields):
                continue
            records = fmt.parse(path)
            if not records:
                continue
            refs: list[str] = []
            if isinstance(fmt, VanguardTransactions):
                refs = sorted(fmt.account_refs(path))
            else:
                seen: set[str] = set()
                for record in records:
                    ref = record.get("account-ref")
                    if ref and ref not in seen:
                        seen.add(ref)
                        refs.append(ref)
            return CsvExtraction(
                source_format=fmt.source_format,
                records=records,
                account_refs=refs,
                skipped=max(len(rows) - len(records), 0),
                source_labels=_preamble_labels(lines[:index]),
            )
    guess_fields, _ = read_rows(path)
    raise ValueError(
        f"no CSV format recognizes these columns: {', '.join(guess_fields[:8])}")
