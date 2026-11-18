"""CSV import: an institution's transaction export into the same raw layer.

For sources whose link is flaky or unavailable, a CSV export enters the
pipeline the same way Plaid data does: canonical records appended to the
append-only raw log, then the derived layer is recomputed from (raw log,
config). The CSV source is a synthetic item in state (``source: "csv"``)
with no Plaid token; the engine's sync loops skip tokenless items.

Identity. CSV rows have no stable id, so identity is derived: the row hash
(``csv-`` + first 16 hex of the sha256 of the source-scoped, normalized
row) is the transaction id. Re-importing the same file produces the same
ids, and the fold de-duplicates — an import is idempotent.

Mapping. The column mapping is private configuration (a JSON file in
config/): which header column holds each canonical field, the date
format, the institution's amount sign convention, and the table from the
institution's transaction type strings to the pipeline's type/subtype
vocabulary. Unknown types are a hard error, listing what was found —
the same fail-loud policy as the investment kinds map. The mapping file
is household data (it embeds institution vocabulary), so it lives in the
gitignored config directory, never in this repository.

Opening balance. A CSV export is a finite window, so like every other
source the account needs a reported balance for the ledger to reconcile.
``import_csv`` accepts an optional opening balance and writes it as a
balance-snapshot raw record — the exact mechanism Plaid sync uses, so the
opening-balance policy (derived, never entered) applies unchanged.
"""

from __future__ import annotations

import csv
import hashlib
import json
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import rawlog, state

#: Canonical fields a mapping must be able to point at.
CANONICAL_FIELDS = ("date", "type", "description", "amount")
OPTIONAL_FIELDS = ("units", "price")

_AMOUNT_SIGNS = ("outflow_positive", "inflow_positive", "per_type")

#: The pipeline's type vocabulary, for the wizard's mapping UI. A
#: depository CSV needs only "cash"; the rest matter for investment
#: accounts. (type, subtype, label)
TYPE_CHOICES = (
    ("cash", None, "regular transaction (depository)"),
    ("cash", "deposit", "deposit / inflow"),
    ("cash", "withdrawal", "withdrawal / outflow"),
    ("buy", "buy", "purchase of securities"),
    ("sell", "sell", "sale of securities"),
    ("dividend", "dividend", "dividend / reinvestment"),
    ("contribution", "contribution", "contribution"),
    ("distribution", "distribution", "distribution / withdrawal"),
    ("sweep-in", "sweep-in", "sweep into money market"),
    ("sweep-out", "sweep-out", "sweep out of money market"),
    ("conversion", "conversion", "conversion between funds"),
    ("interest", None, "interest"),
    ("fee", None, "fee"),
)

#: Candidate date formats for the preview's inference (US orders first).
_DATE_FORMATS = ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d",
                 "%m-%d-%Y", "%m/%d/%Y %H:%M:%S")


class CsvImportError(ValueError):
    """A mapping or CSV problem that must be fixed, not guessed over."""


def _row_hash(source: str, account: str, fields: dict) -> str:
    """Deterministic id for a CSV row (source-scoped, normalized)."""
    basis = "|".join(str(fields.get(f) or "").strip()
                     for f in CANONICAL_FIELDS + OPTIONAL_FIELDS)
    digest = hashlib.sha256(f"{source}|{account}|{basis}".encode()).hexdigest()
    return f"csv-{digest[:16]}"


def validate_mapping(m: object) -> dict:
    """Validate a mapping dict (the shared validator for files and the
    wizard's save path).

    Schema:
        {
          "source": "some-broker",           # label; scopes row hashes
          "date_format": "%m/%d/%Y",         # strftime for the date column
          "amount_sign": "outflow_positive"  # | inflow_positive | per_type
          "columns": {"date": "Date", "type": "Type",
                      "description": "Description", "amount": "Amount",
                      "units": "Units", "price": "Unit Price"},   # optional
          "types": {"Contribution": {"type": "cash", "subtype": "contribution"},
                    "Purchase": {"type": "buy", "subtype": "buy", "sign": -1},
                    ...}                     # sign only used with per_type
          "type_constant": {"type": "cash", "subtype": null}      # optional
        }

    ``columns.type`` is optional when the CSV has no type column: then
    ``type_constant`` supplies the type for every row (most bank CSVs are
    date/description/amount only).
    """
    if not isinstance(m, dict):
        raise CsvImportError("mapping must be an object")
    for key in ("source", "date_format", "amount_sign", "columns"):
        if key not in m:
            raise CsvImportError(f"mapping missing {key!r}")
    if m["amount_sign"] not in _AMOUNT_SIGNS:
        raise CsvImportError(
            f"amount_sign must be one of {_AMOUNT_SIGNS}, got {m['amount_sign']!r}")
    cols = m["columns"]
    missing = [f for f in ("date", "description", "amount") if f not in cols]
    if missing:
        raise CsvImportError(f"mapping columns missing: {missing}")
    if "type" not in cols:
        tc = m.get("type_constant")
        if not (isinstance(tc, dict) and tc.get("type")):
            raise CsvImportError(
                "mapping has no type column and no type_constant")
    else:
        if not m.get("types"):
            raise CsvImportError("mapping types table is empty")
    return m


def load_mapping(path: str | Path) -> dict:
    """Load and validate a CSV mapping file."""
    return validate_mapping(json.loads(Path(path).read_text()))


def _parse_amount(value: object) -> Decimal:
    text = str(value).replace("$", "").replace(",", "").strip()
    if not text:
        raise CsvImportError(f"empty amount: {value!r}")
    try:
        return Decimal(text)
    except InvalidOperation as e:
        raise CsvImportError(f"unparseable amount {value!r}") from e


def _parse_date(value: object, fmt: str) -> str:
    text = str(value).strip()
    try:
        return datetime.strptime(text, fmt).date().isoformat()
    except ValueError as e:
        raise CsvImportError(f"unparseable date {value!r} with format {fmt!r}") from e


def parse_rows(path: str | Path, mapping: dict) -> list[dict]:
    """CSV file -> canonical field dicts (no ids, no sign normalization).

    Header-driven: the mapping names the header column per canonical
    field. Rows with an empty date AND amount are skipped (spacer rows);
    anything else malformed is a hard error with the row number.
    """
    cols = mapping["columns"]
    type_constant = mapping.get("type_constant")
    out: list[dict] = []
    with open(path, newline="") as f:
        reader = csv.DictReader(f)
        header = reader.fieldnames or []
        needed = [cols[k] for k in CANONICAL_FIELDS if k in cols]
        missing = [c for c in needed if c not in header]
        if missing:
            raise CsvImportError(
                f"CSV header missing mapped column(s) {missing}; "
                f"header is {header}")
        for n, row in enumerate(reader, start=2):
            fields = {}
            for f in CANONICAL_FIELDS + OPTIONAL_FIELDS:
                if f in cols:
                    fields[f] = (row.get(cols[f]) or "").strip()
            if not fields.get("date") and not fields.get("amount"):
                continue  # spacer row
            for f in ("units", "price"):
                if not fields.get(f):
                    fields.pop(f, None)
            fields["amount"] = _parse_amount(fields["amount"])
            fields["date"] = _parse_date(fields["date"], mapping["date_format"])
            if "type" in cols:
                t = mapping["types"].get(fields["type"])
                if t is None:
                    raise CsvImportError(
                        f"row {n}: unknown transaction type "
                        f"{fields['type']!r} — add it to the mapping's "
                        f"types table (found types: {sorted(mapping['types'])})")
            else:
                t = type_constant
                fields.pop("type", None)
            fields["_type"] = t["type"]
            fields["_subtype"] = t.get("subtype")
            fields["_sign"] = t.get("sign", 1)
            out.append(fields)
    return out


def _normalize_amount(fields: dict, mapping: dict) -> str:
    """Institution sign -> the pipeline's outflow-positive convention."""
    amount = fields["amount"]
    mode = mapping["amount_sign"]
    if mode == "inflow_positive":
        amount = -amount
    elif mode == "per_type":
        amount = amount * Decimal(fields["_sign"])
    return str(amount)


def _sec_slug(source: str, description: str) -> str:
    """Deterministic security id for a CSV description (the CSV has no
    security reference; the description is the name)."""
    digest = hashlib.sha256(f"{source}|sec|{description}".encode()).hexdigest()
    return f"csv-sec-{digest[:12]}"


def canonical_records(fields_list: list[dict], mapping: dict,
                      item_id: str, account_slug: str,
                      account_type: str) -> tuple[list[tuple[str, dict]], list[dict]]:
    """Canonical field dicts -> ((envelope_key, raw_record) pairs, securities).

    Investment accounts get investment-shaped records (the kinds map
    classifies them); depository accounts get transaction-shaped records
    (the rules engine classifies them). Investment rows reference a
    security by a deterministic slug, and the securities list (name =
    description) is returned for the batch's securities envelope — the
    same raw mechanism Plaid sync uses for its security reference.
    """
    source = mapping["source"]
    out = []
    securities: dict[str, dict] = {}
    for fields in fields_list:
        amount = _normalize_amount(fields, mapping)
        description = fields.get("description") or fields.get("type") or ""
        base = {
            "date": fields["date"],
            "name": description,
            "amount": amount,
            "account_id": account_slug,
            "iso_currency_code": "USD",
        }
        if account_type == "investment":
            slug = _sec_slug(source, description)
            rec = {
                "investment_transaction_id": _row_hash(source, account_slug, fields),
                **base,
                "type": fields["_type"],
                "subtype": fields["_subtype"],
                "security_id": slug,
            }
            if fields.get("units"):
                rec["quantity"] = str(Decimal(fields["units"]))
            if fields.get("price"):
                rec["price"] = str(Decimal(fields["price"]))
            securities[slug] = {"security_id": slug,
                                "name": description, "symbol": None}
            out.append(("investment_transactions", rec))
        else:
            out.append(("transactions", {
                "transaction_id": _row_hash(source, account_slug, fields),
                **base,
            }))
    return out, list(securities.values())


_HEADER_HINTS = (
    ("date", ("date", "posted", "transaction date", "post date")),
    ("description", ("description", "memo", "payee", "name", "details",
                     "transaction info", "narrative")),
    ("amount", ("amount", "amt", "value")),
    ("type", ("type", "status", "transaction type", "category")),
)


def _guess_column(header: list[str], role: str) -> str | None:
    """The header cell that most plausibly holds a canonical role.

    Exact (case-folded) matches first, then substring hints. A guess only —
    the wizard shows it for confirmation, the user's edit wins.
    """
    for h in header:
        if h.lower().strip() == role:
            return h
    hints = dict(_HEADER_HINTS)[role]
    for hint in hints:
        for h in header:
            if hint in h.lower().strip():
                return h
    return None


def _guess_date_format(samples: list[str]) -> str | None:
    """The first candidate format that parses every sample date."""
    samples = [s for s in samples if s.strip()][:10]
    if not samples:
        return None
    for fmt in _DATE_FORMATS:
        ok = True
        for s in samples:
            try:
                datetime.strptime(s.strip(), fmt)
            except ValueError:
                ok = False
                break
        if ok:
            return fmt
    return None


def preview_csv(data: bytes) -> dict:
    """The wizard's first-time setup: the CSV's shape plus a suggested
    mapping draft.

    Returns {headers, rows (first 8), type_values, suggested} where
    `suggested` is a mapping-shaped dict (columns + date_format + a types
    table seeded with "cash" per distinct type value, or a type_constant
    when the file has no type column). Nothing here is trusted: it is a
    starting point the user confirms or edits before import.
    """
    text = data.decode("utf-8-sig", "replace")
    import io
    reader = csv.DictReader(io.StringIO(text))
    header = reader.fieldnames or []
    if not header:
        raise CsvImportError("CSV has no header row")
    rows = []
    type_values: list[str] = []
    date_samples: list[str] = []
    date_col = _guess_column(header, "date")
    type_col = _guess_column(header, "type")
    for i, row in enumerate(reader):
        if i >= 50:
            break
        rows.append({k: (v or "") for k, v in row.items() if k is not None})
        if date_col and (row.get(date_col) or "").strip():
            date_samples.append(row[date_col].strip())
        if type_col and (row.get(type_col) or "").strip():
            v = row[type_col].strip()
            if v not in type_values:
                type_values.append(v)
    columns = {}
    for role in ("date", "type", "description", "amount"):
        col = _guess_column(header, role)
        if col:
            columns[role] = col
    suggested = {
        "source": "draft",  # replaced by the server with the source id
        "date_format": _guess_date_format(date_samples) or "%m/%d/%Y",
        "amount_sign": "outflow_positive",
        "columns": columns,
    }
    if "type" in columns:
        suggested["types"] = {v: {"type": "cash"} for v in type_values}
    else:
        suggested["type_constant"] = {"type": "cash", "subtype": None}
    return {
        "headers": header,
        "rows": rows[:8],
        "type_values": type_values[:30],
        "suggested": suggested,
    }


def register_csv_item(env: str, item_id: str, institution: str,
                      account_slug: str, account_name: str,
                      account_type: str) -> dict:
    """Create/refresh the synthetic item for a CSV source. No token."""
    st = state.load_state(env)
    item = st["items"].setdefault(item_id, {
        "access_token": None, "institution": institution,
        "linked": None, "cursor": None, "accounts": {},
        "source": "csv",
    })
    item["institution"] = institution
    item.setdefault("linked", "csv-import")
    item["accounts"][account_slug] = {
        "name": account_name, "type": account_type, "subtype": None,
        "mask": None, "balance": None, "currency": "USD",
    }
    state.save_state(env, st)
    return item


def import_csv(env: str, path: str | Path, item_id: str,
               account_slug: str, account_name: str,
               account_type: str, mapping: dict,
               opening_balance: Decimal | None = None,
               as_of: str | None = None) -> int:
    """Import a CSV file into the raw log. Returns the row count.

    The file's rows are appended verbatim-as-canonical under the
    synthetic item; with ``opening_balance``, one balance-snapshot
    record is appended as well so the opening-balance policy can
    reconcile the window (same mechanism as Plaid sync).
    """
    rows = parse_rows(path, mapping)
    recs, securities = canonical_records(rows, mapping, item_id,
                                         account_slug, account_type)
    register_csv_item(env, item_id, mapping["source"], account_slug,
                      account_name, account_type)
    snapshots = None
    if opening_balance is not None:
        from .engine import _now
        snapshots = [{
            "record_type": "balance_snapshot",
            "snapshot_id": f"snap-{account_slug}-{_now()}",
            "account_id": account_slug,
            "balance": str(opening_balance),
            "currency": "USD",
            "fetched_at": _now(),
        }]
    txs = [r for k, r in recs if k == "transactions"]
    invs = [r for k, r in recs if k == "investment_transactions"]
    # Depository rows enter as "added" (the payload shape) so the fold
    # treats them exactly like Plaid rows; investment rows use their own
    # envelope key and identity namespace.
    rawlog.append_batch(env, item_id, {"added": txs},
                        endpoint=f"csv:{Path(path).name}",
                        investment_transactions=invs,
                        securities=securities,
                        snapshots=snapshots)
    return len(recs)
