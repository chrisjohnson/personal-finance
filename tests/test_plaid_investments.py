"""Tests for the Plaid holdings and investments extractors (2e).

All payloads are invented. The cases that matter are the ones where a wrong
classification is invisible: a Vanguard money-market sweep that would otherwise
be booked as taxable interest income, a trade whose direction the map cannot
decide, a holding whose quantity-times-price does not equal its stated value.
"""

from __future__ import annotations

import json
from decimal import Decimal

import pytest

from personal_finance import extraction as ex
from personal_finance.bootstrap import run as bootstrap_run
from personal_finance.extraction import ExtractionError, ExtractorRegistry, TotalsFailure
from personal_finance.plaid import AccountResolver
from personal_finance.plaid_extractors import (
    PlaidHoldingsExtractor,
    PlaidInvestmentsExtractor,
)
from personal_finance.registry import save_record

VANGUARD_ACCOUNT = "vg-acct-1"
FIDELITY_ACCOUNT = "fd-acct-1"

CONFIG = """\
version: 1
items:
  - slug: vanguard-item
    institution: vanguard
    accounts:
      - plaid-account-id: vg-acct-1
        account-slug: vanguard-roth
  - slug: fidelity-item
    institution: fidelity
    accounts:
      - plaid-account-id: fd-acct-1
        account-slug: fidelity-brokerage
"""


@pytest.fixture
def ready(roots):
    bootstrap_run(roots)
    (roots.config / "plaid.yaml").write_text(CONFIG, encoding="utf-8")
    return roots


def record_for(doc_id, doc_type, institution, **overrides):
    record = {
        "doc-id": doc_id,
        "sha256": "2" * 64,
        "size": 100,
        "path": f"_inbox/{doc_id}.json",
        "original-filename": "fetch.json",
        "doc-type": doc_type,
        "institution": institution,
        "accounts": [],
        "owner": "self",
        "period-end": "2024-03-31",
        "retrieved": "2024-04-01",
        "registered": "2024-04-01T00:00:00+00:00",
        "retrieval": "plaid api",
        "description": "March positions",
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


def extractors(roots):
    return ExtractorRegistry([
        PlaidHoldingsExtractor(AccountResolver(roots)),
        PlaidInvestmentsExtractor(AccountResolver(roots)),
    ])


def run(roots, record, payload):
    stage(roots, record, payload)
    out = ex.extract_document(roots, record, extractors(roots))
    assert out is not None
    return json.loads(out.read_text(encoding="utf-8"))


SEC = {
    "security_id": "sec-vti",
    "name": "Total Market Index",
    "ticker_symbol": "VTI",
    "type": "etf",
    "subtype": "etf",
    "is_cash_equivalent": False,
    "close_price": 250.0,
    "close_price_as_of": "2024-03-29",
    "iso_currency_code": "USD",
    "cusip": None, "isin": None, "sedol": None, "figi": None,
    "institution_security_id": None, "institution_id": None,
    "proxy_security_id": None, "market_identifier_code": None,
    "update_datetime": None, "unofficial_currency_code": None,
}


# --- holdings ----------------------------------------------------------------


def test_holdings_produce_security_and_holding_records(ready):
    record = record_for("d-hold0000000001", "plaid-holdings", "vanguard")
    doc = run(ready, record, {
        "accounts": [{"account_id": VANGUARD_ACCOUNT}],
        "holdings": [{
            "account_id": VANGUARD_ACCOUNT, "security_id": "sec-vti",
            "quantity": 10, "institution_price": 250.0, "institution_value": 2500.0,
            "institution_price_as_of": "2024-03-29", "cost_basis": 2000.0,
            "vested_quantity": None, "vested_value": None,
            "iso_currency_code": "USD", "unofficial_currency_code": None,
            "institution_price_datetime": None, "tax_lots": [],
        }],
        "securities": [SEC],
    })
    types = [r["type"] for r in doc["records"]]
    assert "security" in types and "holding" in types
    holding = next(r for r in doc["records"] if r["type"] == "holding")
    assert holding["account-slug"] == "vanguard-roth"
    assert holding["quantity"] == "10.000000"
    assert holding["market-value"] == "2500.00"
    assert doc["header"]["totals-check"]["passed"] is True


def test_empty_tax_lots_is_preserved_as_a_fact(ready):
    """An empty array means the institution provides no lot-level data. Dropping
    the key would make 'none provided' indistinguishable from 'not asked'."""
    record = record_for("d-hold0000000002", "plaid-holdings", "vanguard")
    doc = run(ready, record, {
        "holdings": [{
            "account_id": VANGUARD_ACCOUNT, "security_id": "sec-vti", "quantity": 1,
            "institution_price": 100.0, "institution_value": 100.0,
            "institution_price_as_of": "2024-03-29", "tax_lots": [],
        }],
        "securities": [SEC],
    })
    holding = next(r for r in doc["records"] if r["type"] == "holding")
    assert holding["tax-lots"] == []


def test_tax_lots_are_transcribed(ready):
    record = record_for("d-hold0000000003", "plaid-holdings", "vanguard")
    doc = run(ready, record, {
        "holdings": [{
            "account_id": VANGUARD_ACCOUNT, "security_id": "sec-vti", "quantity": 30,
            "institution_price": 100.0, "institution_value": 3000.0,
            "institution_price_as_of": "2024-03-29",
            "tax_lots": [
                {"id": "lot-1", "quantity": 10, "cost_basis": 800.0, "price": 80.0,
                 "purchase_date": "2019-01-15", "trader_id": None},
                {"id": "lot-2", "quantity": 20, "cost_basis": 1600.0, "price": 80.0,
                 "purchase_date": "2021-06-01", "trader_id": None},
            ],
        }],
        "securities": [SEC],
    })
    holding = next(r for r in doc["records"] if r["type"] == "holding")
    assert len(holding["tax-lots"]) == 2
    assert holding["tax-lots"][0]["purchase-date"] == "2019-01-15"
    assert holding["tax-lots"][0]["basis"] == "800.00"


def test_holdings_value_mismatch_is_refused(ready):
    """quantity x price must equal the stated value within tolerance. A gross
    mismatch means a mis-parsed field, and a wrong position value propagates
    into every later gain."""
    record = record_for("d-hold0000000004", "plaid-holdings", "vanguard")
    stage(ready, record, {
        "holdings": [{
            "account_id": VANGUARD_ACCOUNT, "security_id": "sec-vti", "quantity": 10,
            "institution_price": 250.0, "institution_value": 9999.0,
            "institution_price_as_of": "2024-03-29", "tax_lots": [],
        }],
        "securities": [SEC],
    })
    with pytest.raises(TotalsFailure, match="holdings-value"):
        ex.extract_document(ready, record, extractors(ready))


def test_rounding_noise_is_tolerated(ready):
    """Institutions round per lot and price at different times. A one-dollar
    tolerance catches a mis-parse without producing a wall of rounding noise."""
    record = record_for("d-hold0000000005", "plaid-holdings", "vanguard")
    doc = run(ready, record, {
        "holdings": [{
            "account_id": VANGUARD_ACCOUNT, "security_id": "sec-vti",
            "quantity": 100.456, "institution_price": 12.345,
            "institution_value": 1240.10, "institution_price_as_of": "2024-03-29",
            "tax_lots": [],
        }],
        "securities": [SEC],
    })
    assert doc["header"]["totals-check"]["passed"]


def test_holding_referencing_an_undeclared_security_is_refused(ready):
    record = record_for("d-hold0000000006", "plaid-holdings", "vanguard")
    stage(ready, record, {
        "holdings": [{
            "account_id": VANGUARD_ACCOUNT, "security_id": "sec-ghost", "quantity": 1,
            "institution_price": 1.0, "institution_value": 1.0,
            "institution_price_as_of": "2024-03-29", "tax_lots": [],
        }],
        "securities": [SEC],
    })
    with pytest.raises(TotalsFailure, match="security-references"):
        ex.extract_document(ready, record, extractors(ready))


def test_as_of_falls_back_to_the_record_and_says_so(ready):
    record = record_for("d-hold0000000007", "plaid-holdings", "vanguard")
    doc = run(ready, record, {
        "holdings": [{
            "account_id": VANGUARD_ACCOUNT, "security_id": "sec-vti", "quantity": 1,
            "institution_price": 1.0, "institution_value": 1.0,
            "institution_price_as_of": None, "tax_lots": [],
        }],
        "securities": [SEC],
    })
    holding = next(r for r in doc["records"] if r["type"] == "holding")
    assert holding["as-of"] == "2024-03-31"
    assert any("as-of date taken from the registry" in w for w in doc["header"]["warnings"])


# --- investment transactions ------------------------------------------------------


def itx(txid="it-1", tx_type="buy", subtype="buy", **extra):
    base = {
        "investment_transaction_id": txid,
        "account_id": VANGUARD_ACCOUNT,
        "security_id": "sec-vti",
        "date": "2024-03-10",
        "name": "BUY VTI",
        "quantity": 10,
        "price": 250.0,
        "amount": 2500.0,
        "fees": 0.0,
        "type": tx_type,
        "subtype": subtype,
        "cancel_transaction_id": None,
        "transaction_datetime": None,
        "iso_currency_code": "USD",
        "unofficial_currency_code": None,
    }
    base.update(extra)
    return base


def payload_with(*txs, **overrides):
    base = {
        "accounts": [{"account_id": VANGUARD_ACCOUNT}],
        "investment_transactions": list(txs),
        "securities": [SEC],
    }
    base.update(overrides)
    return base


def test_buy_is_classified_as_purchase(ready):
    record = record_for("d-inv0000000001", "plaid-investments", "vanguard")
    doc = run(ready, record, payload_with(itx()))
    trade = next(r for r in doc["records"] if r["type"] == "trade")
    assert trade["kind"] == "purchase"
    assert trade["source-type"] == "buy/buy"
    # Plaid: "Positive values when cash is debited, e.g. purchases of stock."
    # A purchase takes cash out of the account, so the accounting sign is negative.
    assert trade["amount"] == "2500.00"
    assert trade["amount-accounting"] == "-2500.00"


def test_dividend_under_fee_type_is_still_income(ready):
    """Plaid files some dividends as `fee`/`dividend`. The word in the type is
    not the meaning of the transaction."""
    record = record_for("d-inv0000000002", "plaid-investments", "fidelity")
    (ready.config / "plaid.yaml").read_text()
    doc = run(ready, record, {
        "accounts": [{"account_id": FIDELITY_ACCOUNT}],
        "investment_transactions": [itx(
            "it-div", "fee", "dividend", account_id=FIDELITY_ACCOUNT,
            security_id="sec-vti", amount=12.34, quantity=0,
        )],
        "securities": [SEC],
    })
    trade = next(r for r in doc["records"] if r["type"] == "trade")
    assert trade["kind"] == "income-dividend"


def test_vanguard_sweep_is_not_booked_as_interest_income(ready):
    """The expensive one. Vanguard reports a money-market sweep as
    `fee`/`interest`; booking it as interest income would invent taxable income
    that does not exist. The quirk map turns it into an internal sweep."""
    record = record_for("d-inv0000000003", "plaid-investments", "vanguard")
    doc = run(ready, record, payload_with(
        itx("it-sweep", "fee", "interest", name="Interest", amount=4.12, quantity=0),
    ))
    trade = next(r for r in doc["records"] if r["type"] == "trade")
    assert trade["kind"] == "sweep-out"
    assert trade["kind-source"] == "quirk:vanguard"


def test_vanguard_sweep_via_transfer_pair(ready):
    """The same economic event arrives under a third type/subtype pair in later
    eras, distinguished only by the name."""
    record = record_for("d-inv0000000004", "plaid-investments", "vanguard")
    doc = run(ready, record, payload_with(
        itx("it-sw2", "transfer", "transfer", name="Sweep in", amount=5.00, quantity=0),
    ))
    assert next(r for r in doc["records"] if r["type"] == "trade")["kind"] == "sweep-in"


def test_non_vanguard_transfer_stays_ambiguous(ready):
    """The quirk must not leak across institutions: the same pair at another
    custodian really is an external transfer."""
    record = record_for("d-inv0000000005", "plaid-investments", "fidelity")
    doc = run(ready, record, {
        "accounts": [{"account_id": FIDELITY_ACCOUNT}],
        "investment_transactions": [itx(
            "it-t", "transfer", "transfer", account_id=FIDELITY_ACCOUNT,
            name="Transfer to bank", amount=-100.0, quantity=0,
        )],
        "securities": [SEC],
    })
    trade = next(r for r in doc["records"] if r["type"] == "trade")
    assert trade["kind"] == "ambiguous"
    assert trade["kind-source"] == "map"


def test_generic_trade_is_flagged_for_review_not_guessed(ready):
    record = record_for("d-inv0000000006", "plaid-investments", "fidelity")
    doc = run(ready, record, {
        "accounts": [{"account_id": FIDELITY_ACCOUNT}],
        "investment_transactions": [itx(
            "it-x", "transfer", "trade", account_id=FIDELITY_ACCOUNT, amount=-50.0,
        )],
        "securities": [SEC],
    })
    trade = next(r for r in doc["records"] if r["type"] == "trade")
    assert trade["needs-review"] is True
    assert any("needs a config override" in w for w in doc["header"]["warnings"])


def test_unknown_pair_refuses_the_whole_document(ready):
    """`unmapped_policy: fail`. A defaulted kind for an unknown transaction is a
    wrong number nobody will think to check, so the document stops here."""
    from personal_finance.plaid_kinds import UnknownTransaction

    record = record_for("d-inv0000000007", "plaid-investments", "fidelity")
    stage(ready, record, {
        "accounts": [{"account_id": FIDELITY_ACCOUNT}],
        "investment_transactions": [itx(
            "it-z", "brand-new-type", "brand-new-subtype", account_id=FIDELITY_ACCOUNT,
        )],
        "securities": [SEC],
    })
    with pytest.raises(UnknownTransaction, match="unmapped Plaid investment"):
        ex.extract_document(ready, record, extractors(ready))


def test_cash_transaction_without_a_security_is_allowed(ready):
    """A contribution has no security attached. Requiring one would reject real
    payloads; storing null keeps the absence honest."""
    record = record_for("d-inv0000000008", "plaid-investments", "vanguard")
    doc = run(ready, record, payload_with(
        itx("it-c", "cash", "contribution", security_id=None, amount=-500.0, quantity=None),
    ))
    trade = next(r for r in doc["records"] if r["type"] == "trade")
    assert trade["kind"] == "contribution"
    assert trade["security-id"] is None
    assert "quantity" not in trade


def test_duplicate_investment_ids_are_refused(ready):
    record = record_for("d-inv0000000009", "plaid-investments", "vanguard")
    stage(ready, record, payload_with(itx("dup"), itx("dup")))
    with pytest.raises(TotalsFailure, match="unique-transaction-ids"):
        ex.extract_document(ready, record, extractors(ready))


# --- output contract --------------------------------------------------------------


@pytest.mark.parametrize(
    "doc_type,institution,payload_factory",
    [
        ("plaid-holdings", "vanguard", lambda: {
            "holdings": [{
                "account_id": VANGUARD_ACCOUNT, "security_id": "sec-vti", "quantity": 1,
                "institution_price": 10.0, "institution_value": 10.0,
                "institution_price_as_of": "2024-03-29",
                "tax_lots": [{"id": "l1", "quantity": 1, "cost_basis": 8.0,
                              "price": 8.0, "purchase_date": "2020-01-01",
                              "trader_id": None}],
            }],
            "securities": [SEC],
        }),
        ("plaid-investments", "vanguard", lambda: payload_with(
            itx("a"), itx("b", "cash", "dividend", amount=5.0, quantity=None),
        )),
    ],
)
def test_output_validates_against_the_schema(ready, doc_type, institution, payload_factory):
    from personal_finance.validate import validate_instance

    record = record_for("d-" + "0" * 12 + "abcd", doc_type, institution)
    doc = run(ready, record, payload_factory())
    errors = validate_instance(ready, "extraction", doc, f"{doc_type}.json")
    assert not errors, "\n".join(e.render() for e in errors)


def test_investment_extraction_is_byte_identical_on_rerun(ready):
    record = record_for("d-inv0000000010", "plaid-investments", "vanguard")
    stage(ready, record, payload_with(itx("stable")))
    registry = extractors(ready)
    path = ex.extract_document(ready, record, registry)
    before = path.read_bytes()
    assert ex.extract_document(ready, record, registry) == path
    assert before == path.read_bytes()


def test_unmapped_account_still_raises(ready):
    record = record_for("d-inv0000000011", "plaid-investments", "vanguard")
    stage(ready, record, payload_with(itx("u", account_id="ghost-account")))
    with pytest.raises(ExtractionError, match="not mapped in"):
        ex.extract_document(ready, record, extractors(ready))
