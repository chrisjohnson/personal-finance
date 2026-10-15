"""Tests for the T1 extraction framework (§8).

The framework exists because three things must be identical across every
extractor and are easy to get subtly wrong in one of them: money must stay
exact, record identity must be reproducible from the data alone, and a document
that disagrees with its own totals must not proceed. These tests use a tiny
synthetic extractor so the machinery is exercised independently of any real
institution format.
"""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from personal_finance import extraction as ex
from personal_finance.extraction import (
    ExtractionError,
    ExtractorRegistry,
    FormatExtractor,
    TotalsFailure,
    assign_occurrences,
    check_holdings_value,
    check_paystub_net,
    check_statement_totals,
    dumps,
    load_json,
    money,
    price,
    record_id,
)


def complete_record(**overrides):
    record = {
        "doc-id": "d-0123456789abcdef",
        "sha256": "0" * 64,
        "size": 10,
        "path": "_inbox/d-0123456789abcdef.json",
        "original-filename": "feed.json",
        "doc-type": "plaid-transactions",
        "institution": "example-bank",
        "accounts": ["example-checking"],
        "owner": "self",
        "period-start": "2024-03-01",
        "period-end": "2024-03-31",
        "retrieved": "2024-04-01",
        "registered": "2024-04-01T00:00:00+00:00",
        "retrieval": "portal",
        "description": "March activity",
        "status": "active",
        "history": [],
    }
    record.update(overrides)
    return record


class SyntheticExtractor(FormatExtractor):
    """A minimal well-behaved extractor: transcribes, verifies, judges nothing."""

    name = "synthetic/transactions"
    version = "1"
    doc_types = ("plaid-transactions",)

    def __init__(self, *, fail_totals=False, value=None):
        self._fail = fail_totals
        self._value = value

    def can_handle(self, payload):
        return isinstance(payload, dict) and "rows" in payload

    def extract(self, payload, record, roots):
        rows = payload["rows"]
        records = []
        for row in rows:
            rid = record_id(
                "example-checking",
                institution_id=row.get("id"),
                posted_date=row["date"],
                amount=money(row["amount"]),
                raw_description=row["desc"],
            )
            records.append({
                "record-id": rid,
                "type": "transaction-row",
                "source-doc": record["doc-id"],
                "account-slug": "example-checking",
                "date": row["date"],
                "posted-date": row["date"],
                "amount": str(money(row["amount"])),
                "raw-description": row["desc"],
            })
        assign_occurrences(records)
        opening = Decimal(payload.get("opening", "100.00"))
        closing = Decimal(payload.get("closing", "100.00"))
        movement = sum((Decimal(r["amount"]) for r in records), Decimal("0.00"))
        amounts = [movement] if not self._fail else [movement + Decimal("5.00")]
        check = check_statement_totals(opening=opening, closing=closing, transactions=amounts)
        return ex.ExtractionResult(
            source_format=self.name,
            records=records,
            checks=[check],
            accounts=["example-checking"],
        )


def payload(rows=None, opening="100.00", closing="90.00"):
    return {
        "rows": rows if rows is not None else [
            {"id": "tx-1", "date": "2024-03-05", "amount": "-10.00", "desc": "COFFEE"},
        ],
        "opening": opening,
        "closing": closing,
    }


def stage(roots, record, data):
    """Put a raw file and its registry record where the extractor expects them."""
    path = roots.raw / record["path"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    from personal_finance.registry import save_record
    save_record(roots, record)
    return path


# --- money -------------------------------------------------------------------


def test_money_is_exact_and_never_a_float():
    assert money("10.00") == Decimal("10.00")
    assert money(10) == Decimal("10.00")
    assert money(Decimal("0.10")) == Decimal("0.10")
    assert money("$1,234.56") == Decimal("1234.56")
    assert money("(25.00)") == Decimal("-25.00")


def test_money_rounds_half_up_not_bankers():
    """Stated explicitly because Python's default Decimal context is
    ROUND_HALF_EVEN, which would turn 10.005 into 10.00 and surprise anyone
    reading financial code. Institutions publish half-up."""
    assert money("10.005") == Decimal("10.01")
    assert money("10.004") == Decimal("10.00")


def test_price_keeps_more_places_than_an_amount():
    """Per-share prices carry real precision; forcing them to two places would
    corrupt cost basis, and that error stays invisible until a sale."""
    assert price("12.345678") == Decimal("12.345678")
    assert money("12.345678") == Decimal("12.35")


def test_money_rejects_a_float_value():
    """§2 forbids float arithmetic on amounts; the boundary enforces it rather
    than trusting every caller to convert first."""
    with pytest.raises(ExtractionError, match="got a float"):
        money(10.5)


def test_money_rejects_garbage():
    with pytest.raises(ExtractionError):
        money("not money")


def test_load_json_keeps_decimals(tmp_path):
    path = tmp_path / "p.json"
    path.write_text('{"amount": 10.55}', encoding="utf-8")
    loaded = load_json(path)
    assert isinstance(loaded["amount"], Decimal), "floats must not survive parsing"
    assert loaded["amount"] == Decimal("10.55")


def test_dumps_writes_amounts_as_strings():
    text = dumps({"amount": Decimal("10.50")})
    assert '"amount": "10.50"' in text


# --- record identity (§8) ------------------------------------------------------


def test_record_id_uses_the_institution_id_when_present():
    assert record_id("acct", institution_id="tx-9") == "acct:tx-9"


def test_record_id_is_reproducible_without_an_institution_id():
    kwargs = dict(posted_date="2024-03-05", amount=Decimal("-10.00"), raw_description="COFFEE")
    assert record_id("acct", **kwargs) == record_id("acct", **kwargs)


def test_same_transaction_in_two_documents_yields_one_id():
    """The whole deduplication mechanism rests on this."""
    a = record_id("acct", posted_date="2024-03-05", amount=Decimal("-10.00"),
                  raw_description="COFFEE")
    b = record_id("acct", posted_date="2024-03-05", amount=Decimal("-10.00"),
                  raw_description="COFFEE")
    assert a == b


def test_identical_same_day_transactions_get_occurrence_indices():
    """Two identical coffees are two real events. Collapsing them loses money
    silently, which is the worst kind of loss."""
    base = record_id("acct", posted_date="2024-03-05", amount=Decimal("-10.00"),
                     raw_description="COFFEE")
    records = [
        {"record-id": base, "_identity_seed": "same"},
        {"record-id": base, "_identity_seed": "same"},
    ]
    assign_occurrences(records)
    assert records[0]["record-id"] == base
    assert records[1]["record-id"] == f"{base}#1"


def test_record_id_without_the_fallback_fields_is_an_error():
    with pytest.raises(ExtractionError, match="needs posted_date"):
        record_id("acct")


# --- totals checks (§8) ---------------------------------------------------------


def test_statement_totals_pass_and_fail():
    ok = check_statement_totals(
        opening=Decimal("100.00"), closing=Decimal("90.00"),
        transactions=[Decimal("-10.00")],
    )
    assert ok.passed
    bad = check_statement_totals(
        opening=Decimal("100.00"), closing=Decimal("95.00"),
        transactions=[Decimal("-10.00")],
    )
    assert not bad.passed
    assert bad.expected == "90.00" and bad.actual == "95.00"


def test_statement_totals_without_an_opening_balance_is_not_a_failure():
    """A source that never printed an opening balance has no claim to check,
    which is different from a claim that failed."""
    check = check_statement_totals(
        opening=None, closing=Decimal("90.00"), transactions=[Decimal("-10.00")]
    )
    assert check.passed


def test_holdings_value_allows_rounding_noise_but_not_a_misparse():
    assert check_holdings_value(
        quantity=Decimal("100.456"), price=Decimal("12.345"),
        market_value=Decimal("1240.10"),
    ).passed
    assert not check_holdings_value(
        quantity=Decimal("100"), price=Decimal("12.34"), market_value=Decimal("123.40")
    ).passed


def test_paystub_lines_must_sum_to_net():
    assert check_paystub_net(
        earnings=[Decimal("1000.00")], deductions=[Decimal("200.00"), Decimal("50.00")],
        net=Decimal("750.00"),
    ).passed
    assert not check_paystub_net(
        earnings=[Decimal("1000.00")], deductions=[Decimal("200.00")], net=Decimal("900.00")
    ).passed


# --- dispatch -------------------------------------------------------------------


def test_registry_selects_by_content_then_doc_type():
    extractors = ExtractorRegistry([SyntheticExtractor()])
    assert extractors.select(complete_record(), payload()).name == "synthetic/transactions"


def test_registry_rejects_ambiguous_extractors():
    """Two extractors claiming one payload is a bug in the tooling, and picking
    arbitrarily would make output depend on registration order."""
    class Rival(SyntheticExtractor):
        name = "rival/transactions"

    registry = ExtractorRegistry([SyntheticExtractor(), Rival()])
    with pytest.raises(ExtractionError, match="claim this payload"):
        registry.select(complete_record(), payload())


def test_no_extractor_is_a_loud_failure(roots):
    from personal_finance.bootstrap import run as bootstrap_run
    from personal_finance.registry import save_record

    bootstrap_run(roots)
    record = complete_record()
    save_record(roots, record)
    path = roots.raw / record["path"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"unexpected": true}', encoding="utf-8")
    with pytest.raises(ExtractionError, match="no extractor"):
        ex.extract_document(roots, record, ExtractorRegistry([]))


# --- the pipeline -----------------------------------------------------------------


def test_extraction_refuses_an_incomplete_registry_record(roots):
    """Registration must be finalized first; extracting a document nobody has
    described yet would produce provenance pointing at a <UNKNOWN>."""
    from personal_finance.bootstrap import run as bootstrap_run

    bootstrap_run(roots)
    record = complete_record(description="<UNKNOWN: description>")
    stage(roots, record, payload())
    with pytest.raises(ExtractionError, match="incomplete"):
        ex.extract_document(roots, record, ExtractorRegistry([SyntheticExtractor()]))


def test_totals_failure_writes_nothing(roots):
    """§8: an extraction that fails its own document's totals is not ingested
    further. Writing it anyway and flagging it would let the bad file be read
    by the next tier."""
    from personal_finance.bootstrap import run as bootstrap_run
    from personal_finance.registry import save_record

    bootstrap_run(roots)
    record = complete_record()
    save_record(roots, record)
    path = roots.raw / record["path"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload(opening="100.00", closing="999.00")), encoding="utf-8")

    with pytest.raises(TotalsFailure, match="not ingested further"):
        ex.extract_document(roots, record, ExtractorRegistry([SyntheticExtractor()]))
    assert not ex.extraction_path(roots, record).exists()


def test_successful_extraction_writes_a_valid_header(roots):
    from personal_finance.bootstrap import run as bootstrap_run

    bootstrap_run(roots)
    record = complete_record()
    stage(roots, record, payload())
    out = ex.extract_document(roots, record, ExtractorRegistry([SyntheticExtractor()]))
    assert out and out.exists()
    document = json.loads(out.read_text(encoding="utf-8"))
    assert document["header"]["doc-id"] == record["doc-id"]
    assert document["header"]["totals-check"]["passed"] is True
    assert document["records"][0]["type"] == "transaction-row"


def test_re_extraction_is_byte_identical(roots):
    """§13: regenerating from unchanged inputs produces no diff. The timestamp
    is the only thing that wants to move, and it must not."""
    from personal_finance.bootstrap import run as bootstrap_run

    bootstrap_run(roots)
    record = complete_record()
    stage(roots, record, payload())
    extractors = ExtractorRegistry([SyntheticExtractor()])
    first = ex.extract_document(roots, record, extractors)
    before = first.read_bytes()
    second = ex.extract_document(roots, record, extractors)
    assert before == second.read_bytes(), "second extraction changed the file"
    assert first == second


def test_unreadable_pdfs_are_recorded_not_silently_skipped(roots):
    """A PDF that yields nothing must still produce an extraction file, or
    "not extracted" is indistinguishable from "nothing in it" (§13). The reason
    must also say *why* — a truncated file and an unsupported format are
    different problems with different fixes."""
    from personal_finance.bootstrap import run as bootstrap_run
    from personal_finance.registry import save_record

    bootstrap_run(roots)
    record = complete_record(**{
        "doc-type": "statement",
        "path": "_inbox/d-0123456789abcdef.pdf",
        "original-filename": "statement.pdf",
    })
    save_record(roots, record)
    pdf = roots.raw / record["path"]
    pdf.parent.mkdir(parents=True, exist_ok=True)
    pdf.write_bytes(b"%PDF-1.4 not really a pdf\n")
    out = ex.extract_document(roots, record, ExtractorRegistry([]))
    document = json.loads(out.read_text(encoding="utf-8"))
    assert document["records"][0]["type"] == "raw-payload"
    reason = document["records"][0]["reason"]
    assert "statement PDF" in reason and "unreadable document" in reason, reason


def test_non_pdf_binaries_still_fall_back(roots):
    from personal_finance.bootstrap import run as bootstrap_run
    from personal_finance.registry import save_record

    bootstrap_run(roots)
    record = complete_record(**{
        "doc-type": "other",
        "path": "_inbox/d-0123456789abcdef.bin",
        "original-filename": "export.dat",
    })
    save_record(roots, record)
    blob = roots.raw / record["path"]
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(b"\x00\x01\x02 proprietary")
    out = ex.extract_document(roots, record, ExtractorRegistry([]))
    document = json.loads(out.read_text(encoding="utf-8"))
    assert "no text extractor" in document["records"][0]["reason"]


def test_a_recognized_statement_pdf_produces_a_summary_record(roots):
    """The payoff path: a real-shaped statement PDF becomes a statement-summary
    record, which is the only thing §9.7 balance assertions are generated from."""
    import sys
    sys.path.insert(0, str(roots.repo))
    from tests.test_pdfstat import overview_page  # noqa: E402

    from personal_finance.bootstrap import run as bootstrap_run
    from personal_finance.registry import save_record

    bootstrap_run(roots)
    record = complete_record(**{
        "doc-type": "statement",
        "path": "_inbox/d-0123456789abcdef.pdf",
        "original-filename": "2024-03-31_statement.pdf",
        "accounts": ["example-checking"],
    })
    save_record(roots, record)
    pdf = roots.raw / record["path"]
    pdf.parent.mkdir(parents=True, exist_ok=True)
    pdf.write_bytes(overview_page())
    out = ex.extract_document(roots, record, ExtractorRegistry([]))
    document = json.loads(out.read_text(encoding="utf-8"))
    row = document["records"][0]
    assert row["type"] == "statement-summary"
    assert row["closing-balance"] == "12345.67"
    assert row["period-end"] == "2024-03-31"
    assert row["account-slug"] == "example-checking"
    assert document["header"]["source-format"].startswith("pdf/")


def test_missing_raw_file_is_an_error(roots):
    from personal_finance.bootstrap import run as bootstrap_run
    from personal_finance.registry import save_record

    bootstrap_run(roots)
    record = complete_record()
    save_record(roots, record)
    with pytest.raises(ExtractionError, match="raw file missing"):
        ex.extract_document(roots, record, ExtractorRegistry([SyntheticExtractor()]))
