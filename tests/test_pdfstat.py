"""Tests for statement-PDF extraction.

Every fixture here is a synthetic PDF built from scratch with positioned text —
no real institution document was used or redacted (AGENTS.md Rule 1). The layouts
imitate the structural hazards found by measuring real statements: a per-fund
"Beginning balance" line repeated many times per page, an account total on a
different page from the transaction tables, and rotated text that linearizes
backwards.
"""

from __future__ import annotations

import re
from decimal import Decimal

import pytest

from pdfbuild import build_pdf

from personal_finance import pdfstat
from personal_finance.pdfstat import (
    StatementFormatUnknown,
    StatementUnparsable,
    extract,
)


def overview_page(total="12,345.67", as_of="March 31, 2024", extra=None):
    """A page shaped like the real 'Account overview': the anchor label, then a
    Total row below it, plus decoy rows that must not be mistaken for it."""
    cells = [
        (40, 100, "Vanguard Voyager Services"),
        (40, 170, "Account overview"),
        (40, 190, f"Total account value as of {as_of}"),
        (40, 260, "Symbol Name Fund and account Average price Total cost"),
        (40, 275, "VBTLX Total Bond Mkt Index Adm Admiral Shares 10.50 1,000.00"),
        (40, 300, "Total $1,111.11 $2,222.22"),
        (40, 330, "Tot Intl Bond Ix Admiral"),
        (40, 400, "Date Transaction Amount Share price Shares transacted Shares owned Value"),
        (40, 420, "Beginning balance on 1/1/2024 $500.00 100 $600.00"),
        (40, 440, "1/15 DD-PAYROLL $200.00 10.50 19.048 119.048 $1,250.00"),
        (40, 460, "Ending balance on 3/31/2024 $2,222.22 119.048 $1,250.00"),
    ]
    # The real account total row: first cell "Total", exactly one money value.
    cells.append((40, 210, f"Total ${total}"))
    if extra:
        cells.extend(extra)
    return build_pdf(cells)


def write(tmp_path, cells=None, name="statement.pdf"):
    path = tmp_path / name
    path.write_bytes(cells if isinstance(cells, bytes) else overview_page())
    return path


# --- happy path ---------------------------------------------------------------


def test_account_total_is_read_from_the_overview_page(tmp_path):
    summary = extract(write(tmp_path))
    assert summary.account_total == Decimal("12345.67")
    assert summary.as_of == "2024-03-31"
    assert summary.format_name == "vanguard-workplace-plan"
    assert summary.warnings == []


def test_per_fund_balance_lines_do_not_become_the_account_total(tmp_path):
    """The measured hazard: real statements repeat 'Beginning/Ending balance on'
    once per fund. A text regex picks one at random; this must not."""
    summary = extract(write(tmp_path))
    # Decoys present in the fixture are 500.00 / 600.00 / 1111.11 / 2222.22.
    assert summary.account_total not in (
        Decimal("500.00"), Decimal("600.00"),
        Decimal("1111.11"), Decimal("2222.22"),
    )


def test_as_record_carries_provenance_and_the_format_name(tmp_path):
    record = extract(write(tmp_path)).as_record("d-" + "1" * 16, "example-roth")
    assert record["type"] == "statement-summary"
    assert record["source-doc"] == "d-" + "1" * 16
    assert record["closing-balance"] == "12345.67"
    assert record["statement-format"] == "vanguard-workplace-plan"


# --- layer 1: hard validation ----------------------------------------------------


def test_negative_total_is_refused_as_a_misread(tmp_path):
    """An account value is never negative. Returning one would be a silent
    inversion; refusing makes the parser prove itself."""
    path = tmp_path / "neg.pdf"
    path.write_bytes(overview_page(total="-500.00"))
    with pytest.raises(StatementUnparsable, match="negative"):
        extract(path)


def test_zero_total_is_accepted_with_a_warning(tmp_path):
    """Zero is possible — an unfunded or closed account — so it is not an error.
    But it is suspicious enough that it must not pass silently."""
    path = tmp_path / "zero.pdf"
    path.write_bytes(overview_page(total="0.00"))
    summary = extract(path)
    assert summary.account_total == Decimal("0.00")
    assert any("zero" in w for w in summary.warnings)


def test_ambiguous_total_row_is_refused_not_guessed(tmp_path):
    """Two money values on the 'Total' row means the layout is not what this
    format claims. Choosing one is a guess dressed as a reading."""
    path = tmp_path / "ambig.pdf"
    path.write_bytes(overview_page(extra=[(40, 210, "Total $9,999.99 $8,888.88")]))
    with pytest.raises((StatementUnparsable, StatementFormatUnknown)):
        extract(path)


def test_anchor_without_a_total_row_is_unparsable(tmp_path):
    path = tmp_path / "noanchor.pdf"
    path.write_bytes(build_pdf([
        (40, 190, "Total account value as of March 31, 2024"),
        (40, 260, "Symbol Name Fund and account"),
    ]))
    with pytest.raises(StatementUnparsable, match="no single-value total row"):
        extract(path)


# --- format recognition -----------------------------------------------------------


def test_unrecognized_document_raises_format_unknown(tmp_path):
    """The drift signal: a document that matches nothing is a *new format* event,
    not a parse failure, and the caller must be able to tell them apart."""
    path = tmp_path / "other.pdf"
    path.write_bytes(build_pdf([
        (40, 100, "Example Credit Union"),
        (40, 120, "Statement of account"),
        (40, 140, "New balance $42.00"),
    ]))
    with pytest.raises(StatementFormatUnknown, match="no registered statement format"):
        extract(path)


def test_two_matching_formats_is_an_error(tmp_path):
    class Clone(pdfstat.VanguardWorkplacePlan):
        name = "impostor"

    path = write(tmp_path)
    with pytest.raises(StatementFormatUnknown, match="claim this document"):
        extract(path, formats=[pdfstat.VanguardWorkplacePlan(), Clone()])


def test_identification_is_by_label_not_by_position(tmp_path):
    """Geometry was stable across 6.7 years of real statements while content
    moved; the anchor must be the label, so shifting it vertically is fine."""
    path = tmp_path / "shifted.pdf"
    path.write_bytes(build_pdf([
        (40, 500, "Total account value as of June 30, 2024"),
        (40, 560, "Total $777.77"),
    ]))
    assert extract(path).account_total == Decimal("777.77")


def test_repeated_anchor_is_warned_not_silently_resolved(tmp_path):
    """One document in the measured corpus repeats the account-value anchor on
    two pages with different values. Taking the first was right by luck; the
    warning is what turns luck into something a reviewer can see."""
    path = tmp_path / "two-anchors.pdf"
    path.write_bytes(build_pdf([
        (40, 190, "Total account value as of March 31, 2024"),
        (40, 210, "Total $1,111.11"),
        (40, 400, "Total account value as of March 31, 2024"),
        (40, 420, "Total $2,222.22"),
    ]))
    summary = extract(path)
    assert summary.account_total == Decimal("1111.11")
    assert any("anchor appears on 2 pages" in w for w in summary.warnings), summary.warnings


# --- layer 2: the document's own arithmetic ----------------------------------------


def activity_page(opening="50,000.00", deposits="10,000.00", change="500.00",
                  dividends="250.00", closing="60,750.00",
                  as_of="March 31, 2024", opening_as_of="January 1, 2024"):
    """A page carrying the activity block. Defaults satisfy
    opening + deposits + change + dividends == closing exactly.

    Both dates are parameters because the chain check compares a statement's
    stated opening date against the previous statement's closing date, and a
    fixture that hardcodes one cannot express a contiguous pair.
    """
    return build_pdf([
        (40, 170, "Account overview"),
        (40, 190, f"Total ${closing}"),
        (40, 200, f"Total account value as of {as_of}"),
        (40, 220, "Activity summary for statement period Retirement summary"),
        (40, 235, f"Value on {opening_as_of} ${opening} 2024 contributions $0.00"),
        (40, 250, f"Deposits and withdrawals* {deposits} 2024 distributions 0.00"),
        (40, 265, f"Change in value** {change}"),
        (40, 280, f"Dividends, interest, and capital gains {dividends}"),
        (40, 295, f"Value on {as_of} ${closing}"),
    ])


def test_a_statement_that_adds_up_is_marked_verified(tmp_path):
    path = tmp_path / "ok.pdf"
    path.write_bytes(activity_page())
    summary = extract(path)
    assert summary.arithmetic == "verified"
    assert summary.account_total == Decimal("60750.00")
    assert summary.opening_total == Decimal("50000.00")


def test_a_column_shift_is_caught_by_the_documents_own_arithmetic(tmp_path):
    """The point of the gate: if a layout change moves a column, the extracted
    figures stop adding up, and that is caught *within one document* — no
    neighbouring statement required, so it works on a brand-new account."""
    path = tmp_path / "shifted.pdf"
    # closing printed as 99,999.99 while the activity still sums to 60,750.00
    path.write_bytes(activity_page(closing="99,999.99"))
    with pytest.raises(StatementUnparsable, match="does not add up"):
        extract(path)


def test_the_historical_label_spellings_verify_too(tmp_path):
    """The corpus contains two eras: 2020-2021 statements say `Purchases and
    withdrawals` and `Market appreciation/depreciation`; 2021 onward say
    `Deposits and withdrawals` and `Change in value`. Keying on category rather
    than spelling lets one gate cover both — and a gate that only covered the
    current spelling would silently stop checking the older half of history."""
    path = tmp_path / "era2020.pdf"
    path.write_bytes(build_pdf([
        (40, 170, "Account overview"),
        (40, 190, "Total $45,979.89"),
        (40, 200, "Total account value as of January 31, 2020"),
        (40, 220, "Activity summary Retirement summary"),
        (40, 235, "Value on December 31, 2019 $46,336.53 2020 contributions $0.00"),
        (40, 250, "Purchases and withdrawals 0.00 2020 distributions 0.00"),
        (40, 265, "Market appreciation/depreciation -366.56"),
        (40, 280, "Dividends, interest, and capital gains 9.92"),
    ]))
    summary = extract(path)
    assert summary.arithmetic == "verified"
    assert summary.account_total == Decimal("45979.89")


def test_a_second_row_for_one_category_is_not_summed(tmp_path):
    """If a layout ever prints two rows claiming the same category, adding them
    would invent a figure the document never stated. First wins, and the count
    of categories still reaches three, so this must still verify against the
    first value rather than a sum."""
    path = tmp_path / "dupe.pdf"
    path.write_bytes(build_pdf([
        (40, 170, "Account overview"),
        (40, 190, "Total $60,750.00"),
        (40, 200, "Total account value as of March 31, 2024"),
        (40, 220, "Activity summary for statement period"),
        (40, 235, "Value on January 1, 2024 $50,000.00"),
        (40, 250, "Deposits and withdrawals* 10,000.00"),
        (40, 258, "Deposits and withdrawals* 99,999.00"),
        (40, 265, "Change in value** 500.00"),
        (40, 280, "Dividends, interest, and capital gains 250.00"),
    ]))
    assert extract(path).arithmetic == "verified"


def test_a_statement_without_the_block_is_absent_not_failed(tmp_path):
    """The older layout carries no activity block. That is a property of the
    document, not a verification failure, and must be recorded distinctly — a
    gate that reports 'clean' for documents it could not check is worse than one
    that says it could not check."""
    summary = extract(write(tmp_path))
    assert summary.arithmetic == "absent"


def test_footnote_markers_differ_between_labels(tmp_path):
    """Two of the three flow labels carry footnote asterisks and one does not.
    A pattern written from one example gets this wrong silently."""
    path = tmp_path / "markers.pdf"
    path.write_bytes(activity_page())
    assert extract(path).arithmetic == "verified"


# --- batch behaviour ---------------------------------------------------------------


def test_extract_all_isolates_failures_and_returns_them(tmp_path):
    """One bad document must not abort a run over hundreds — but the failures
    come back rather than vanishing, because the aggregate rate is the alarm."""
    good = write(tmp_path, name="good.pdf")
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(build_pdf([(40, 100, "nothing recognizable here")]))
    results = pdfstat.extract_all([good, bad])
    assert isinstance(results[good], pdfstat.StatementSummary)
    assert isinstance(results[bad], StatementFormatUnknown)


def test_hit_rate_is_computable_for_the_drift_monitor(tmp_path):
    """Layer 3 of the drift design needs a rate, so the batch result must make
    one trivially derivable."""
    paths = [write(tmp_path, name=f"s{i}.pdf") for i in range(5)]
    stranger = tmp_path / "stranger.pdf"
    stranger.write_bytes(build_pdf([(40, 100, "unrelated document")]))
    results = pdfstat.extract_all(paths + [stranger])
    hit = sum(1 for v in results.values() if isinstance(v, pdfstat.StatementSummary))
    assert hit == 5
    assert hit / len(results) == pytest.approx(5 / 6)


# --- Fidelity consolidated investment report ---------------------------------------


def fidelity_account_page(ref="Z04-123456", begin="1,000.00", add="250.00",
                          sub="-100.00", change="14.23", end="1,164.23", dash=False):
    """One 'Account Summary' page. Defaults satisfy
    begin + add + sub + change == end."""
    # A dash means the account holds nothing, so every figure on the page is a
    # dash — a page mixing a zero opening with non-zero activity would fail its
    # own arithmetic and be refused, which is correct but not what is under test.
    dash_all = dash
    b = "-" if dash_all else f"${begin}"
    e = "-" if dash_all else f"${end}"
    a = "-" if dash_all else add
    s = "-" if dash_all else sub
    c = "-" if dash_all else change
    return [
        (40, 100, "INVESTMENT REPORT"),
        (40, 110, "November 1, 2023 - November 30, 2023"),
        (40, 130, "Account Summary"),
        (300, 122, f"Account # {ref}"),
        (40, 160, "This Period Year-to-Date"),
        (40, 170, f"Beginning Account Value {b} {b}"),
        (40, 180, f"Additions {a} {a}"),
        (40, 190, f"Subtractions {s} {s}"),
        # The footnote marker sits after a space here and attached on other
        # labels; both spellings must parse.
        (40, 200, f"Change in Investment Value * {c} {c}"),
        (40, 210, f"Ending Account Value ** {e} {e}"),
    ]


def fidelity_pdf(pages):
    """One page per account, as a consolidated statement actually lays out."""
    return build_pdf(pages)


def test_a_consolidated_statement_yields_one_summary_per_account(tmp_path):
    path = tmp_path / "consolidated.pdf"
    path.write_bytes(fidelity_pdf([
        fidelity_account_page(ref="Z04-123456"),
        fidelity_account_page(ref="233-987654", begin="3,571.71", add="718.68",
                              sub="-1,389.69", change="14.23", end="2,914.93"),
    ]))
    summaries = pdfstat.extract_summaries(path)
    assert len(summaries) == 2
    assert [s.account_total for s in summaries] == [Decimal("1164.23"), Decimal("2914.93")]
    assert all(s.arithmetic == "verified" for s in summaries)


def test_account_reference_is_last_four_only(tmp_path):
    """Rule 1: a full account number never leaves `raw/`. The document prints
    `Z04-123456`; the extraction must carry `3456` and nothing longer."""
    path = tmp_path / "ref.pdf"
    path.write_bytes(fidelity_pdf([fidelity_account_page(ref="Z04-123456")]))
    summary = pdfstat.extract_summaries(path)[0]
    assert summary.account_ref == "3456"
    assert "123456" not in str(summary.as_record("d-1", None))
    assert "Z04" not in str(summary.as_record("d-1", None))


def test_a_fidelity_page_that_does_not_add_up_is_refused(tmp_path):
    path = tmp_path / "bad.pdf"
    path.write_bytes(fidelity_pdf([fidelity_account_page(end="9,999.99")]))
    with pytest.raises(StatementUnparsable, match="does not add up"):
        pdfstat.extract_summaries(path)


def test_dash_is_read_as_zero_and_says_so(tmp_path):
    """An empty account prints a dash. Reading it as unreadable would refuse
    every statement of a zeroed account — the case where a wrong balance hurts
    most — so it becomes zero, with the interpretation recorded."""
    path = tmp_path / "dash.pdf"
    path.write_bytes(fidelity_pdf([fidelity_account_page(dash=True)]))
    summary = pdfstat.extract_summaries(path)[0]
    assert summary.account_total == Decimal("0.00")
    assert summary.opening_total == Decimal("0.00")
    assert any("dash" in w for w in summary.warnings)


def test_fidelity_and_vanguard_formats_do_not_claim_the_same_document(tmp_path):
    """Two formats matching one document is an error by design, so the
    identification tests are load-bearing: each must claim only its own shape."""
    v = write(tmp_path, name="v.pdf")
    f = tmp_path / "f.pdf"
    f.write_bytes(fidelity_pdf([fidelity_account_page()]))
    assert pdfstat.extract(v).format_name == "vanguard-workplace-plan"
    assert pdfstat.extract_summaries(f)[0].format_name == "fidelity-investment-report"


# --- year-end reports and rounding ---------------------------------------------------


def test_year_end_labels_with_a_date_suffix_parse(tmp_path):
    """The annual report writes `Beginning Account Value as of Jan 1, 2019`
    where the monthly one writes the bare label. One pattern must cover both."""
    path = tmp_path / "yearend.pdf"
    path.write_bytes(fidelity_pdf([[
        (40, 100, "INVESTMENT REPORT"),
        (40, 110, "January 1, 2023 - December 31, 2023"),
        (40, 130, "Account Summary"),
        (300, 122, "Account # Z04-123456"),
        (40, 170, "Beginning Account Value as of Jan 1, 2019 -"),
        (40, 190, "Subtractions -1,466.50"),
        (40, 210, "Transaction Costs, Fees & Charges -4.99"),
        (40, 230, "Change in Investment Value * 1,466.57"),
        (40, 250, "Ending Account Value as of Dec 31, 2019 ** $0.07"),
    ]]))
    summaries = pdfstat.extract_summaries(path)
    assert summaries[0].account_total == Decimal("0.07")
    assert summaries[0].opening_total == Decimal("0.00")


def test_a_one_cent_rounding_gap_is_accepted_and_labelled(tmp_path):
    """Each printed figure is rounded to cents independently, so their sum can
    land a cent clear of the printed total. The annual report does exactly this.
    The tolerance is derived from the number of rounded terms, and a match that
    needed it says so — 'verified within rounding' is a different claim from
    'verified', and collapsing them would hide how much slack is being allowed."""
    path = tmp_path / "round.pdf"
    path.write_bytes(fidelity_pdf([fidelity_account_page(
        begin="1,000.00", add="250.00", sub="-100.00", change="14.23",
        end="1,164.24",  # one cent above the exact sum of 1,164.23
    )]))
    assert pdfstat.extract_summaries(path)[0].arithmetic == "verified within rounding"


def test_a_real_discrepancy_is_still_refused(tmp_path):
    """Without this test the previous one only proves the check got weaker."""
    path = tmp_path / "far.pdf"
    path.write_bytes(fidelity_pdf([fidelity_account_page(
        begin="1,000.00", add="250.00", sub="-100.00", change="14.23",
        end="1,164.99",  # 76 cents clear — no rounding story covers that
    )]))
    with pytest.raises(StatementUnparsable, match="more than the"):
        pdfstat.extract_summaries(path)


# --- holdings cross-check: verification for layouts with no activity block -----------


def holdings_page(total="691.17", funds=(("VANGUARD FEDERAL MONEY MARKET", "691.17"),),
                  include_subtotal=True):
    """A page shaped like the 2025-2026 layout: no activity block, but a holdings
    table whose header spans two rows — the words on one line, the dates on the
    next — plus a subtotal row that restates a figure already counted."""
    cells = [
        (40, 170, "Account overview"),
        (40, 190, f"Total ${total}"),
        (40, 200, "Total account value as of January 31, 2026"),
        (40, 300, "Sweep program"),
        (575, 320, "Price on"), (645, 320, "Balance on"), (722, 320, "Balance on"),
        # The dates must sit at their own x positions, not flow from one text
        # run: the column is selected by proximity to the last date's x, and a
        # fixture that lets the text engine place them tests nothing about it.
        (127, 330, "Name"), (514, 330, "Quantity"),
        (566, 330, "01/31/2026"), (644, 330, "12/31/2025"), (721, 330, "01/31/2026"),
    ]
    y = 340
    for name, value in funds:
        # Each figure gets its own x, mirroring the real table: quantity, price,
        # beginning balance, ending balance. A fixture that put them all at one
        # x would make "choose the column by position" untestable — the selector
        # would fall back to whichever cell came first and still look correct.
        cells.append((127, y, name))
        cells.append((507, y, "100.00"))
        cells.append((580, y, "10.00"))
        cells.append((650, y, f"${value}"))
        cells.append((727, y, f"${value}"))
        y += 15
    if include_subtotal:
        last = funds[-1][1] if funds else "0.00"
        cells.append((127, y + 5, "Total Sweep Balance"))
        cells.append((650, y + 5, f"${last}"))
        cells.append((727, y + 5, f"${last}"))
    return build_pdf([cells])


def test_a_statement_with_no_activity_block_verifies_via_its_holdings(tmp_path):
    """The recent Vanguard layout dropped the activity summary entirely, leaving
    61 documents with no check of any kind. The account total is the sum of its
    holdings, so that identity is the check — and it holds exactly."""
    path = tmp_path / "holdings.pdf"
    path.write_bytes(holdings_page())
    summary = extract(path)
    assert summary.arithmetic == "verified by holdings"
    assert summary.account_total == Decimal("691.17")
    assert any("holdings positions" in w for w in summary.warnings)


def test_a_multi_position_portfolio_verifies(tmp_path):
    path = tmp_path / "multi.pdf"
    path.write_bytes(holdings_page(
        total="1,000.00",
        funds=(("VANGUARD TOTAL BOND INDEX", "400.00"),
               ("VANGUARD TOTAL STOCK INDEX", "350.00"),
               ("VANGUARD FEDERAL MONEY MARKET", "250.00")),
    ))
    assert extract(path).arithmetic == "verified by holdings"


def test_a_subtotal_row_is_not_double_counted(tmp_path):
    """`Total Sweep Balance` restates the fund above it. Summing both would
    overshoot the stated total and reject a correct document."""
    path = tmp_path / "sub.pdf"
    path.write_bytes(holdings_page(total="691.17", include_subtotal=True))
    assert extract(path).arithmetic == "verified by holdings"


def test_a_holdings_mismatch_warns_without_discarding_the_printed_total(tmp_path):
    """The check has to be able to disagree, or it is decoration — but a
    disagreement must not throw away the balance we came for.

    The printed total and the holdings table are read independently. When they
    conflict, one of them is wrong, and a cross-check written a day ago has no
    standing to overrule the figure the institution printed. So the total is
    kept, the verification status stays `absent`, and the discrepancy is reported
    at full precision for a human to adjudicate. Refusing here would have made
    one real document in the corpus uningestable to no benefit."""
    path = tmp_path / "bad.pdf"
    path.write_bytes(holdings_page(
        total="999.99", funds=(("VANGUARD FEDERAL MONEY MARKET", "691.17"),)))
    summary = extract(path)
    assert summary.account_total == Decimal("999.99")
    assert summary.arithmetic == "absent"
    assert any("inconclusive" in w for w in summary.warnings), summary.warnings
    assert any("-308.82" in w for w in summary.warnings), "the difference must be stated exactly"


def test_no_holdings_table_is_absent_not_zero(tmp_path):
    """Distinguishing 'no table' from 'a table summing to zero' is the difference
    between an uncheckable document and a genuinely empty one."""
    summary = extract(write(tmp_path))   # overview_page has no holdings table
    assert summary.arithmetic == "absent"
