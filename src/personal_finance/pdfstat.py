"""Statement PDF extraction: locate a printed total, verify it, refuse it otherwise.

This module exists to answer one narrow question — *what was the account worth at
the end of this period, according to the institution's own document* — because
that single number is what §9.7 balance assertions need and what no aggregator
feed provides. It is deliberately not a general PDF parser.

**Why coordinates rather than text.** `extract_text()` linearizes a page, and a
statement is a table: the number's meaning comes from which column it sits in,
not from the words around it. Vanguard's workplace-plan statements make this
concrete — `Beginning balance on <date>` appears once *per fund*, five or more
times per document, so a text regex returns a confident wrong figure roughly four
times out of five. Rows are therefore reconstructed from word bounding boxes and
values are selected by column position.

**Why the anchor is a label and not a position.** Page geometry was identical
across 6.7 years of statements while content varied wildly. Institution-authored
label text ("Total account value as of") is the durable signal; coordinates are
only used *within* the region a label opens.

**Why a bad value must be refused, not flagged.** A parser that returns a wrong
number and a note is a parser that will eventually be ignored. Every failure here
raises with a specific reason, so the caller quarantines rather than guesses.
"""

from __future__ import annotations

import collections
import datetime
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

MONEY_RE = re.compile(r"^\$?(-?[\d,]+\.\d{2})$")


class StatementFormatUnknown(Exception):
    """No known layout matched this document.

    Distinct from a parse failure: this means the *format* is new, which is the
    event the drift monitor exists to catch, and it should stop ingestion for the
    source rather than merely reject one file.
    """


class StatementUnparsable(Exception):
    """The format was recognized but the required value could not be read."""


@dataclass
class Row:
    top: float
    words: list  # dicts with text/x0/x1
    text: str = ""

    def money_cells(self):
        return [w for w in self.words if MONEY_RE.match(w["text"])]

    def nearest_money(self, x: float):
        cells = self.money_cells()
        if not cells:
            return None
        return min(cells, key=lambda w: abs(w["x0"] - x))


def page_rows(page, tolerance: float = 3.0) -> list[Row]:
    """Cluster a page's words into visual rows by vertical position.

    Tolerance-based clustering rather than exact equality: a table's label and its
    numbers are placed by different code paths and land a fraction of a point
    apart, and treating that as two rows is how a value gets orphaned.
    """
    buckets: dict[float, list] = collections.defaultdict(list)
    for word in page.extract_words():
        key = round(word["top"] / tolerance) * tolerance
        buckets[key].append(word)
    rows = []
    for top in sorted(buckets):
        words = sorted(buckets[top], key=lambda w: w["x0"])
        rows.append(Row(top=top, words=words, text=" ".join(w["text"] for w in words)))
    return rows


@dataclass
class StatementSummary:
    account_total: Decimal
    as_of: str
    currency: str = "USD"
    format_name: str = ""
    warnings: list[str] = field(default_factory=list)
    #: The opening balance, when the document prints one. This is what makes the
    #: cross-document chain check possible (§9.7 layer 2): without it, a wrong
    #: total is only detectable against the *next* statement.
    opening_total: Decimal | None = None
    opening_as_of: str | None = None

    def as_record(self, doc_id: str, account_slug: str | None) -> dict:
        """A T1 `statement-summary` record (§8).

        `period-end` is the date §9.7 asserts against. `period-start` is required
        by the schema and is only known when the document states an opening
        balance; a statement printing only a closing figure does not get one
        invented for it, so the caller supplies it from the registry record.
        """
        record = {
            "record-id": f"{doc_id}:summary",
            "type": "statement-summary",
            "source-doc": doc_id,
            "as-of": self.as_of,
            "period-end": self.as_of,
            "closing-balance": str(self.account_total),
            "balance-kind": "period-end",
            "currency": self.currency,
            "statement-format": self.format_name,
        }
        if self.opening_as_of:
            record["period-start"] = self.opening_as_of
        if self.opening_total is not None:
            record["opening-balance"] = str(self.opening_total)
        if account_slug:
            record["account-slug"] = account_slug
        if self.warnings:
            record["note"] = "; ".join(self.warnings)
        return record


class StatementFormat:
    """One institution's statement layout."""

    name: str = ""

    def identify(self, rows_by_page: list[list[Row]]) -> bool:
        raise NotImplementedError

    def parse(self, rows_by_page: list[list[Row]]) -> StatementSummary:
        raise NotImplementedError


def _parse_money(text: str) -> Decimal:
    cleaned = text.replace("$", "").replace(",", "").strip()
    if cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = "-" + cleaned[1:-1]
    try:
        return Decimal(cleaned)
    except InvalidOperation as exc:
        raise StatementUnparsable(f"{text!r} is not a money value") from exc


def _parse_date(text: str) -> str | None:
    for fmt in ("%B %d %Y", "%b %d %Y", "%B %d, %Y"):
        try:
            return datetime.datetime.strptime(text.replace(",", ""), fmt).date().isoformat()
        except ValueError:
            continue
    iso = re.search(r"(\d{4})-(\d{2})-(\d{2})", text)
    if iso:
        return iso.group(0)
    return None


class VanguardWorkplacePlan(StatementFormat):
    """Vanguard employer-plan / IRA quarterly and monthly statements.

    The account total lives on the "Account overview" page as a label row
    ("Total account value as of <date>") followed by a row whose first cell is
    "Total" and which carries the money value. Both must be on the same page;
    pairing them across pages is how a wrong number gets produced confidently.
    """

    name = "vanguard-workplace-plan"
    ANCHOR = re.compile(r"Total account value as of ([A-Z][a-z]+ \d{1,2},? \d{4})", re.I)

    def identify(self, rows_by_page):
        for rows in rows_by_page:
            for row in rows:
                if self.ANCHOR.search(row.text):
                    return True
        return False

    #: A row that states the balance at the start of the period. Present in the
    #: layout used from mid-2023; absent from the earlier one.
    OPENING = re.compile(r"Value on ([A-Z][a-z]+ \d{1,2},? \d{4})\s+\$([\d,]+\.\d{2})")

    def parse(self, rows_by_page) -> StatementSummary:
        # Count every anchor in the document before committing to one. In the
        # measured corpus exactly one document repeats the anchor on two pages
        # with two different values; taking the first happened to be right, and
        # "happened to be right" is not a property worth relying on. Surfaced as
        # a warning rather than a refusal, because refusing would discard a
        # correct extraction — the opposite of what a check is for.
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

            # The printed total sits either immediately above or immediately
            # below the anchor, depending on which layout generation produced the
            # document — both observed in six years of real statements. Searching
            # a narrow window and requiring a single money cell keeps the choice
            # structural rather than a guess: if two candidates sit at equal
            # distance with different values, that is ambiguity and it is refused.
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
                            "which is the account total"
                        )
                raise StatementUnparsable(
                    f"page {page_no + 1}: no single-value total row adjacent to the anchor"
                )
            candidates.sort()
            if len(candidates) > 1 and candidates[0][1] != candidates[1][1] and candidates[0][0] == candidates[1][0]:
                raise StatementUnparsable(
                    f"page {page_no + 1}: two equally-close total rows disagree "
                    f"({candidates[0][1]} vs {candidates[1][1]}); refusing to choose"
                )
            total = candidates[0][1]

            opening = opening_as_of = None
            for j in range(anchor_index, min(len(rows), anchor_index + 12)):
                m = self.OPENING.search(rows[j].text)
                if m:
                    opening = _parse_money(m.group(2))
                    opening_as_of = _parse_date(m.group(1))
                    break

            warnings: list[str] = []
            if total < 0:
                raise StatementUnparsable(
                    f"page {page_no + 1}: account total is negative ({total}); "
                    "an account value is not negative, so this is a misread"
                )
            if total == 0:
                warnings.append(
                    "account total is zero — possible only for an unfunded or "
                    "closed account; confirm against the document before use"
                )
            if len(anchor_pages) > 1:
                warnings.append(
                    f"the account-value anchor appears on {len(anchor_pages)} pages "
                    f"({', '.join(str(x) for x in anchor_pages)}); the first was used "
                    "— confirm the figure against the document"
                )
            return StatementSummary(
                account_total=total, as_of=as_of, format_name=self.name,
                warnings=warnings, opening_total=opening, opening_as_of=opening_as_of,
            )
        raise StatementUnparsable("no 'Total' value found beneath the account-value anchor")


#: Formats tried in order. A new institution is added here, not by editing the
#: extraction path — the point of the registry is that adding a format cannot
#: change how an existing one behaves.
FORMATS: list[StatementFormat] = [VanguardWorkplacePlan()]


def extract(path: Path, formats: list[StatementFormat] | None = None) -> StatementSummary:
    """Read one statement PDF and return its account total.

    Raises `StatementFormatUnknown` when no registered layout matches — the
    signal that a source changed its documents — and `StatementUnparsable` when
    a recognized layout yields an unreadable or implausible value.
    """
    import pdfplumber

    formats = formats or FORMATS
    with pdfplumber.open(str(path)) as pdf:
        rows_by_page = [page_rows(page) for page in pdf.pages]

    matched = [f for f in formats if f.identify(rows_by_page)]
    if not matched:
        raise StatementFormatUnknown(
            f"{path.name}: no registered statement format matched. Either this is "
            "a new layout or the institution changed one — see §7.1 and the drift "
            "monitor (layer 3)."
        )
    if len(matched) > 1:
        raise StatementFormatUnknown(
            f"{path.name}: {len(matched)} formats claim this document "
            f"({', '.join(f.name for f in matched)}); resolve the overlap rather "
            "than taking the first."
        )
    return matched[0].parse(rows_by_page)


def extract_all(paths, formats=None) -> dict:
    """Batch extraction with per-file isolation.

    Returns {path: StatementSummary | Exception}. One unreadable document must
    not abort a run over hundreds — but the exceptions are returned rather than
    swallowed, because the aggregate failure rate is the drift signal.
    """
    out = {}
    for path in paths:
        try:
            out[path] = extract(path, formats)
        except (StatementFormatUnknown, StatementUnparsable) as exc:
            out[path] = exc
    return out
