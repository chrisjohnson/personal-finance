"""Tests for the Plaid transactions extractor.

Every payload here is invented: fake account ids, fake transaction ids, round
amounts, no real institution names (AGENTS.md Rule 1 — synthetic, never
redacted). The cases are the ones Plaid's own documented behavior makes
possible, especially the ones that would silently corrupt the ledger: a partial
page, a repeated id, an unmapped account, a pending row.
"""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from personal_finance import extraction as ex
from personal_finance.bootstrap import run as bootstrap_run
from personal_finance.extraction import ExtractionError, ExtractorRegistry, TotalsFailure
from personal_finance.plaid import AccountResolver
from personal_finance.plaid_extractors import PlaidTransactionsExtractor
from personal_finance.registry import save_record

PLAID_ACCOUNT = "plaid-acct-0001"
SLUG = "example-checking"

CONFIG = f"""\
version: 1
items:
  - slug: example-item
    institution: example-bank
    item-id: item-sandbox-abc
    environment: sandbox
    products: [transactions]
    accounts:
      - plaid-account-id: {PLAID_ACCOUNT}
        account-slug: {SLUG}
        mask: "0000"
        type: depository
        subtype: checking
"""


@pytest.fixture
def ready(roots):
    bootstrap_run(roots)
    (roots.config / "plaid.yaml").write_text(CONFIG, encoding="utf-8")
    return roots


def record_for(doc_id="d-aabbccddeeff0011", **overrides):
    record = {
        "doc-id": doc_id,
        "sha256": "1" * 64,
        "size": 100,
        "path": f"_inbox/{doc_id}.json",
        "original-filename": "sync.json",
        "doc-type": "plaid-transactions",
        "institution": "example-bank",
        "accounts": [SLUG],
        "owner": "self",
        "retrieved": "2024-04-01",
        "registered": "2024-04-01T00:00:00+00:00",
        "retrieval": "plaid api",
        "description": "March transactions",
        "status": "active",
        "history": [],
    }
    record.update(overrides)
    return record


def stage(roots, record, payload):
    path = roots.raw / record["path"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    save_record(roots, record)
    return path


def registry_for(roots):
    return ExtractorRegistry([PlaidTransactionsExtractor(AccountResolver(roots))])


def tx(txid="tx-1", amount="10.00", **extra):
    base = {
        "transaction_id": txid,
        "account_id": PLAID_ACCOUNT,
        "date": "2024-03-05",
        "name": "Coffee Shop",
        "amount": amount,
        "pending": False,
        "iso_currency_code": "USD",
    }
    base.update(extra)
    return base


# --- shape handling ----------------------------------------------------------


def test_transactions_get_shape(ready):
    record = record_for()
    stage(ready, record, {"transactions": [tx()]})
    out = ex.extract_document(ready, record, registry_for(ready))
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["header"]["source-format"] == "plaid/transactions-get"
    row = doc["records"][0]
    assert row["type"] == "transaction-row"
    assert row["record-id"] == f"{SLUG}:tx-1"


def test_transactions_sync_shape(ready):
    record = record_for()
    stage(ready, record, {
        "added": [tx("tx-1")],
        "modified": [tx("tx-2", amount="20.00")],
        "removed": [{"transaction_id": "tx-0", "account_id": PLAID_ACCOUNT}],
        "next_cursor": "cursor-xyz",
        "has_more": False,
    })
    out = ex.extract_document(ready, record, registry_for(ready))
    doc = json.loads(out.read_text(encoding="utf-8"))
    kinds = [r["type"] for r in doc["records"]]
    assert kinds == ["transaction-row", "transaction-row", "delta-removal"]
    assert doc["records"][0]["delta"] == "added"
    assert doc["records"][1]["delta"] == "modified"
    assert doc["records"][2]["removed-transaction-id"] == "tx-0"


# --- sign convention -----------------------------------------------------------


def test_plaid_sign_is_kept_verbatim_and_normalized_alongside(ready):
    """Plaid says spending is positive; the ledger says an asset increases with
    a debit. Both are stored so nobody has to guess which convention produced a
    number, and a double-flip becomes visible instead of plausible."""
    record = record_for()
    stage(ready, record, {"transactions": [tx(amount="23.45")]})
    doc = json.loads(ex.extract_document(ready, record, registry_for(ready)).read_text())
    row = doc["records"][0]
    assert row["amount"] == "23.45"
    assert row["amount-accounting"] == "-23.45"
    assert row["sign-convention"] == "positive-is-outflow"


def test_inflow_is_negated_the_other_way(ready):
    record = record_for()
    stage(ready, record, {"transactions": [tx(amount="-100.00")]})
    doc = json.loads(ex.extract_document(ready, record, registry_for(ready)).read_text())
    assert doc["records"][0]["amount"] == "-100.00"
    assert doc["records"][0]["amount-accounting"] == "100.00"


def test_amounts_stay_exact_decimals(ready):
    record = record_for()
    stage(ready, record, {"transactions": [tx(amount="1234.56")]})
    text = ex.extract_document(ready, record, registry_for(ready)).read_text(encoding="utf-8")
    doc = json.loads(text)
    assert doc["records"][0]["amount"] == "1234.56"
    assert doc["records"][0]["amount-accounting"] == "-1234.56"


# --- faithfulness (§8) ----------------------------------------------------------


def test_original_description_is_the_raw_value_and_name_is_normalized(ready):
    """§8: raw preserved verbatim, normalized stored alongside, never in place."""
    record = record_for()
    stage(ready, record, {"transactions": [tx(
        original_description="SQ 1234 COFFEE SHOP #5 SAN FRANCISCO CA",
        name="Coffee Shop",
    )]})
    doc = json.loads(ex.extract_document(ready, record, registry_for(ready)).read_text())
    row = doc["records"][0]
    assert row["raw-description"] == "SQ 1234 COFFEE SHOP #5 SAN FRANCISCO CA"
    assert row["normalized-description"] == "Coffee Shop"


def test_plaid_category_is_transcribed_not_applied(ready):
    """A third party's judgment is a fact about the payload. The ledger account
    comes from config rules (§9.12), never from here."""
    record = record_for()
    stage(ready, record, {"transactions": [tx(
        personal_finance_category={"primary": "FOOD_AND_DRINK", "detailed": "COFFEE_AND_TEAS"}
    )]})
    doc = json.loads(ex.extract_document(ready, record, registry_for(ready)).read_text())
    assert doc["records"][0]["category"] == {
        "scheme": "plaid-personal-finance-category",
        "level-1": "FOOD_AND_DRINK",
        "level-2": "COFFEE_AND_TEAS",
    }
    assert "ledger-account" not in doc["records"][0]


def test_pending_rows_are_recorded_and_flagged(ready):
    """§9.4 excludes pending from the ledger, but §8 says extraction transcribes
    what the document says. Recording with a warning keeps both true."""
    record = record_for()
    stage(ready, record, {"transactions": [tx(pending=True)]})
    out = ex.extract_document(ready, record, registry_for(ready))
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["records"][0]["pending"] is True
    assert any("pending" in w for w in doc["header"]["warnings"])


def test_authorized_date_is_kept_separate_from_posted(ready):
    """§9.4: the ledger date is the posted date; the original date is metadata."""
    record = record_for()
    stage(ready, record, {"transactions": [tx(
        date="2024-03-07", authorized_date="2024-03-05"
    )]})
    doc = json.loads(ex.extract_document(ready, record, registry_for(ready)).read_text())
    row = doc["records"][0]
    assert row["date"] == "2024-03-07"
    assert row["posted-date"] == "2024-03-07"
    assert row["transaction-date"] == "2024-03-05"


def test_no_transaction_date_is_a_hard_error(ready):
    record = record_for()
    stage(ready, record, {"transactions": [
        {"transaction_id": "t", "account_id": PLAID_ACCOUNT, "amount": "1.00"}
    ]})
    with pytest.raises(ExtractionError, match="no date"):
        ex.extract_document(ready, record, registry_for(ready))


def test_no_amount_is_a_hard_error(ready):
    record = record_for()
    stage(ready, record, {"transactions": [
        {"transaction_id": "t", "account_id": PLAID_ACCOUNT, "date": "2024-03-01"}
    ]})
    with pytest.raises(ExtractionError, match="expected a decimal"):
        ex.extract_document(ready, record, registry_for(ready))


# --- integrity gates --------------------------------------------------------------


def test_partial_page_is_refused(ready):
    """`has_more: true` means the fetch is not the whole story. Writing it as a
    completed extraction would make the ledger look current while silently
    missing rows — worse than an obvious gap."""
    record = record_for()
    stage(ready, record, {
        "added": [tx()], "removed": [], "modified": [],
        "next_cursor": "c", "has_more": True,
    })
    with pytest.raises(TotalsFailure, match="fetch-completeness"):
        ex.extract_document(ready, record, registry_for(ready))
    assert not ex.extraction_path(ready, record).exists()


def test_duplicate_transaction_ids_are_refused(ready):
    """§13: no import-id may appear twice. A payload that repeats one is
    internally inconsistent and must not be transcribed as though it were fine."""
    record = record_for()
    stage(ready, record, {"transactions": [tx("tx-dup"), tx("tx-dup")]})
    with pytest.raises(TotalsFailure, match="unique-transaction-ids"):
        ex.extract_document(ready, record, registry_for(ready))


def test_unmapped_plaid_account_is_a_hard_error(ready):
    """Inventing a slug would produce a record-id that never matches the real
    one, and the transaction would appear to belong to nobody."""
    record = record_for()
    stage(ready, record, {"transactions": [tx(account_id="plaid-acct-unknown")]})
    with pytest.raises(ExtractionError, match="not mapped in"):
        ex.extract_document(ready, record, registry_for(ready))


def test_transaction_without_account_id_is_a_hard_error(ready):
    record = record_for()
    stage(ready, record, {"transactions": [{"transaction_id": "t", "date": "2024-03-01", "amount": "1.00"}]})
    with pytest.raises(ExtractionError, match="no account_id"):
        ex.extract_document(ready, record, registry_for(ready))


# --- output contract ---------------------------------------------------------------


def test_extraction_validates_against_the_schema(ready):
    from personal_finance.validate import validate_instance

    record = record_for()
    stage(ready, record, {"transactions": [
        tx("tx-1", personal_finance_category={"primary": "SHOPPING", "detailed": "GENERAL"}),
        tx("tx-2", amount="-50.00", merchant_name="Example Mart", payment_channel="in store"),
    ], "accounts": [{"account_id": PLAID_ACCOUNT}]})
    out = ex.extract_document(ready, record, registry_for(ready))
    document = json.loads(out.read_text(encoding="utf-8"))
    errors = validate_instance(ready, "extraction", document, out.name)
    assert not errors, "\n".join(e.render() for e in errors)


def test_sync_output_validates_against_the_schema(ready):
    from personal_finance.validate import validate_instance

    record = record_for()
    stage(ready, record, {
        "added": [tx("tx-1")],
        "modified": [],
        "removed": [{"transaction_id": "tx-0", "account_id": PLAID_ACCOUNT}],
        "next_cursor": "cursor-1", "has_more": False,
    })
    out = ex.extract_document(ready, record, registry_for(ready))
    document = json.loads(out.read_text(encoding="utf-8"))
    errors = validate_instance(ready, "extraction", document, out.name)
    assert not errors, "\n".join(e.render() for e in errors)


def test_re_extraction_is_byte_identical(ready):
    record = record_for()
    stage(ready, record, {"transactions": [tx()]})
    extractors = registry_for(ready)
    path = ex.extract_document(ready, record, extractors)
    before = path.read_bytes()
    assert ex.extract_document(ready, record, extractors) == path
    assert before == path.read_bytes()


def test_amounts_are_strings_in_the_serialized_file(ready):
    """A float anywhere in T1 is a §2 violation that survives into every
    downstream consumer."""
    record = record_for()
    stage(ready, record, {"transactions": [tx(amount="0.10")]})
    text = ex.extract_document(ready, record, registry_for(ready)).read_text(encoding="utf-8")
    assert '"amount": "0.10"' in text
    assert '"amount": 0.1' not in text
