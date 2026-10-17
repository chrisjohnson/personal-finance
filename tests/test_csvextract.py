"""Tests for the bulk-export CSV extractors.

These files outrank statement PDFs in the source hierarchy (§7.1) and carry the
transaction detail the ledger needs — and they also carry the household's full
account numbers and the owner's legal name in a single column, which makes them
the most dangerous input in the system to parse carelessly.

Two properties dominate: **nothing that identifies an account beyond four digits
survives into a record**, and **a file no format recognizes is refused rather than
guessed at.** A CSV parsed by the wrong format produces well-formed records that
are quietly wrong, which is the failure mode the whole architecture exists to
avoid.
"""

from __future__ import annotations

import pathlib
import re
from decimal import Decimal

import pytest

from personal_finance import csvextract

VANGUARD_TXN = (
    "Date,Symbol,Name,Account,Type,Quantity,Price,Commissions and Fees,Amount\n"
    '10/01/2024,VTIAX,VANGUARD TOTAL INTL STOCK,'
    '"Example Person — Roth IRA Brokerage Account — 66123456 (Self-managed)*",'
    'Dividend,0,0,0,"123.45"\n'
    '10/02/2024,VTIAX,VANGUARD TOTAL INTL STOCK,'
    '"Example Person — Roth IRA Brokerage Account — 66123456 (Self-managed)*",'
    'Buy,"10.5","50.00","0.00","-525.00"\n'
)

FIDELITY_TXN = (
    "Plan name:,EXAMPLE 401K PLAN\n"
    "Date Range,01/01/2024 - 10/10/2024,,,,\n"
    "Date,Investment,Transaction Type,Amount,Shares/Unit\n"
    '09/15/2024,TARGET 2055,Contributions,"807.98","8.929"\n'
    '10/01/2024,TARGET 2055,RECORDKEEPING FEE,"-5.25","-0.057"\n'
)

HUB_ACTIVITY = (
    "Run Date,Account,Account Number,Action,Symbol,Description,Type,Price ($),"
    "Quantity,Commission ($),Fees ($),Net Amount\n"
    '10/03/2024,Example HSA,987654321,PURCHASE EXAMPLE MERCHANT CA1006222401134M7000ZX,'
    ",No Description,Cash,0,-240,0,0,-240\n"
    '10/04/2024,Example 401K,554433,Dividend,FXNIX,Cash,Mutual Fund,0,0,0,0,"12.34"\n'
)


def _write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


# --- identification safety ----------------------------------------------------------


def test_account_numbers_are_reduced_to_four_digits(tmp_path):
    """The single most important property in this module.

    The `Account` column contains the owner's name and a full account number.
    §5.6 allows only the last four into any tier above raw, and one export spans
    several accounts, so this is where a leak would originate.
    """
    path = _write(tmp_path, "transactions.csv", VANGUARD_TXN)
    result = csvextract.extract_csv(path)
    assert result.account_refs == ["3456"]
    for record in result.records:
        assert record["account-ref"] == "3456"


def test_no_record_contains_a_full_account_number_or_a_name(tmp_path):
    blob = ""
    for name, text in (("transactions.csv", VANGUARD_TXN), ("act.csv", HUB_ACTIVITY)):
        result = csvextract.extract_csv(_write(tmp_path, name, text))
        for record in result.records:
            # record-id embeds a content hash that can contain digit runs by
            # chance; raw-description is the source's own text kept verbatim per
            # §8 and legitimately carries a card token. What must never appear is
            # a full account number, which is what the fixture's 8- and 9-digit
            # account values are.
            blob += str({k: v for k, v in record.items()
                         if k not in ("record-id", "raw-description")})
    # The fixture's account numbers are 8 and 9 digits.
    assert "66123456" not in blob and "987654321" not in blob and "554433" not in blob
    assert not re.search(r"(?<!\d)\d{6,}(?!\d)", blob), blob[:400]
    assert "Example Person" not in blob


def test_account_ref_returns_none_rather_than_the_whole_string():
    """There is no input to this function that yields more than four digits, so a
    caller cannot leak by forgetting to trim."""
    assert csvextract.account_ref("Name — Account — 66123456 (Self-managed)*") == "3456"
    assert csvextract.account_ref("no digits here") is None
    assert csvextract.account_ref("123") is None
    assert csvextract.account_ref(None) is None


def test_a_trailing_footnote_marker_does_not_defeat_attribution():
    """Vanguard appends `*` to some account labels. The first version returned
    None for every row of a real export, producing records with no account at all
    — worse than a crash, because the data looks complete."""
    assert csvextract.account_ref("X — Account — 66123456 (Self-managed)*") == "3456"


def test_card_tokens_are_normalized_out_of_the_cleaned_description(tmp_path):
    """Merchant descriptions embed 13-digit processing tokens. They are not account
    numbers, but they trip every shape-based secret scanner and carry nothing the
    ledger can use. §8 keeps the raw text and puts the cleaned form alongside —
    never in place."""
    path = _write(tmp_path, "act.csv", HUB_ACTIVITY)
    result = csvextract.extract_csv(path)
    first = result.records[0]
    assert "1006222401134" in first["raw-description"]
    assert "1006222401134" not in first["normalized-description"]
    assert "EXAMPLE MERCHANT" in first["normalized-description"]


# --- parsing correctness -------------------------------------------------------------


def test_amounts_are_exact_decimals_never_floats(tmp_path):
    path = _write(tmp_path, "transactions.csv", VANGUARD_TXN)
    result = csvextract.extract_csv(path)
    amounts = [record["amount"] for record in result.records]
    assert amounts == ["123.45", "-525.00"]
    assert all(isinstance(Decimal(a), Decimal) for a in amounts)
    # A float path would have produced 525.0 or a binary artifact.
    assert "-525.00" in amounts


def test_dates_are_normalized_to_iso(tmp_path):
    path = _write(tmp_path, "transactions.csv", VANGUARD_TXN)
    result = csvextract.extract_csv(path)
    assert [r["date"] for r in result.records] == ["2024-10-01", "2024-10-02"]


def test_fidelity_preamble_lines_are_skipped_to_find_the_header(tmp_path):
    """`Plan name:` and `Date Range` look like data rows. Guessing the header from
    line shape picked them; the header is now found by asking which candidate makes
    a format match."""
    path = _write(tmp_path, "txn.csv", FIDELITY_TXN)
    result = csvextract.extract_csv(path)
    assert result.source_format == "csv/fidelity-transactions"
    assert len(result.records) == 2
    assert result.records[0]["date"] == "2024-09-15"


def test_quantity_and_price_are_carried_for_brokerage_rows(tmp_path):
    path = _write(tmp_path, "transactions.csv", VANGUARD_TXN)
    buy = csvextract.extract_csv(path).records[1]
    assert buy["quantity"] == "10.5"
    assert buy["price"] == "50.00"
    assert buy["security-id"] == "VTIAX"


def test_zero_fees_are_omitted_rather_than_recorded_as_data(tmp_path):
    """A column of zeros is the absence of a fee, not a fee of zero. Emitting it
    would make every row look like it had a cost."""
    path = _write(tmp_path, "transactions.csv", VANGUARD_TXN)
    for record in csvextract.extract_csv(path).records:
        assert "fees" not in record


# --- refusal behavior ---------------------------------------------------------------


def test_an_unrecognized_csv_is_refused_not_guessed(tmp_path):
    """A plain bank CSV matches no brokerage format. Producing records from it with
    a permissive matcher would be worse than refusing: the numbers would be real
    and the meaning wrong."""
    path = _write(tmp_path, "bank.csv", "Date,Description,Amount,Balance\n"
                                        '2024-03-01,"PAYROLL",-3200.00,1010.00\n')
    with pytest.raises(ValueError, match="no CSV format recognizes"):
        csvextract.extract_csv(path)


def test_a_format_does_not_match_on_a_single_shared_column(tmp_path):
    """Regression: `can_handle` once used an OR over column names, so any CSV with
    a `Date` column was parsed as Fidelity brokerage activity. A format signature
    must require all of its columns."""
    path = _write(tmp_path, "misc.csv", "Date,Note\n2024-01-01,hello\n")
    with pytest.raises(ValueError):
        csvextract.extract_csv(path)


def test_a_utf8_bom_does_not_eat_the_date_column(tmp_path):
    """`csv` folds a BOM into the first field name, so `Date` becomes an unknown
    key and every row silently loses its date — zero records, no error."""
    path = tmp_path / "bom.csv"
    path.write_bytes(VANGUARD_TXN.encode("utf-8-sig"))
    result = csvextract.extract_csv(path)
    assert len(result.records) == 2
    assert result.records[0]["date"] == "2024-10-01"


def test_column_order_does_not_matter(tmp_path):
    """Institutions reorder columns between exports. Mapping by position would
    pair a price with a quantity and produce plausible nonsense."""
    shuffled = ("Amount,Type,Price,Quantity,Account,Name,Symbol,Date,Commissions and Fees\n"
                '"123.45",Dividend,0,0,'
                '"Example Person — Roth IRA — 66123456 (Self-managed)*",'
                "VANGUARD TOTAL INTL STOCK,VTIAX,10/01/2024,0\n")
    path = _write(tmp_path, "shuffled.csv", shuffled)
    record = csvextract.extract_csv(path).records[0]
    assert record["amount"] == "123.45"
    assert record["date"] == "2024-10-01"
    assert record["security-id"] == "VTIAX"


def test_record_ids_are_stable_and_distinct_for_identical_rows(tmp_path):
    """Two identical trades on one day are legitimate and must not collapse into
    one record, while re-parsing the same file must reproduce the same ids."""
    path = _write(tmp_path, "transactions.csv", VANGUARD_TXN)
    first = [r["record-id"] for r in csvextract.extract_csv(path).records]
    second = [r["record-id"] for r in csvextract.extract_csv(path).records]
    assert first == second
    assert len(set(first)) == len(first)


def test_money_parsing_handles_parentheses_and_dashes():
    assert csvextract.parse_money("(1,234.56)") == Decimal("-1234.56")
    assert csvextract.parse_money("$50.00") == Decimal("50.00")
    assert csvextract.parse_money("-") is None
    assert csvextract.parse_money("") is None
    assert csvextract.parse_money("not a number") is None


def test_date_parsing_rejects_impossible_values():
    assert csvextract.parse_date("13/45/2024") is None
    assert csvextract.parse_date("2024-03-01") == "2024-03-01"
    assert csvextract.parse_date("Jan 5, 2024") == "2024-01-05"


# --- through the real extraction boundary -------------------------------------------


def test_a_csv_document_extracts_end_to_end(roots):
    """`extract_document` dispatching to the CSV path, not just the parser alone.

    A `NameError` in the dispatch survived the entire suite because every other
    test called `extract_csv` directly. The seam between "the parser works" and
    "the pipeline uses the parser" is where integration bugs live.
    """
    import hashlib
    import json

    from personal_finance import registry
    from personal_finance.bootstrap import run as bootstrap_run
    from personal_finance.extraction import ExtractorRegistry, extract_document

    bootstrap_run(roots)
    (roots.config / "accounts.yaml").write_text(
        "version: 1\naccounts:\n"
        "  - slug: example-roth\n    institution: example-custodian\n"
        '    last4: "3456"\n    type: retirement\n    owner: self\n'
        '    tax-treatment: retirement-roth\n    opened: "2018-01-01"\n'
        "    balance-assertions: waived\n"
        "    waiver-reason: fixture has no period-end balance\n", encoding="utf-8")
    (roots.config / "employers.yaml").write_text("version: 1\nemployers: []\n",
                                                 encoding="utf-8")

    payload = VANGUARD_TXN.encode()
    digest = hashlib.sha256(payload).hexdigest()
    doc_id = f"d-{digest[:16]}"
    record = {"doc-id": doc_id, "sha256": digest, "size": len(payload),
              "path": f"2024/{doc_id}.csv", "original-filename": "transactions.csv",
              "doc-type": "transactions", "institution": "example-custodian",
              "accounts": ["example-roth"], "owner": "self",
              "retrieved": "2024-10-05", "registered": "2024-10-05T00:00:00+00:00",
              "retrieval": "bulk-export", "description": "test export",
              "status": "active", "history": []}
    (roots.raw / "2024").mkdir(parents=True, exist_ok=True)
    (roots.raw / record["path"]).write_bytes(payload)
    registry.save_record(roots, record)

    path = extract_document(roots, record, ExtractorRegistry([]))
    assert path is not None and path.exists()
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["header"]["source-format"] == "csv/vanguard-transactions"
    assert len(document["records"]) == 2
    for row in document["records"]:
        assert row["account-slug"] == "example-roth", \
            "the reference must be resolved to a slug at extraction time"
        assert "66123456" not in json.dumps(row)
        assert "Example Person" not in json.dumps(row)


def test_an_unmappable_reference_is_reported_not_silently_dropped(tmp_path):
    """A row naming an account configuration cannot resolve must say so. Silent
    omission would make the ledger look complete while missing money."""
    from personal_finance.extraction import _attach_slugs

    records = [{"account-ref": "9999", "record-id": "r"}]
    assert _attach_slugs(None, {"institution": "x"}, records) == 1
    assert "account-slug" not in records[0]


# --- sign convention -------------------------------------------------------------------


def test_a_purchase_with_a_magnitude_amount_gets_a_signed_accounting_amount():
    """Measured on the real corpus: 601 of 650 Vanguard `Buy` rows carry a POSITIVE
    Amount. The column is a trade magnitude, not a cash flow. Booking those verbatim
    would post every purchase as money arriving."""
    record = {"amount": "525.00"}
    csvextract.apply_sign_convention(record, "purchase")
    assert record["amount-accounting"] == "-525.00"
    assert record["sign-convention"] == "magnitude"
    assert record["amount"] == "525.00", "the source's own value is preserved (§8)"


def test_an_already_signed_purchase_is_left_alone():
    record = {"amount": "-525.00"}
    csvextract.apply_sign_convention(record, "purchase")
    assert record["amount-accounting"] == "-525.00"
    assert record["sign-convention"] == "signed"


def test_a_sale_is_an_inflow():
    record = {"amount": "1200.00"}
    csvextract.apply_sign_convention(record, "sale")
    assert record["amount-accounting"] == "1200.00"


def test_an_ignored_kind_gets_no_accounting_amount():
    """`Change in Market Value` is not a transaction; giving it a signed amount
    would invite someone to book it."""
    record = {"amount": "4300.48"}
    csvextract.apply_sign_convention(record, "ignore")
    assert "amount-accounting" not in record


# --- overlapping exports -------------------------------------------------------------


def _txn_doc(doc_id, rows):
    return ({"status": "active", "doc-id": doc_id},
            {"header": {"doc-id": doc_id},
             "records": [dict(type="transaction-row", **r) for r in rows]})


def test_a_narrower_export_contained_in_a_broader_one_is_redundant():
    """Households pull a full history once and a recent slice after. Booking both
    doubles every shared row, and each row is internally consistent, so nothing
    notices until a balance assertion fails against a statement three tiers away."""
    shared = [{"date": "2024-06-01", "amount": "-100.00", "account-slug": "a",
               "security-id": "X"}]
    exs = [_txn_doc("d-full", shared + [{"date": "2020-01-01", "amount": "-5.00",
                                         "account-slug": "a", "security-id": "X"}]),
           _txn_doc("d-slice", shared)]
    redundant = csvextract.redundant_documents(exs)
    assert "d-slice" in redundant and "d-full" not in redundant


def test_two_documents_with_identical_coverage_are_left_alone():
    """Choosing a winner between two equally broad documents is a decision, not a
    derivation, so neither is suppressed and both are reported instead."""
    row = {"date": "2024-06-01", "amount": "-100.00", "account-slug": "a",
           "security-id": "X"}
    assert csvextract.redundant_documents(
        [_txn_doc("d-one", [row]), _txn_doc("d-two", [row])]) == {}


def test_a_partially_overlapping_export_is_not_redundant():
    """Only a wholly contained file is redundant. A recent slice that holds one row
    the archive lacks still has to be booked."""
    exs = [_txn_doc("d-full", [{"date": "2020-01-01", "amount": "-5.00",
                                "account-slug": "a", "security-id": "X"}]),
           _txn_doc("d-slice", [{"date": "2024-06-01", "amount": "-100.00",
                                 "account-slug": "a", "security-id": "X"}])]
    assert csvextract.redundant_documents(exs) == {}


# --- row identity ---------------------------------------------------------------------


def _ids(lines, name="a.csv"):
    import tempfile
    path = pathlib.Path(tempfile.mkdtemp()) / name
    path.write_text("".join(lines))
    return [r["record-id"] for r in csvextract.extract_csv(path).records]


HEADER = "Date,Symbol,Amount,Account\n"


def test_row_identity_survives_an_insertion_above_it():
    """Pulling a wider date range prepends rows. If identity depends on position,
    every existing transaction's import-id changes and the ledger looks like the
    whole file was replaced. Identity that moves when unrelated data arrives is
    not identity."""
    before = _ids([HEADER, "2024-01-02,VTSAX,-100.00,Account 1234\n",
                   "2024-01-03,VTSAX,-200.00,Account 1234\n"])
    after = _ids([HEADER, "2024-01-01,VTSAX,-50.00,Account 1234\n",
                  "2024-01-02,VTSAX,-100.00,Account 1234\n",
                  "2024-01-03,VTSAX,-200.00,Account 1234\n"])
    assert before == after[1:]


def test_identical_rows_stay_distinct():
    """Two genuinely identical trades on one day are legitimate and must not
    collapse into one booking — but the tiebreak is an occurrence counter over
    content, not a row position."""
    ids = _ids([HEADER, "2024-01-02,VTSAX,-100.00,Account 1234\n",
                "2024-01-02,VTSAX,-100.00,Account 1234\n"])
    assert len(set(ids)) == 2
    assert ids[1].endswith("#1")


def test_identity_is_independent_of_file_order_for_a_given_row():
    """Reordering rows must not change any row's identity, only which occurrence
    suffix an exact duplicate receives."""
    forward = _ids([HEADER, "2024-01-02,VTSAX,-100.00,Account 1234\n",
                    "2024-01-03,VTSAX,-200.00,Account 1234\n"])
    reversed_ = _ids([HEADER, "2024-01-03,VTSAX,-200.00,Account 1234\n",
                      "2024-01-02,VTSAX,-100.00,Account 1234\n"])
    assert sorted(forward) == sorted(reversed_)
