"""Tests for the Plaid liabilities extractor (2f).

Synthetic payloads. The test that matters most is the one asserting
`account_number` never reaches T1: Plaid sends it on mortgages and loans, and a
full account number one tier away from `raw/` is a Rule 1 violation that
propagates into everything derived downstream.
"""

from __future__ import annotations

import json

import pytest

from personal_finance import extraction as ex
from personal_finance.bootstrap import run as bootstrap_run
from personal_finance.extraction import ExtractionError, ExtractorRegistry
from personal_finance.plaid import AccountResolver
from personal_finance.plaid_extractors import PlaidLiabilitiesExtractor
from personal_finance.registry import save_record

CREDIT = "liab-credit-1"
MORTGAGE = "liab-mortgage-1"
STUDENT = "liab-student-1"
LOC = "liab-loc-1"

CONFIG = """\
version: 1
items:
  - slug: bank-item
    institution: example-bank
    accounts:
      - plaid-account-id: liab-credit-1
        account-slug: example-visa
      - plaid-account-id: liab-mortgage-1
        account-slug: home-mortgage
      - plaid-account-id: liab-student-1
        account-slug: student-loan
      - plaid-account-id: liab-loc-1
        account-slug: home-equity-line
"""


@pytest.fixture
def ready(roots):
    bootstrap_run(roots)
    (roots.config / "plaid.yaml").write_text(CONFIG, encoding="utf-8")
    return roots


def record_for(doc_id="d-1111111111111111"):
    return {
        "doc-id": doc_id, "sha256": "3" * 64, "size": 100,
        "path": f"_inbox/{doc_id}.json", "original-filename": "liab.json",
        "doc-type": "plaid-liabilities", "institution": "example-bank",
        "accounts": [], "owner": "self", "period-end": "2024-03-31",
        "retrieved": "2024-04-01", "registered": "2024-04-01T00:00:00+00:00",
        "retrieval": "plaid api", "description": "Liability snapshot",
        "status": "active", "history": [],
    }


def stage(roots, record, payload):
    path = roots.raw / record["path"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    save_record(roots, record)


def extractors(roots):
    return ExtractorRegistry([PlaidLiabilitiesExtractor(AccountResolver(roots))])


def run(roots, payload, doc_id="d-1111111111111111"):
    record = record_for(doc_id)
    stage(roots, record, payload)
    out = ex.extract_document(roots, record, extractors(roots))
    return json.loads(out.read_text(encoding="utf-8"))


def by_type(doc, liability_type):
    return [r for r in doc["records"] if r.get("liability-type") == liability_type]


# --- balance mapping -----------------------------------------------------------


def test_credit_balance_comes_from_the_statement_and_says_so(ready):
    doc = run(ready, {"liabilities": {"credit": [{
        "account_id": CREDIT, "last_statement_balance": 1234.56,
        "minimum_payment_amount": 35.0, "is_overdue": False,
        "next_payment_due_date": "2024-04-15", "cash_advance_limit": 2000.0,
        "aprs": [{"apr_type": "purchase", "apr_percentage": 24.99,
                  "balance_subject_to_apr": 1234.56}],
    }], "mortgage": [], "student": [], "loan": [], "line_of_credit": []}})
    row = by_type(doc, "credit")[0]
    assert row["balance"] == "1234.56"
    assert row["balance-source"] == "last_statement_balance"
    assert row["minimum-payment"] == "35.00"
    assert row["due-date"] == "2024-04-15"
    assert row["apr"] == "24.9900"


def test_mortgage_balance_is_null_with_a_reason_not_a_guess(ready):
    """Plaid's mortgage object has no current principal balance. Filling it from
    origination_principal_amount would put a number in the ledger that no
    document states — the exact failure §2 forbids."""
    doc = run(ready, {"liabilities": {
        "credit": [], "student": [], "loan": [], "line_of_credit": [],
        "mortgage": [{
        "account_id": MORTGAGE, "account_number": "123456789012",
        "origination_principal_amount": 400000.0, "interest_rate": {"type": "fixed", "percentage": 6.5},
        "maturity_date": "2050-06-01", "escrow_balance": 3200.0, "has_pmi": False,
        "ytd_interest_paid": 19000.0, "ytd_principal_paid": 2100.0,
        "loan_type_description": "Conventional", "loan_term": "30 years",
        "property_address": {"street": "100 Example Way", "city": "Springfield",
                             "region": "IL", "postal_code": "00000", "country": "US"},
        }]}})
    row = by_type(doc, "mortgage")[0]
    assert row["balance"] is None
    assert "no current principal balance" in row["balance-note"]
    assert row["original-principal"] == "400000.00"
    assert row["apr"] == "6.5000"
    assert row["property-address"]["city"] == "Springfield"


def test_student_loan_uses_its_own_principal_field(ready):
    doc = run(ready, {"liabilities": {
        "credit": [], "mortgage": [], "loan": [], "line_of_credit": [],
        "student": [{
        "account_id": STUDENT, "principal_balance_amount": 25000.0,
        "interest_rate_percentage": 5.5, "loan_status": "repayment",
        "is_federal": True, "guarantor": "Example Guarantor",
        "repayment_plan_description": "Standard", "servicer_address": {
            "street": "1 Servicer Rd", "city": "Nowhere", "region": "TX",
            "postal_code": "00000", "country": "US"},
        }]}})
    row = by_type(doc, "student")[0]
    assert row["balance"] == "25000.00"
    assert row["balance-source"] == "principal_balance_amount"
    assert row["is-federal"] is True
    assert row["servicer-address"]["city"] == "Nowhere"


def test_line_of_credit_uses_principal_balance(ready):
    doc = run(ready, {"liabilities": {
        "credit": [], "mortgage": [], "student": [], "loan": [],
        "line_of_credit": [{"account_id": LOC, "principal_balance": 5000.0,
                            "credit_limit": 20000.0, "available_credit": 15000.0,
                            "finance_charges": 42.0, "draw_period_end_date": "2026-01-01"}],
    }})
    row = by_type(doc, "line-of-credit")[0]
    assert row["balance"] == "5000.00"
    assert row["credit-limit"] == "20000.00"
    assert row["available-credit"] == "15000.00"
    assert row["draw-period-end-date"] == "2026-01-01"


# --- Rule 1 guard -----------------------------------------------------------------


def test_account_number_never_reaches_the_extraction(ready):
    """Rule 1 / §5.6: a full account number exists only in `raw/`. T1 is in the
    private repo, which is not the same as permitted — the ledger and everything
    derived from it would inherit the number."""
    doc = run(ready, {"liabilities": {
        "mortgage": [{"account_id": MORTGAGE, "account_number": "9876543210"}],
        "credit": [], "student": [], "loan": [], "line_of_credit": [],
    }})
    text = json.dumps(doc)
    assert "9876543210" not in text, "the number itself must not survive"
    # The word appears in the warning that names what was withheld; what must
    # not appear is the field, on any record.
    for row in doc["records"]:
        assert not any(k.lower().replace("-", "_") == "account_number" for k in row)
    assert any("withheld account_number" in w for w in doc["header"]["warnings"])


def test_the_withholding_is_announced_not_silent(ready):
    """A reader comparing T1 to the raw file must be able to tell the field was
    removed on purpose from the parser having missed it."""
    doc = run(ready, {"liabilities": {
        "loan": [{"account_id": "liab-credit-1", "account_number": "5551234500",
                  "principal_balance": 100.0}],
        "credit": [], "mortgage": [], "student": [], "line_of_credit": [],
    }})
    assert any("withheld" in w for w in doc["header"]["warnings"])


# --- integrity ---------------------------------------------------------------------


def test_unmapped_liability_account_is_a_hard_error(ready):
    record = record_for("d-2222222222222222")
    stage(ready, record, {"liabilities": {
        "credit": [{"account_id": "ghost", "last_statement_balance": 1.0}],
        "mortgage": [], "student": [], "loan": [], "line_of_credit": [],
    }})
    with pytest.raises(ExtractionError, match="not mapped in"):
        ex.extract_document(ready, record, extractors(ready))


def test_unknown_category_is_warned_about(ready):
    doc = run(ready, {"liabilities": {
        "credit": [], "mortgage": [], "student": [], "loan": [],
        "line_of_credit": [], "auto_lease": [{"account_id": CREDIT}],
    }})
    assert any("not recognized" in w for w in doc["header"]["warnings"])


def test_empty_payload_produces_a_recorded_warning(ready):
    doc = run(ready, {"liabilities": {
        "credit": [], "mortgage": [], "student": [], "loan": [], "line_of_credit": [],
    }})
    assert doc["records"] == []
    assert any("no records" in w for w in doc["header"]["warnings"])


# --- output contract -----------------------------------------------------------------


def test_full_liabilities_payload_validates_against_the_schema(ready):
    from personal_finance.validate import validate_instance

    doc = run(ready, {"liabilities": {
        "credit": [{"account_id": CREDIT, "last_statement_balance": 10.0,
                    "aprs": [{"apr_type": "purchase", "apr_percentage": 1.0}]}],
        "mortgage": [{"account_id": MORTGAGE, "origination_principal_amount": 1.0}],
        "student": [{"account_id": STUDENT, "principal_balance_amount": 1.0}],
        "loan": [],
        "line_of_credit": [{"account_id": LOC, "principal_balance": 1.0}],
    }}, doc_id="d-3333333333333333")
    errors = validate_instance(ready, "extraction", doc, "liabilities.json")
    assert not errors, "\n".join(e.render() for e in errors)


def test_liability_extraction_is_byte_identical_on_rerun(ready):
    record = record_for("d-4444444444444444")
    payload = {"liabilities": {
        "credit": [{"account_id": CREDIT, "last_statement_balance": 42.0}],
        "mortgage": [], "student": [], "loan": [], "line_of_credit": [],
    }}
    stage(ready, record, payload)
    registry = extractors(ready)
    path = ex.extract_document(ready, record, registry)
    before = path.read_bytes()
    assert ex.extract_document(ready, record, registry) == path
    assert before == path.read_bytes()
