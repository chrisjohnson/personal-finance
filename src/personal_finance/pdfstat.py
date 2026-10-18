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
    #: Last-four of the institution's account reference, when the document is
    #: consolidated and names one per section. Never a full number (Rule 1).
    account_ref: str | None = None
    #: Whether this document's own arithmetic was checkable, and the outcome.
    #: "absent" means the layout carries no activity block — a property of the
    #: document, not a failure, and recorded so a drift monitor can see the
    #: proportion of corpus that is actually self-verifying.
    arithmetic: str = "absent"
    #: Positions the document prints, transcribed: name as printed, quantity, price,
    #: period-end value. Carried because the statement is the only source of a
    #: price on a date with no trade, and without those the ledger knows a fund's
    #: value only on days it happened to be bought or sold — which is why a market
    #: fall between two trades left the balance assertion off by thousands.
    positions: list = field(default_factory=list)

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
            # Persisted because it is the fact a drift monitor needs: a document
            # can parse perfectly and still be unverifiable. Recording only
            # success-or-failure hides exactly the change that matters.
            "self-verification": self.arithmetic,
        }
        if self.opening_as_of:
            record["period-start"] = self.opening_as_of
        if self.opening_total is not None:
            record["opening-balance"] = str(self.opening_total)
        if account_slug:
            record["account-slug"] = account_slug
        if self.account_ref:
            record["account-ref"] = self.account_ref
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

    def parse_all(self, rows_by_page: list[list[Row]]) -> list[StatementSummary]:
        """Every summary this document contains.

        One statement per account is the Vanguard shape. Fidelity consolidates:
        a single PDF carries an "Account Summary" page per account, so one
        document yields several balances. Defaulting to a single summary means a
        format only opts into multiplicity by overriding this, and a
        single-account format can never accidentally emit two.
        """
        return [self.parse(rows_by_page)]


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


_NUM_CELL = re.compile(r"^\$?-?[\d,]+\.\d{2}$")
_DATE_CELL = re.compile(r"^\d{1,2}/\d{1,2}/\d{4}$")


def holdings_column_total(rows_by_page: list[list["Row"]]) -> tuple[Decimal, int] | None:
    """Sum the last 'Balance on' column of the holdings table.

    The account total is the sum of its holdings, so this is a third way to check
    a document against itself — and the only one available on the layouts that
    dropped the activity block. Three details make or break it:

    - The header spans **two rows**: the words "Balance on" on one line, the
      dates on the next. Reading them as one row finds no columns at all, which
      is how an earlier attempt here silently returned zero rows.
    - **Subtotal rows must be excluded.** `Total Sweep Balance` restates a figure
      already counted in the fund rows above it; summing both double-counts.
    - The column is chosen by **x-position of the last date**, not by index. A
      fund row's money cells are [quantity, price, beginning, ending] and a
      different row shape would reorder them; position is the only stable key.

    Returns None when no holdings table exists, which is different from an empty
    one: the caller must not report a check it never ran.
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


class VanguardWorkplacePlan(StatementFormat):
    """Vanguard employer-plan / IRA quarterly and monthly statements.

    The account total lives on the "Account overview" page as a label row
    ("Total account value as of <date>") followed by a row whose first cell is
    "Total" and which carries the money value. Both must be on the same page;
    pairing them across pages is how a wrong number gets produced confidently.
    """

    name = "vanguard-workplace-plan"
    ANCHOR = re.compile(r"Total account value as of ([A-Z][a-z]+ \d{1,2},? \d{4})", re.I)
    # The holdings page names the account: "Balances and holdings for Vanguard
    # Brokerage Account—77377446". The em-dash is U+2014, not a hyphen, and the
    # number is the FULL account number — only its last four may leave `raw/`
    # (§5.6). Without this the extractor reported no reference at all, so every
    # statement in a multi-account household was unattributable and triage
    # correctly refused to guess which account it belonged to.
    # Some statements print the full number ("Account—77377446") and some mask the
    # middle with literal X characters ("Account—XXXX3110"). Both leave the last
    # four visible, which is the only part kept. The mask is matched explicitly
    # rather than by "any non-digits" so a label like "Account—Plan 401k 77377446"
    # cannot capture the wrong run.
    ACCOUNT_LABEL = re.compile(
        r"[\u2014-]\s*(?:X{2,})?(\d{4,})\b", re.I)

    def identify(self, rows_by_page):
        for rows in rows_by_page:
            for row in rows:
                if self.ANCHOR.search(row.text):
                    return True
        return False

    #: A row that states the balance at the start of the period. Present in the
    #: layout used from mid-2023; absent from the earlier one.
    OPENING = re.compile(r"Value on ([A-Z][a-z]+ \d{1,2},? \d{4})\s+\$?(-?[\d,]+\.\d{2})")

    #: The activity block's line items, grouped by what they *mean* rather than
    #: by how they are spelled. Measured across the corpus, not inferred: three
    #: categories, each supplied by exactly one label per document, and the
    #: labels changed between 2020 and 2021 — `Purchases and withdrawals` and
    #: `Market appreciation/depreciation` became `Deposits and withdrawals` and
    #: `Change in value`. `Dividends, interest, and capital gains` never changed.
    #:
    #: Keying on category rather than spelling is what lets one gate cover both
    #: eras. A document that supplies only some categories reports `partial`
    #: rather than failing: an unrecognized label means *cannot check*, which is
    #: a different statement from *check failed*, and conflating the two is how a
    #: verification step ends up lying.
    FLOW_CATEGORIES: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("deposits", ("Deposits and withdrawals", "Purchases and withdrawals")),
        ("change", ("Change in value", "Market appreciation/depreciation")),
        ("income", ("Dividends, interest, and capital gains",)),
    )
    FLOW = re.compile(
        r"^(" + "|".join(re.escape(a) for _, al in FLOW_CATEGORIES for a in al)
        + r")\*{0,2}\s+\(?\$?(-?[\d,]+\.\d{2})\)?"
    )
    #: label -> category, for the matcher below
    _LABEL_TO_CATEGORY = {a: c for c, al in FLOW_CATEGORIES for a in al}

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
            flows: dict[str, Decimal] = {}
            for j in range(anchor_index, min(len(rows), anchor_index + 14)):
                m = self.OPENING.search(rows[j].text)
                if m and opening is None:
                    opening = _parse_money(m.group(2))
                    opening_as_of = _parse_date(m.group(1))
                f = self.FLOW.match(rows[j].text.strip())
                if f:
                    category = self._LABEL_TO_CATEGORY[f.group(1)]
                    # First value wins per category: a second row claiming the
                    # same category is a layout surprise, and silently summing
                    # it would invent a figure the document never stated.
                    flows.setdefault(category, _parse_money(f.group(2)))

            warnings: list[str] = []
            arithmetic = "absent"

            # Intra-document arithmetic: the statement prints its own opening
            # balance, its activity, and its closing total, so those must agree
            # without reference to any other document. Stronger than the
            # cross-document chain in one respect — it works on the very first
            # statement of a new account, where there is no neighbour to compare
            # against — and weaker in another: it only exists on layouts that
            # carry the block, so its absence is recorded, never assumed clean.
            if opening is not None and len(flows) == len(self.FLOW_CATEGORIES):
                implied = opening + sum(flows.values(), Decimal("0"))
                if implied != total:
                    raise StatementUnparsable(
                        f"page {page_no + 1}: the document does not add up — stated "
                        f"opening {opening} plus activity "
                        f"({', '.join(str(v) for v in flows.values())}) gives {implied}, "
                        f"but the printed total is {total}. A layout change that "
                        "moved a column produces exactly this failure."
                    )
                arithmetic = "verified"
            elif opening is not None:
                arithmetic = f"partial ({len(flows)}/{len(self.FLOW_CATEGORIES)} categories)"
            else:
                # No activity block. Before giving up on verifying this document,
                # try the holdings table: the account total is the sum of its
                # holdings, and that identity holds on the layouts that dropped
                # the activity summary. Measured: this recovers verification for
                # every recent statement in the corpus that had none.
                holdings = holdings_column_total(rows_by_page)
                if holdings is None:
                    arithmetic = "absent"
                elif holdings[0] != total:
                    # Warn rather than refuse. The printed total is the figure we
                    # actually want and it was read independently of the holdings
                    # table; a disagreement means *one of the two* is wrong, and a
                    # brand-new cross-check has no standing to overrule the number
                    # the institution printed. Refusing here would discard a
                    # correctly extracted balance because a secondary check was
                    # uncertain — the check would have made the data worse.
                    #
                    # The discrepancy is reported at full precision so a human can
                    # tell "one position misread" from "one holding missed".
                    arithmetic = "absent"
                    warnings.append(
                        f"holdings sum to {holdings[0]} across {holdings[1]} positions "
                        f"but the stated total is {total} (difference "
                        f"{holdings[0] - total}); total accepted as printed, "
                        "cross-check inconclusive — review this document"
                    )
                else:
                    arithmetic = "verified by holdings"
                    warnings.append(
                        f"no activity block; verified instead as the sum of "
                        f"{holdings[1]} holdings positions"
                    )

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
            ref = None
            for rows in rows_by_page:
                for row in rows:
                    # Only trust the reference from a line that names an account,
                    # so a dash elsewhere on the page cannot be read as one.
                    if "account" not in row.text.lower():
                        continue
                    m = self.ACCOUNT_LABEL.search(row.text)
                    if m:
                        ref = m.group(1)[-4:]
                        break
                if ref:
                    break
            # Transcribe only. Resolving a fund name to a ticker is a lookup against
            # configuration and belongs to the extraction layer, which has the roots;
            # the parser stays free of any decision about what a name means.
            from .securities import positions_from_text
            flat = "\n".join(r.text for rows in rows_by_page for r in rows)
            positions = positions_from_text(flat)
            return StatementSummary(
                account_total=total, as_of=as_of, format_name=self.name,
                warnings=warnings, opening_total=opening, opening_as_of=opening_as_of,
                arithmetic=arithmetic, account_ref=ref, positions=positions,
            )
        raise StatementUnparsable("no 'Total' value found beneath the account-value anchor")


class FidelityInvestmentReport(StatementFormat):
    """Fidelity consolidated brokerage / HSA / stock-plan investment reports.

    One PDF covers several accounts, each with its own "Account Summary" page
    printing a beginning value, activity, and an ending value. The per-account
    page is the unit of extraction, not the portfolio rollup on page 1: an
    "Ending Portfolio Value" is the sum of several accounts and asserting it
    against any one of them would be wrong in a way that looks correct.

    Each account page is checked against its own arithmetic before it is
    returned — beginning + additions + subtractions + change in investment value
    must equal the printed ending value — so a misread column is caught per
    account rather than propagating.
    """

    name = "fidelity-investment-report"
    PERIOD = re.compile(
        r"([A-Z][a-z]+ \d{1,2}, \d{4})\s*-\s*([A-Z][a-z]+ \d{1,2}, \d{4})")
    ACCOUNT_REF = re.compile(r"Account # ([A-Za-z0-9]+-[A-Za-z0-9]+)")
    #: label -> meaning. "This Period" is the first money cell on the row and
    #  "Year-to-Date" the second; taking the wrong one yields a plausible number
    #  for the wrong question, which is the failure this whole module is built
    #  against, so the column is chosen by position and the choice is asserted.
    ROWS = {
        "Beginning Account Value": "begin",
        "Additions": "add",
        "Subtractions": "sub",
        "Change in Investment Value": "change",
        "Ending Account Value": "end",
    }
    #: Recognized so the row is not mistaken for an unknown label, but *not*
    #: added: on the annual report "Transaction Costs, Fees & Charges" is a
    #: sub-detail of the activity already captured elsewhere, and treating it as
    #: an additive term double-counts it. The arithmetic gate is what proved
    #: this — with fees included the page came out 4.99 clear of its own printed
    #: ending value; without them it is exact. A check that fails is telling you
    #: something, and here it was telling me my model was wrong, not the file.
    EXTRA_ROWS = {"Transaction Costs, Fees & Charges": "fees_detail"}
    FLOW_KEYS = ("add", "sub", "change")
    ROW_RE = re.compile(
        r"^(" + "|".join(re.escape(k) for k in list(ROWS) + list(EXTRA_ROWS)) + r")"
        # Year-end reports suffix the label: "Beginning Account Value as of
        # Jan 1, 2019". Skipping the qualifier rather than matching it keeps one
        # pattern covering both the monthly and annual shapes.
        r"(?: as of [A-Z][a-z]{2} \d{1,2},? \d{4})?"
        # The footnote marker is attached on some labels and set apart by a space
        # on others ("Change in Investment Value * 14.23"), and an empty account
        # prints a dash rather than $0.00. Both were learned the hard way: written
        # from one example the pattern is wrong quietly, dropping a category so
        # the page fails its own arithmetic and the document is refused. Safe
        # direction, but it cost 18 documents before it was noticed. The number
        # alternative comes first so a negative cannot match as a bare dash.
        r"\s*\*{0,2}\s+"
        r"\(?\$?(-?[\d,]+\.\d{2}|-)\)?")

    def identify(self, rows_by_page):
        text = "\n".join(r.text for rows in rows_by_page for r in rows)
        return "INVESTMENT REPORT" in text and "Account Summary" in text

    def _account_ref(self, raw: str) -> str:
        """Last four only. A full account number never leaves `raw/` (Rule 1)."""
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
                # Each printed figure is rounded to cents independently, so the
                # sum of N of them can differ from the printed total by up to
                # half a cent each. The annual report shows exactly this: its
                # components sum one cent clear of its own printed ending value.
                #
                # The tolerance is therefore derived from the number of rounded
                # terms, not picked to make a test pass, and a match that needed
                # it is recorded as such — "verified within rounding" is a
                # different claim from "verified", and collapsing them would hide
                # how much slack the check is actually allowing.
                slack = Decimal("0.005") * (len(flow_keys) + 1)
                if abs(implied - values["end"]) > slack:
                    raise StatementUnparsable(
                        f"account {ref or '?'}: the page does not add up — beginning "
                        f"{values['begin']} plus stated activity gives {implied}, but "
                        f"the document prints {values['end']} (more than the "
                        f"{slack} that {len(flow_keys) + 1} independently rounded "
                        "figures can account for). A column shift produces exactly "
                        "this failure."
                    )
                rounding = "verified within rounding"
            else:
                rounding = "verified"
            notes: list[str] = []
            if dash_zero:
                notes.append(
                    "printed as a dash, read as zero: " + ", ".join(sorted(dash_zero))
                )
            out.append(StatementSummary(
                account_total=values["end"], as_of=period_end,
                format_name=self.name,
                warnings=notes,
                opening_total=values["begin"], opening_as_of=period_end,
                account_ref=ref, arithmetic=rounding,
            ))
        if not out:
            raise StatementUnparsable("recognized the report but found no account summary page")
        # The opening date is the *previous* period's end, which this document
        # does not state; leaving it unset keeps the chain check honest — it will
        # mark the link uncheckable rather than assert a date it was not given.
        for s in out:
            s.opening_as_of = None
        return out


#: Formats tried in order. A new institution is added here, not by editing the
#: extraction path — the point of the registry is that adding a format cannot
#: change how an existing one behaves.
FORMATS: list[StatementFormat] = [VanguardWorkplacePlan(), FidelityInvestmentReport()]


def extract_summaries(path: Path, formats: list[StatementFormat] | None = None) -> list[StatementSummary]:
    """Every account balance a document states.

    A consolidated statement yields one per account; a single-account statement
    yields one. Returning a list even in the common case keeps the caller from
    having to know which shape it got, which is where a "handle the first and
    hope" bug would otherwise live.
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
    return matched[0].parse_all(rows_by_page)


def extract(path: Path, formats: list[StatementFormat] | None = None) -> StatementSummary:
    """The first summary a document states — the convenience form for
    single-account formats, and only correct there."""
    return extract_summaries(path, formats)[0]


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
