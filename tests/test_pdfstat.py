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

from personal_finance import pdfstat
from personal_finance.pdfstat import (
    StatementFormatUnknown,
    StatementUnparsable,
    extract,
)


def build_pdf(cells, page_size=(612, 792)):
    """Minimal single-page PDF with text at explicit coordinates.

    `cells` is a list of (x, y_from_top, text). y is converted to PDF's
    bottom-up origin so that a larger y_from_top means a lower row.
    """
    width, height = page_size
    content = ["BT /F1 9 Tf"]
    # Escape per PDF string rules; our own text has no exotic characters.
    for x, y, text in cells:
        safe = text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        content.append(f"1 0 0 1 {x:.1f} {height - y:.1f} Tm ({safe}) Tj")
    content.append("ET")
    stream = "\n".join(content).encode()

    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [3 0 R] /Count 1 >>".encode(),
        (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] "
            f"/Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>"
        ).encode(),
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_at = len(out)
    n = len(objs) + 1
    free_entry = ("0" * 10) + " 65535 f \n"  # PDF xref free-object slot
    out += f"xref\n0 {n}\n".encode() + free_entry.encode()
    for off in offsets:
        out += f"{off:010d} 000000 n \n".encode()
    out += f"trailer\n<< /Size {n} /Root 1 0 R >>\nstartxref\n{xref_at}\n%%EOF\n".encode()
    return bytes(out)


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
