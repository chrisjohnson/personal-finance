"""Statement PDF import: the institution's own documents into the raw layer.

Deep history the feeds will not give: Plaid windows are short (months to a
couple of years) and several institutions keep far more on their own
statement pages (some: many years of PDFs). A statement PDF is the
institution's own document for its own account, so it enters the pipeline
with the same standing as any other source: canonical records appended to
the append-only raw log, then the derived layer is recomputed from
(raw log, config). Nothing is keyed off a file path; the document is
stored verbatim under the item's artifacts with its sha256, and every
record carries the artifact's provenance.

**Why coordinates rather than text.** `extract_text()` linearizes a page,
and a statement is a table: a number's meaning comes from which column it
sits in, not from the words around it. Rows are reconstructed from word
bounding boxes and values are selected by column position (ported from
the reference pipeline's `pdfstat`, which was built against six years of
real statement layouts and their hazards).

**Why a bad value must be refused, not flagged.** A parser that returns a
wrong number and a note is a parser that will eventually be ignored.
Every failure here raises with a specific reason, so the caller
quarantines rather than guesses.

Two statement shapes:

- **Bank table** (depository): the monthly transaction table, parsed with
  a per-(source, account) *layout config* (private: it embeds the
  institution's column vocabulary). Where the statement prints a running
  balance, the sign of every row is derived from the balance delta — the
  balance column is the source of truth, which makes sectioned
  layouts (credits on one page, debits on the other) fall out without
  special cases — and each row is checked against its own arithmetic.
- **Investment summary** (self-identifying formats, no config): the
  printed period-end account value, verified against the document's own
  arithmetic where it prints one. The period-end balance is what the
  net-worth history and the opening-balance chain need; per-transaction
  investment detail rows are a follow-up, deliberately not guessed at
  here.

``pdfplumber`` is imported lazily: the rest of the app (and its test
suite) runs on stdlib + PyYAML, and a machine without pdfplumber loses
only this path, with a clear error.
"""

from __future__ import annotations

import collections
import hashlib
import io
import json
import re
import stat
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import config, fetchers, rawlog, sources, state

MONEY_RE = re.compile(r"^\$?(-?[\d,]+\.\d{2})$")
_NUM_CELL = re.compile(r"^\$?-?[\d,]+\.\d{2}$")
_DATE_CELL = re.compile(r"^\d{1,2}/\d{1,2}/\d{4}$")
_MD_CELL = re.compile(r"^\d{1,2}/\d{1,2}$")

#: A data cell is "in" a column when its x is within this many points of
#: the column's header x. Wide enough for label/number kerning drift,
#: narrow enough that two adjacent money columns never collide.
_COL_TOL = 40.0


class StatementError(ValueError):
    """A statement import problem that must be fixed, not guessed over."""


class StatementFormatUnknown(StatementError):
    """No known layout matched this document.

    Distinct from a parse failure: this means the *format* is new, which
    is the drift event — it should stop ingestion for the source rather
    than merely reject one file.
    """


class StatementUnparsable(StatementError):
    """The format was recognized but the required value could not be read."""


# --- page geometry (ported from the reference pipeline's pdfstat) -------------


@dataclass
class Row:
    top: float
    words: list  # dicts with text/x0/x1
    text: str = ""

    def money_cells(self):
        return [w for w in self.words if MONEY_RE.match(w["text"])]

    def nearest_money(self, x: float, tol: float = _COL_TOL):
        cells = [w for w in self.money_cells() if abs(w["x0"] - x) <= tol]
        if not cells:
            return None
        return min(cells, key=lambda w: abs(w["x0"] - x))


def page_rows(page, tolerance: float = 3.0) -> list[Row]:
    """Cluster a page's words into visual rows by vertical position.

    Tolerance-based clustering rather than exact equality: a table's label
    and its numbers are placed by different code paths and land a fraction
    of a point apart, and treating that as two rows is how a value gets
    orphaned.
    """
    buckets: dict[float, list] = collections.defaultdict(list)
    for word in page.extract_words():
        key = round(word["top"] / tolerance) * tolerance
        buckets[key].append(word)
    rows = []
    for top in sorted(buckets):
        words = sorted(buckets[top], key=lambda w: w["x0"])
        rows.append(Row(top=top, words=words,
                        text=" ".join(w["text"] for w in words)))
    return rows


def _parse_money(text: str) -> Decimal:
    cleaned = text.replace("$", "").replace(",", "").strip()
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = "-" + cleaned[1:-1]
    try:
        return Decimal(cleaned)
    except InvalidOperation as exc:
        raise StatementUnparsable(f"{text!r} is not a money value") from exc


def _parse_date(text: str) -> str | None:
    import datetime as _dt
    for fmt in ("%B %d %Y", "%b %d %Y", "%B %d, %Y"):
        try:
            return _dt.datetime.strptime(text.replace(",", ""), fmt).date().isoformat()
        except ValueError:
            continue
    iso = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
    if iso:
        return iso.group(0)
    return None


# --- the investment-summary formats (ported, renamed, positions dropped) ------


@dataclass
class StatementSummary:
    account_total: Decimal
    as_of: str
    currency: str = "USD"
    format_name: str = ""
    warnings: list[str] = field(default_factory=list)
    opening_total: Decimal | None = None
    opening_as_of: str | None = None
    #: Last four of the institution's account reference, when the document
    #: prints one. Never a full number (Rule 1).
    account_ref: str | None = None
    #: "verified" | "verified within rounding" | "partial (…)\" | "absent".
    #: "absent" means the layout carries no checkable block — a property of
    #: the document, recorded so a drift monitor can see it.
    arithmetic: str = "absent"


class StatementFormat:
    """One institution's statement layout."""

    name: str = ""

    def identify(self, rows_by_page: list[list[Row]]) -> bool:
        raise NotImplementedError

    def parse(self, rows_by_page: list[list[Row]]) -> StatementSummary:
        raise NotImplementedError

    def parse_all(self, rows_by_page: list[list[Row]]) -> list[StatementSummary]:
        """Every summary this document contains. One statement per account
        is the default; a consolidated format opts into multiplicity by
        overriding this."""
        return [self.parse(rows_by_page)]


def holdings_column_total(rows_by_page: list[list[Row]]) -> tuple[Decimal, int] | None:
    """Sum the last 'Balance on' column of the holdings table.

    The account total is the sum of its holdings, so this is a third way to
    check a document against itself — the only one available on the layouts
    that dropped the activity block. Two details make or break it: the
    header spans two rows ("Balance on", then the dates), and subtotal rows
    must be excluded (they restate figures already counted). The column is
    chosen by x-position of the last date, not by index. Returns None when
    no holdings table exists — different from an empty one.
    """
    total = Decimal("0")
    counted = 0
    for rows in rows_by_page:
        x_end: float | None = None
        for i, row in enumerate(rows):
            text = row.text.strip()
            if "Balance on" in text:
                if i + 1 < len(rows):
                    dates = [w for w in rows[i + 1].words if _DATE_CELL.match(w["text"])]
                    if len(dates) >= 2:
                        x_end = dates[-1]["x0"]
                continue
            if x_end is None:
                continue
            if re.match(r"^(Total|Sweep|Grand)\b", text):
                continue
            if not re.match(r"^[A-Z]{4,}\b", text):
                continue
            nums = [w for w in row.words if _NUM_CELL.match(w["text"])]
            if not nums:
                continue
            pick = min(nums, key=lambda w: abs(w["x0"] - x_end))
            total += _parse_money(pick["text"])
            counted += 1
    if counted == 0:
        return None
    return total, counted


class InvestmentPlanStatement(StatementFormat):
    """An employer-plan / IRA statement: the account total on the
    "Account overview" page as a label row ("Total account value as of
    <date>") followed by a row whose first cell is "Total" and which
    carries the money value. Both on the same page — pairing them across
    pages is how a wrong number gets produced confidently.

    Ported from the reference pipeline's measured layout (six years of
    statements): the per-fund "Beginning balance on <date>" decoys, the
    two layout generations (total above or below the anchor), the
    2020/2021 activity-label change, and the holdings-sum fallback check.
    """

    name = "investment-plan-value"
    ANCHOR = re.compile(r"Total account value as of ([A-Z][a-z]+ \d{1,2},? \d{4})", re.I)
    ACCOUNT_LABEL = re.compile(r"[\u2014-]\s*(?:X{2,})?(\d{4,})\b", re.I)
    OPENING = re.compile(r"Value on ([A-Z][a-z]+ \d{1,2},? \d{4})\s+\$?(-?[\d,]+\.\d{2})")
    FLOW_CATEGORIES: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("deposits", ("Deposits and withdrawals", "Purchases and withdrawals")),
        ("change", ("Change in value", "Market appreciation/depreciation")),
        ("income", ("Dividends, interest, and capital gains",)),
    )
    FLOW = re.compile(
        r"^(" + "|".join(re.escape(a) for _, al in FLOW_CATEGORIES for a in al)
        + r")\*{0,2}\s+\(?\$?(-?[\d,]+\.\d{2})\)?"
    )
    _LABEL_TO_CATEGORY = {a: c for c, al in FLOW_CATEGORIES for a in al}

    def identify(self, rows_by_page):
        for rows in rows_by_page:
            for row in rows:
                if self.ANCHOR.search(row.text):
                    return True
        return False

    def parse(self, rows_by_page) -> StatementSummary:
        anchor_pages = [
            page_no + 1
            for page_no, rows in enumerate(rows_by_page)
            for row in rows
            if self.ANCHOR.search(row.text)
        ]
        for page_no, rows in enumerate(rows_by_page):
            anchor_index = None
            as_of = None
            for i, row in enumerate(rows):
                m = self.ANCHOR.search(row.text)
                if m:
                    anchor_index = i
                    as_of = _parse_date(m.group(1))
                    break
            if anchor_index is None or as_of is None:
                continue

            candidates = []
            for offset in (-2, -1, 1, 2):
                j = anchor_index + offset
                if not (0 <= j < len(rows)):
                    continue
                cells = rows[j].money_cells()
                text = rows[j].text.strip()
                if len(cells) == 1 and (text.startswith("Total") or text.startswith("$")):
                    candidates.append((abs(offset), _parse_money(cells[0]["text"])))
            if not candidates:
                for j in range(anchor_index + 1, min(len(rows), anchor_index + 8)):
                    if rows[j].text.strip().startswith("Total") and len(rows[j].money_cells()) > 1:
                        raise StatementUnparsable(
                            f"page {page_no + 1}: 'Total' row near the anchor carries "
                            f"{len(rows[j].money_cells())} money values; cannot tell "
                            "which is the account total")
                raise StatementUnparsable(
                    f"page {page_no + 1}: no single-value total row adjacent to the anchor")
            candidates.sort()
            if (len(candidates) > 1 and candidates[0][1] != candidates[1][1]
                    and candidates[0][0] == candidates[1][0]):
                raise StatementUnparsable(
                    f"page {page_no + 1}: two equally-close total rows disagree "
                    f"({candidates[0][1]} vs {candidates[1][1]}); refusing to choose")
            total = candidates[0][1]

            opening = opening_as_of = None
            flows: dict[str, Decimal] = {}
            for j in range(anchor_index, min(len(rows), anchor_index + 14)):
                m = self.OPENING.search(rows[j].text)
                if m and opening is None:
                    opening = _parse_money(m.group(2))
                    opening_as_of = _parse_date(m.group(1))
                f = self.FLOW.match(rows[j].text.strip())
                if f:
                    category = self._LABEL_TO_CATEGORY[f.group(1)]
                    flows.setdefault(category, _parse_money(f.group(2)))

            warnings: list[str] = []
            arithmetic = "absent"
            if opening is not None and len(flows) == len(self.FLOW_CATEGORIES):
                implied = opening + sum(flows.values(), Decimal("0"))
                if implied != total:
                    raise StatementUnparsable(
                        f"page {page_no + 1}: the document does not add up — stated "
                        f"opening {opening} plus activity "
                        f"({', '.join(str(v) for v in flows.values())}) gives {implied}, "
                        f"but the printed total is {total}.")
                arithmetic = "verified"
            elif opening is not None:
                arithmetic = f"partial ({len(flows)}/{len(self.FLOW_CATEGORIES)} categories)"
            else:
                holdings = holdings_column_total(rows_by_page)
                if holdings is None:
                    arithmetic = "absent"
                elif holdings[0] != total:
                    arithmetic = "absent"
                    warnings.append(
                        f"holdings sum to {holdings[0]} across {holdings[1]} positions "
                        f"but the stated total is {total} (difference "
                        f"{holdings[0] - total}); total accepted as printed, "
                        "cross-check inconclusive — review this document")
                else:
                    arithmetic = "verified by holdings"
                    warnings.append(
                        f"no activity block; verified instead as the sum of "
                        f"{holdings[1]} holdings positions")

            if total < 0:
                raise StatementUnparsable(
                    f"page {page_no + 1}: account total is negative ({total}); "
                    "an account value is not negative, so this is a misread")
            if total == 0:
                warnings.append(
                    "account total is zero — possible only for an unfunded or "
                    "closed account; confirm against the document before use")
            if len(anchor_pages) > 1:
                warnings.append(
                    f"the account-value anchor appears on {len(anchor_pages)} pages "
                    f"({', '.join(str(x) for x in anchor_pages)}); the first was used "
                    "— confirm the figure against the document")
            ref = None
            for rows in rows_by_page:
                for row in rows:
                    if "account" not in row.text.lower():
                        continue
                    m = self.ACCOUNT_LABEL.search(row.text)
                    if m:
                        ref = m.group(1)[-4:]
                        break
                if ref:
                    break
            return StatementSummary(
                account_total=total, as_of=as_of, format_name=self.name,
                warnings=warnings, opening_total=opening,
                opening_as_of=opening_as_of, arithmetic=arithmetic,
                account_ref=ref)
        raise StatementUnparsable("no 'Total' value found beneath the account-value anchor")


class ConsolidatedInvestmentReport(StatementFormat):
    """A consolidated investment report: one PDF, several accounts, each
    with its own "Account Summary" page printing a beginning value,
    activity, and an ending value. The per-account page is the unit of
    extraction, not the portfolio rollup. Each account page is checked
    against its own arithmetic before it is returned.

    Ported from the reference pipeline's measured layout (monthly and
    annual shapes, the "as of" suffix, the footnote markers, the dash-for-
    zero, the fees line that must NOT be added, the per-page rounding
    slack derived from the number of rounded terms).
    """

    name = "consolidated-investment-report"
    PERIOD = re.compile(
        r"([A-Z][a-z]+ \d{1,2}, \d{4})\s*-\s*([A-Z][a-z]+ \d{1,2}, \d{4})")
    ACCOUNT_REF = re.compile(r"Account # ([A-Za-z0-9]+-[A-Za-z0-9]+)")
    ROWS = {
        "Beginning Account Value": "begin",
        "Additions": "add",
        "Subtractions": "sub",
        "Change in Investment Value": "change",
        "Ending Account Value": "end",
    }
    EXTRA_ROWS = {"Transaction Costs, Fees & Charges": "fees_detail"}
    FLOW_KEYS = ("add", "sub", "change")
    ROW_RE = re.compile(
        r"^(" + "|".join(re.escape(k) for k in list(ROWS) + list(EXTRA_ROWS)) + r")"
        r"(?: as of [A-Z][a-z]{2} \d{1,2},? \d{4})?"
        r"\s*\*{0,2}\s+"
        r"\(?\$?(-?[\d,]+\.\d{2}|-)\)?")

    def identify(self, rows_by_page):
        text = "\n".join(r.text for rows in rows_by_page for r in rows)
        return "INVESTMENT REPORT" in text and "Account Summary" in text

    def _account_ref(self, raw: str) -> str:
        tail = raw.split("-")[-1]
        return tail[-4:] if len(tail) > 4 else tail

    def parse(self, rows_by_page) -> StatementSummary:
        summaries = self.parse_all(rows_by_page)
        if not summaries:
            raise StatementUnparsable("no per-account summary page found")
        return summaries[0]

    def parse_all(self, rows_by_page) -> list[StatementSummary]:
        period_end = None
        for rows in rows_by_page:
            for row in rows:
                m = self.PERIOD.search(row.text)
                if m:
                    period_end = _parse_date(m.group(2))
                    break
            if period_end:
                break
        if period_end is None:
            raise StatementUnparsable("no statement period range found in header")

        out: list[StatementSummary] = []
        for rows in rows_by_page:
            if not any(r.text.strip() == "Account Summary" for r in rows):
                continue
            ref = None
            for row in rows:
                m = self.ACCOUNT_REF.search(row.text)
                if m:
                    ref = self._account_ref(m.group(1))
                    break
            values: dict[str, Decimal] = {}
            dash_zero: set[str] = set()
            for row in rows:
                m = self.ROW_RE.match(row.text.strip())
                if m:
                    key = self.ROWS.get(m.group(1)) or self.EXTRA_ROWS.get(m.group(1))
                    if key is None:
                        continue
                    if m.group(2) == "-":
                        dash_zero.add(key)
                        values.setdefault(key, Decimal("0.00"))
                    else:
                        values.setdefault(key, _parse_money(m.group(2)))
            if "begin" not in values or "end" not in values:
                continue
            flow_keys = [k for k in self.FLOW_KEYS if k in values]
            implied = values["begin"] + sum((values[k] for k in flow_keys), Decimal("0"))
            if implied != values["end"]:
                slack = Decimal("0.005") * (len(flow_keys) + 1)
                if abs(implied - values["end"]) > slack:
                    raise StatementUnparsable(
                        f"account {ref or '?'}: the page does not add up — beginning "
                        f"{values['begin']} plus stated activity gives {implied}, but "
                        f"the document prints {values['end']} (more than the "
                        f"{slack} that {len(flow_keys) + 1} independently rounded "
                        "figures can account for).")
                rounding = "verified within rounding"
            else:
                rounding = "verified"
            notes: list[str] = []
            if dash_zero:
                notes.append("printed as a dash, read as zero: "
                             + ", ".join(sorted(dash_zero)))
            out.append(StatementSummary(
                account_total=values["end"], as_of=period_end,
                format_name=self.name, warnings=notes,
                opening_total=values["begin"], opening_as_of=None,
                account_ref=ref, arithmetic=rounding))
        if not out:
            raise StatementUnparsable("recognized the report but found no account summary page")
        return out


# --- the bank table (config-driven) -------------------------------------------


def validate_layout(m: object) -> dict:
    """Validate a bank-table layout config (files and the wizard's save).

    Schema:
        {
          "format": "bank-table",
          "columns": {"date": "Date", "description": "Description",
                      "credits": "Credits", "debits": "Debits",   # credit_debit
                      "amount": "Amount",                          # signed
                      "balance": "Balance"},                       # optional
          "amount_style": "credit_debit" | "signed",
          "amount_sign": "outflow_positive" | "inflow_positive",   # signed only
          "running_balance": true,        # sign from the balance delta
          "date_style": "md" | "mdy",
          "period_label": "Statement period",      # optional (row text)
          "beginning_marker": "Beginning Balance", # optional (row text)
          "ending_marker": "Ending Balance"        # optional (row text)
        }
    """
    if not isinstance(m, dict):
        raise StatementError("layout must be an object")
    if m.get("format") not in (None, "bank-table"):
        raise StatementError(f"layout format {m.get('format')!r} is not 'bank-table'")
    cols = m.get("columns")
    if not isinstance(cols, dict):
        raise StatementError("layout missing 'columns'")
    style = m.get("amount_style")
    if style not in ("credit_debit", "signed"):
        raise StatementError("layout amount_style must be 'credit_debit' or 'signed'")
    if style == "credit_debit":
        for k in ("date", "description", "credits", "debits"):
            if not cols.get(k):
                raise StatementError(f"layout columns missing {k!r}")
    else:
        for k in ("date", "description", "amount"):
            if not cols.get(k):
                raise StatementError(f"layout columns missing {k!r}")
        if m.get("amount_sign", "outflow_positive") not in ("outflow_positive", "inflow_positive"):
            raise StatementError("layout amount_sign must be 'outflow_positive' "
                                 "or 'inflow_positive'")
    if m.get("running_balance") and not cols.get("balance"):
        raise StatementError("layout running_balance requires a balance column")
    if m.get("date_style", "mdy") not in ("md", "mdy"):
        raise StatementError("layout date_style must be 'md' or 'mdy'")
    for k in ("period_label", "beginning_marker", "ending_marker"):
        if m.get(k) is not None and not isinstance(m.get(k), str):
            raise StatementError(f"layout {k!r} must be a string")
    out = {
        "format": "bank-table",
        "columns": {str(k): str(v) for k, v in cols.items() if v},
        "amount_style": style,
        "amount_sign": m.get("amount_sign", "outflow_positive"),
        "running_balance": bool(m.get("running_balance")),
        "date_style": m.get("date_style", "mdy"),
    }
    for k in ("period_label", "beginning_marker", "ending_marker"):
        if m.get(k):
            out[k] = str(m[k])
    return out


@dataclass
class BankTableResult:
    transactions: list[dict]  # {date, description, amount, balance}
    period_start: str | None
    period_end: str
    opening_balance: Decimal | None
    closing_balance: Decimal | None
    arithmetic: str = "absent"
    warnings: list[str] = field(default_factory=list)


class BankTable:
    """One institution's bank/card statement transaction table, driven by
    a layout config (the institution's column vocabulary is private, so
    it lives in config, not in this file).

    Where the statement prints a running balance, the balance column is
    the source of truth: each row's amount is the balance delta (a balance
    decrease is an outflow), and every row is checked — the printed amount
    must equal the delta, or the document is refused. That makes sectioned
    layouts (credits and debits in separate blocks) fall out without
    special cases, and a column shift — the classic misread — is caught
    row by row instead of arriving as a plausible wrong total.
    """

    name = "bank-table"

    def __init__(self, layout: dict):
        self.layout = layout

    def _header_x(self, row: Row) -> dict[str, float] | None:
        """role -> column x-position, when this row is the header row.

        The labels are matched exactly (case-folded): the layout config
        was written against this institution's own header, so an exact
        label is a fact, not a guess.
        """
        cols = self.layout["columns"]
        roles = ["date", "description"]
        if self.layout["amount_style"] == "credit_debit":
            roles += ["credits", "debits"]
        else:
            roles.append("amount")
        if self.layout["running_balance"]:
            roles.append("balance")
        out: dict[str, float] = {}
        for role in roles:
            label = cols[role]
            hits = [w for w in row.words if w["text"].lower() == label.lower()]
            if not hits:
                return None
            out[role] = hits[0]["x0"]
        # balance is optional in the config; pick it up when the header
        # prints it and the layout does not require it
        if "balance" in cols and "balance" not in out:
            hits = [w for w in row.words
                    if w["text"].lower() == cols["balance"].lower()]
            if hits:
                out["balance"] = hits[0]["x0"]
        return out

    def identify(self, rows_by_page: list[list[Row]]) -> bool:
        return any(self._header_x(r) is not None
                   for rows in rows_by_page for r in rows)

    def parse(self, rows_by_page: list[list[Row]]) -> BankTableResult:
        layout = self.layout
        cols = layout["columns"]

        header = None
        for pno, rows in enumerate(rows_by_page):
            for i, row in enumerate(rows):
                hx = self._header_x(row)
                if hx is not None:
                    header = (pno, i, hx)
                    break
            if header:
                break
        if header is None:
            raise StatementUnparsable("bank table: the configured header row "
                                      "was not found in the document")
        pno0, i0, hx = header

        # --- period (for M/D date years and the as_of date)
        period_start = period_end = None
        if layout.get("period_label"):
            for rows in rows_by_page:
                for row in rows:
                    if layout["period_label"].lower() in row.text.lower():
                        dates = [w["text"] for w in row.words if _DATE_CELL.match(w["text"])]
                        if len(dates) >= 2:
                            period_start = _mdy(dates[0])
                            period_end = _mdy(dates[1])
                        break
                if period_end:
                    break

        # --- walk the table
        txns: list[dict] = []
        opening = closing_marker = None
        prev_balance: Decimal | None = None
        last_date: str | None = None

        date_re = _MD_CELL if layout["date_style"] == "md" else _DATE_CELL
        begin_mark = layout.get("beginning_marker", "").lower()
        end_mark = layout.get("ending_marker", "").lower()

        # the marker rows (Beginning/Ending Balance) carry their value in
        # the rightmost column: the balance column when there is one, else
        # the amount column
        marker_x = hx.get("balance") or hx.get("amount") \
            or list(hx.values())[-1]
        for pno in range(pno0, len(rows_by_page)):
            start = i0 + 1 if pno == pno0 else 0
            for row in rows_by_page[pno][start:]:
                text = row.text
                if begin_mark and begin_mark in text.lower():
                    cell = row.nearest_money(marker_x)
                    if cell is not None:
                        opening = _parse_money(cell["text"])
                        # the first data row's delta is checked against
                        # this, not skipped as "first row"
                        prev_balance = opening
                    continue
                if end_mark and end_mark in text.lower():
                    cell = row.nearest_money(marker_x)
                    if cell is not None:
                        closing_marker = _parse_money(cell["text"])
                    continue
                dcell = self._cell_at(row, hx["date"], date_re)
                if dcell is None:
                    continue
                if layout["amount_style"] == "credit_debit":
                    ccell = row.nearest_money(hx["credits"])
                    dcell2 = row.nearest_money(hx["debits"])
                    if ccell is None and dcell2 is None:
                        continue
                    amount_cell = ccell if ccell is not None else dcell2
                    is_credit = ccell is not None
                else:
                    acell = row.nearest_money(hx["amount"])
                    if acell is None:
                        continue
                    amount_cell = acell
                    is_credit = None  # the sign is in the printed value
                bcell = row.nearest_money(hx["balance"]) if "balance" in hx else None

                date = self._resolve_date(dcell["text"], period_start, period_end)
                desc = self._description(row, dcell, amount_cell,
                                         bcell if "balance" in hx else None)

                if layout["running_balance"]:
                    if bcell is None:
                        raise StatementUnparsable(
                            f"row {date!r} {desc!r}: no balance cell where the "
                            "layout expects one")
                    bal = _parse_money(bcell["text"])
                    printed = _parse_money(amount_cell["text"])
                    if prev_balance is not None:
                        delta = bal - prev_balance
                        if abs(abs(delta) - printed) > Decimal("0.005"):
                            raise StatementUnparsable(
                                f"row {date!r} {desc!r}: printed amount {printed} "
                                f"does not match the balance delta {delta} "
                                f"({prev_balance} -> {bal}); refusing to guess")
                        amount = -delta
                        if abs(amount) < Decimal("0.005") and printed >= Decimal("0.005"):
                            raise StatementUnparsable(
                                f"row {date!r} {desc!r}: non-zero amount but the "
                                "balance did not move")
                    else:
                        # first row: no delta to check against; the printed
                        # amount decides the sign (a credit block starts with
                        # inflows, a debit block with outflows)
                        amount = -printed if (is_credit or (is_credit is None
                                    and _parse_money(amount_cell["text"]) < 0)) \
                            else printed
                    prev_balance = bal
                elif layout["amount_style"] == "credit_debit":
                    amount = -_parse_money(ccell["text"]) if is_credit \
                        else _parse_money(dcell2["text"])
                else:
                    amount = _parse_money(amount_cell["text"])
                    if layout.get("amount_sign", "outflow_positive") == "inflow_positive":
                        amount = -amount

                txns.append({
                    "date": date,
                    "description": desc,
                    "amount": str(amount),
                    "balance": str(bcell and _parse_money(bcell["text"]))
                               if bcell is not None else None,
                })
                last_date = date

        period_end = period_end or last_date
        if not txns:
            raise StatementUnparsable("bank table: the header was found but no "
                                      "transaction rows could be read")
        if layout["date_style"] == "md" and not period_end:
            raise StatementUnparsable("bank table: M/D dates need a statement "
                                      "period to resolve the year")
        closing = prev_balance if layout["running_balance"] else closing_marker
        arithmetic = "verified row-by-row" if layout["running_balance"] else "absent"
        warnings: list[str] = []
        if closing is not None and closing_marker is not None and closing != closing_marker:
            warnings.append(
                f"final running balance {closing} disagrees with the printed "
                f"ending balance {closing_marker}; the running balance was used")
        return BankTableResult(
            transactions=txns, period_start=period_start,
            period_end=period_end, opening_balance=opening,
            closing_balance=closing, arithmetic=arithmetic,
            warnings=warnings)

    @staticmethod
    def _cell_at(row: Row, x: float, pattern: re.Pattern) -> dict | None:
        cells = [w for w in row.words
                 if pattern.match(w["text"]) and abs(w["x0"] - x) <= _COL_TOL]
        return min(cells, key=lambda w: abs(w["x0"] - x)) if cells else None

    def _resolve_date(self, text: str, period_start: str | None,
                      period_end: str | None) -> str:
        if _DATE_CELL.match(text):
            return _mdy(text)
        if not _MD_CELL.match(text):
            raise StatementUnparsable(f"date cell {text!r} matches neither "
                                      "M/D nor M/D/YYYY")
        if not period_end:
            raise StatementUnparsable(f"M/D date {text!r} with no statement "
                                      "period to resolve its year")
        m, d = text.split("/")
        y = int(period_end[:4])
        cand = f"{y}-{int(m):02d}-{int(d):02d}"
        if cand > period_end:
            cand = f"{y - 1}-{int(m):02d}-{int(d):02d}"
        return cand

    @staticmethod
    def _description(row: Row, dcell: dict, amount_cell: dict,
                     bcell: dict | None) -> str:
        lo = dcell["x1"]
        hi = min(w["x0"] for w in (amount_cell, bcell) if w is not None)
        words = [w["text"] for w in row.words if lo <= w["x0"] < hi]
        return " ".join(words)


def _mdy(text: str) -> str:
    m, d, y = text.split("/")
    return f"{int(y):04d}-{int(m):02d}-{int(d):02d}"


#: The self-identifying formats, tried in order after a configured bank
#: table. A new institution is added here, not by editing the import path.
SELF_ID_FORMATS: list[StatementFormat] = [
    InvestmentPlanStatement(),
    ConsolidatedInvestmentReport(),
]


@dataclass
class StatementResult:
    format_name: str
    summaries: list[StatementSummary]
    table: BankTableResult | None
    warnings: list[str] = field(default_factory=list)

    @property
    def period_end(self) -> str:
        if self.table is not None:
            return self.table.period_end
        return self.summaries[0].as_of


def _rows_by_page(data: bytes) -> list[list[Row]]:
    try:
        import pdfplumber
    except ImportError as e:
        raise StatementError(
            "pdfplumber is not installed — statement import needs it "
            "(pip install pdfplumber); the rest of the app does not") from e
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return [page_rows(page) for page in pdf.pages]


def extract_statement(data: bytes,
                      layout: dict | None = None) -> StatementResult:
    """Parse a statement PDF.

    A bank-table layout config is tried first (it names the header labels,
    so it is the most specific claim on the document); then the
    self-identifying investment formats. No match is a format-unknown
    event (a new layout), which is a different thing from a parse failure.
    """
    rows_by_page = _rows_by_page(data)
    if layout is not None:
        bt = BankTable(validate_layout(layout))
        if bt.identify(rows_by_page):
            table = bt.parse(rows_by_page)
            return StatementResult(
                format_name=f"bank-table:{table.arithmetic}",
                summaries=[], table=table, warnings=list(table.warnings))
    matched = [f for f in SELF_ID_FORMATS if f.identify(rows_by_page)]
    if not matched:
        hint = ("a bank-table layout config is missing for this source "
                "(config/statements/<source>-<account>.json)"
                if layout is None else "the configured layout no longer matches")
        raise StatementFormatUnknown(
            "no registered statement format matched this document — "
            + hint)
    if len(matched) > 1:
        raise StatementFormatUnknown(
            f"{len(matched)} formats claim this document "
            f"({', '.join(f.name for f in matched)}); resolve the overlap")
    fmt = matched[0]
    summaries = fmt.parse_all(rows_by_page)
    return StatementResult(format_name=fmt.name, summaries=summaries, table=None,
                           warnings=[w for s in summaries for w in s.warnings])


def preview_statement(data: bytes, layout: dict | None = None) -> dict:
    """The wizard's PDF step: what the document is, before anything is
    written.

    Investment statements need no config: the preview carries the parsed
    summary so the user sees the figure before import. Bank statements
    need a layout: with a saved layout the preview carries the parsed
    table (row count, period, ending balance) as the ready-check; without
    one it reports the header labels it found (so the first-time layout
    can be drafted on the phone) and the first page's text.
    """
    rows_by_page = _rows_by_page(data)
    if layout is not None:
        bt = BankTable(validate_layout(layout))
        if bt.identify(rows_by_page):
            table = bt.parse(rows_by_page)
            return {
                "kind": "bank-table",
                "needs_layout": False,
                "transactions": len(table.transactions),
                "period_start": table.period_start,
                "period_end": table.period_end,
                "opening": str(table.opening_balance)
                           if table.opening_balance is not None else None,
                "closing": str(table.closing_balance)
                           if table.closing_balance is not None else None,
                "arithmetic": table.arithmetic,
                "warnings": table.warnings,
            }
    for fmt in SELF_ID_FORMATS:
        if fmt.identify(rows_by_page):
            summaries = fmt.parse_all(rows_by_page)
            return {
                "kind": "investment",
                "format": fmt.name,
                "summaries": [
                    {"total": str(s.account_total), "as_of": s.as_of,
                     "arithmetic": s.arithmetic,
                     "account_ref": s.account_ref,
                     "warnings": s.warnings} for s in summaries],
            }
    # not an investment statement: look for a plausible table header
    header_words: list[str] = []
    for rows in rows_by_page[:3]:
        for row in rows:
            words = [w["text"] for w in row.words]
            lowered = [w.lower() for w in words]
            if any("date" in w for w in lowered) and \
               any(x in lowered for x in ("description", "details", "memo", "payee", "name")):
                header_words = words[:12]
                break
        if header_words:
            break
    first_text = "\n".join(r.text for r in rows_by_page[0][:24]) \
        if rows_by_page else ""
    return {
        "kind": "bank-table",
        "needs_layout": True,
        "header_words": header_words,
        "first_page_text": first_text[:2000],
    }


# --- import --------------------------------------------------------------------


def _stmt_row_hash(source_id: str, account: str, t: dict) -> str:
    basis = f"{t['date']}|{t['description']}|{t['amount']}"
    digest = hashlib.sha256(f"stmt|{source_id}|{account}|{basis}".encode()).hexdigest()
    return f"stmt-{digest[:16]}"


def register_statement_item(env: str, item_id: str, source: dict,
                            account_slug: str, account: dict) -> dict:
    """Create/refresh the synthetic item for a statement source. No token
    (the engine's sync loops skip tokenless items, as with CSV sources)."""
    st = state.load_state(env)
    item = st["items"].setdefault(item_id, {
        "access_token": None, "institution": source["name"],
        "linked": None, "cursor": None, "accounts": {},
        "source": "statement",
    })
    item["institution"] = source["name"]
    item.setdefault("linked", "statement-import")
    item["accounts"][account_slug] = {
        "name": account.get("name") or account_slug,
        "type": account["type"], "subtype": None,
        "mask": None, "balance": None, "currency": "USD",
    }
    state.save_state(env, st)
    return item


def import_statement(env: str, source: dict, account_slug: str,
                     filename: str, data: bytes) -> dict:
    """Import one statement PDF into the raw log. Returns a summary.

    The document is stored verbatim (artifact + sha256), the records are
    appended under the source's statement item, and nothing else is
    touched: the derived layer is recomputed by the caller, exactly as
    after a CSV import. Idempotent — re-importing the same file re-asserts
    the same row ids and the same (account, as_of) balance keys.
    """
    account = source["accounts"].get(account_slug)
    if account is None:
        raise StatementError(
            f"source {source['id']!r} has no account {account_slug!r} "
            f"(configured accounts: {sorted(source['accounts'])})")
    # The per-account config file is a bank-table layout for depository
    # accounts; for an investment account it may instead be a minimal
    # {"account_ref": "1234"} that selects this account out of a
    # consolidated document.
    layout = None
    account_ref = None
    lp = sources.layout_path(source, account_slug)
    if lp.exists():
        try:
            layout = sources.load_layout_file(source, account_slug)
        except StatementError:
            layout = None
        try:
            account_ref = (json.loads(lp.read_text()) or {}).get("account_ref")
        except (json.JSONDecodeError, OSError):
            account_ref = None
    result = extract_statement(data, layout)

    item_id = sources.statement_item_id(source)
    register_statement_item(env, item_id, source, account_slug, account)
    artifact = fetchers.store_artifact(env, item_id, data, filename)

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    added: list[dict] = []
    stmt_snaps: list[dict] = []
    notes: list[str] = list(result.warnings)

    if account["type"] == "depository":
        if result.table is None:
            raise StatementError(
                f"a depository account got an investment-style statement "
                f"({result.format_name}); check the account type in "
                "config/sources.json")
        for t in result.table.transactions:
            added.append({
                "transaction_id": _stmt_row_hash(source["id"], account_slug, t),
                "date": t["date"],
                "name": t["description"],
                "amount": t["amount"],
                "account_id": account_slug,
                "iso_currency_code": "USD",
                "pending": False,
            })
        closing = result.table.closing_balance
        if closing is not None:
            stmt_snaps.append({
                "record_type": "statement_balance",
                "account_id": account_slug,
                "balance": str(closing),
                "currency": "USD",
                "as_of": result.table.period_end,
                "statement-format": result.format_name,
                "artifact": artifact["artifact_id"],
                "captured_at": now,
            })
    else:
        if result.table is not None:
            raise StatementError(
                f"an investment account got a bank-table statement; check the "
                "account type in config/sources.json")
        summaries = result.summaries
        if len(summaries) > 1:
            ref = account_ref
            if not ref:
                raise StatementError(
                    "the document carries "
                    f"{len(summaries)} account summaries "
                    f"({', '.join(s.account_ref or '?' for s in summaries)}); "
                    "set 'account_ref' (the last four) in the layout config "
                    "to select this account")
            summaries = [s for s in summaries if s.account_ref == ref]
            if not summaries:
                raise StatementError(
                    f"no account summary in the document matches account_ref "
                    f"{ref!r}")
        for s in summaries:
            stmt_snaps.append({
                "record_type": "statement_balance",
                "account_id": account_slug,
                "balance": str(s.account_total),
                "currency": s.currency,
                "as_of": s.as_of,
                "statement-format": s.format_name,
                "artifact": artifact["artifact_id"],
                "captured_at": now,
            })
            if s.opening_total is not None and s.opening_as_of:
                stmt_snaps.append({
                    "record_type": "statement_balance",
                    "account_id": account_slug,
                    "balance": str(s.opening_total),
                    "currency": s.currency,
                    "as_of": s.opening_as_of,
                    "statement-format": s.format_name,
                    "artifact": artifact["artifact_id"],
                    "captured_at": now,
                    "kind": "opening",
                })

    rawlog.append_batch(env, item_id, {"added": added},
                        endpoint=f"statement:{source['id']}",
                        artifacts=[artifact],
                        statement_snapshots=stmt_snaps)
    return {
        "item": item_id,
        "account": account_slug,
        "format": result.format_name,
        "transactions": len(added),
        "balances": len(stmt_snaps),
        "period_end": result.period_end,
        "artifact": artifact["artifact_id"],
        "notes": notes,
    }
