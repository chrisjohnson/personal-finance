"""Tests for ledger generation (§9).

The important test in this file is the one that runs Beancount's own checker over
the generated output. Everything else here checks that the generator said what it
meant; that one checks that what it meant is a valid ledger. A generator can
produce text that reads correctly and does not parse, and the failure mode is a
ledger nobody can open.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal

import pytest

from personal_finance import extraction as ex
from personal_finance import generate as gen
from personal_finance.bootstrap import run as bootstrap_run
from personal_finance.config import load as load_config
from personal_finance.extraction import ExtractorRegistry
from personal_finance.ledger import bean_check, write_ledger
from personal_finance.plaid import AccountResolver
from personal_finance.plaid_extractors import build_extractors
from personal_finance.registry import save_record
from personal_finance.rules import RuleError, load as load_rules

ACCOUNTS = """\
version: 1
accounts:
  - slug: example-checking
    institution: example-fcu
    type: bank
    opened: "2020-01-01"
    owner: self
    tax-treatment: taxable
    balance-assertions: asserted
  - slug: example-visa
    institution: example-fcu
    type: credit
    opened: "2020-01-01"
    owner: self
    tax-treatment: taxable
    balance-assertions: waived
    waiver-reason: aggregator-fed, no printed period-end total
  - slug: example-brokerage
    institution: example-custodian
    type: brokerage
    opened: "2020-01-01"
    owner: self
    tax-treatment: taxable
    booking-method: FIFO
    balance-assertions: asserted
    commodities:
      - ticker: TMIX
        name: Total Market Index Fund
"""

RULES = """\
version: 1
rules:
  - id: groceries
    match:
      account: example-checking
      description-contains: CORNER GROCERY
    into: "Expenses:Food:Groceries"
  - id: payroll
    match:
      account: example-checking
      direction: inflow
    into: "Income:Salary:Example"
  - id: utility
    match:
      account: example-visa
      merchant-contains: Electric
    into: "Expenses:Utilities:Electric"
transfers:
  - id: to-savings
    match:
      account: example-checking
      description-contains: TRANSFER TO SAVINGS
    transfer: example-savings
"""

OVERRIDES = """\
version: 1
overrides:
  - import-id: "example-checking:txn-odd"
    into: "Expenses:Gifts:Charitable"
    reason: one-off donation the merchant name does not reveal
"""


@pytest.fixture
def world(roots):
    """A bootstrapped sandbox with config, rules, and no extractions yet."""
    bootstrap_run(roots)
    (roots.config / "accounts.yaml").write_text(ACCOUNTS, encoding="utf-8")
    (roots.config / "employers.yaml").write_text("version: 1\nemployers: []\n", encoding="utf-8")
    (roots.config / "household.yaml").write_text(
        "version: 1\nhousehold:\n  tax-jurisdictions:\n    state: IL\n", encoding="utf-8")
    (roots.config / "plaid.yaml").write_text("""\
version: 1
items:
  - slug: example-fcu-item
    institution: example-fcu
    accounts:
      - plaid-account-id: ex-acct-checking
        account-slug: example-checking
      - plaid-account-id: ex-acct-visa
        account-slug: example-visa
  - slug: example-custodian-item
    institution: example-custodian
    accounts:
      - plaid-account-id: ex-acct-brokerage
        account-slug: example-brokerage
""", encoding="utf-8")
    (roots.config / "rules").mkdir(parents=True, exist_ok=True)
    (roots.config / "rules" / "rules.yaml").write_text(RULES, encoding="utf-8")
    (roots.config / "overrides").mkdir(parents=True, exist_ok=True)
    (roots.config / "overrides" / "overrides.yaml").write_text(OVERRIDES, encoding="utf-8")
    write_ledger(roots, load_config(roots).accounts)
    gen.clear_caches()
    return roots


def add_document(roots, doc_id, doc_type, payload, *, institution="example-fcu",
                 period_end="2024-03-31", accounts=None):
    record = {
        "doc-id": doc_id, "sha256": doc_id[-16:].replace("d-", "") * 4, "size": 10,
        "path": f"_inbox/{doc_id}.json", "original-filename": f"{doc_id}.json",
        "doc-type": doc_type, "institution": institution,
        "accounts": accounts or [], "owner": "self",
        "period-end": period_end, "retrieved": "2024-04-01",
        "registered": "2024-04-01T00:00:00+00:00",
        "retrieval": "plaid api", "description": "test document",
        "status": "active", "history": [],
    }
    path = roots.raw / record["path"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    save_record(roots, record)
    extractors = ExtractorRegistry(build_extractors(AccountResolver(roots)))
    ex.extract_document(roots, record, extractors)
    gen.clear_caches()
    return record


def tx(txid, account="ex-acct-checking", amount="10.00", date="2024-03-05", **extra):
    base = {"transaction_id": txid, "account_id": account, "date": date,
            "name": "Charge", "amount": amount, "pending": False,
            "iso_currency_code": "USD"}
    base.update(extra)
    return base


def generated(roots, name):
    path = roots.ledger / "generated" / name
    return path.read_text(encoding="utf-8") if path.exists() else None


# --- transactions ----------------------------------------------------------------


def test_rule_matched_transaction_becomes_a_balanced_entry(world):
    add_document(world, "d-" + "1" * 16, "plaid-transactions", {"transactions": [
        tx("txn-grocery", amount="84.15", name="Corner Grocery",
           original_description="SQ 4471 CORNER GROCERY #12"),
    ]})
    files, report = gen.generate(world)
    gen.write_generated(world, files)
    text = generated(world, "transactions/example-checking-2024.beancount")
    assert text is not None
    assert '2024-03-05 * "Corner Grocery"' in text
    assert "Expenses:Food:Groceries" in text
    assert 'import-id: "example-checking:txn-grocery"' in text
    assert 'source-doc: "d-' in text
    assert 'fidelity: "itemized"' in text
    assert report.transactions == 1


def test_every_generated_entry_carries_provenance(world):
    """Rule 3: a number without provenance is a defect. Asserted structurally
    over the whole file rather than spot-checked in one example."""
    add_document(world, "d-" + "2" * 16, "plaid-transactions", {"transactions": [
        tx("a", amount="5.00"), tx("b", amount="-20.00"), tx("c", amount="7.25"),
    ]})
    files, _ = gen.generate(world)
    gen.write_generated(world, files)
    text = generated(world, "transactions/example-checking-2024.beancount")
    entries = re.split(r"\n(?=\d{4}-)", text)
    for entry in entries:
        if not entry.startswith("2024"):
            continue
        assert "import-id:" in entry, f"entry without provenance:\n{entry}"
        assert "source-doc:" in entry, f"entry without a document:\n{entry}"


def test_pending_transactions_never_reach_the_ledger(world):
    """§9.4. The row is in T1 and absent here, and the skip is reported rather
    than invisible."""
    add_document(world, "d-" + "3" * 16, "plaid-transactions", {"transactions": [
        tx("pending-one", pending=True),
    ]})
    files, report = gen.generate(world)
    gen.write_generated(world, files)
    assert report.transactions == 0
    assert any("pending" in reason for reason in report.skipped.values())


def test_unmatched_transaction_goes_to_uncategorized_and_says_so(world):
    """§9.12. Refusing to generate would mean no ledger until every merchant in
    existence had a rule; guessing would mean a plausible wrong category."""
    add_document(world, "d-" + "4" * 16, "plaid-transactions", {"transactions": [
        tx("mystery", amount="33.00", name="UNKNOWN MERCHANT"),
    ]})
    files, report = gen.generate(world)
    gen.write_generated(world, files)
    text = generated(world, "transactions/example-checking-2024.beancount")
    assert "Expenses:Uncategorized" in text
    assert report.uncategorized == ["example-checking:mystery"]


def test_override_beats_the_rule(world):
    """Rule 2: a correction must survive regeneration, which means it has to be
    data, not an edit to the generated file."""
    add_document(world, "d-" + "5" * 16, "plaid-transactions", {"transactions": [
        tx("txn-odd", amount="84.15", original_description="SQ 4471 CORNER GROCERY #12"),
    ]})
    files, _ = gen.generate(world)
    gen.write_generated(world, files)
    text = generated(world, "transactions/example-checking-2024.beancount")
    assert "Expenses:Gifts:Charitable" in text
    assert "Expenses:Food:Groceries" not in text
    assert 'classified-by: "override"' in text


def test_inflow_and_outflow_sign_the_postings_correctly(world):
    """Plaid's positive means money leaving; the ledger's positive means the
    asset grew. Getting this backwards produces a balanced, plausible ledger
    with every sign inverted."""
    add_document(world, "d-" + "6" * 16, "plaid-transactions", {"transactions": [
        tx("spend", amount="40.00", name="Corner Grocery Store"),
        tx("earn", amount="-100.00", name="Payroll"),
    ]})
    files, _ = gen.generate(world)
    gen.write_generated(world, files)
    text = generated(world, "transactions/example-checking-2024.beancount")
    assert "Assets:Bank:ExampleFcu:ExampleChecking  -40.00 USD" in text
    assert "Assets:Bank:ExampleFcu:ExampleChecking  100.00 USD" in text


def test_transfer_rule_posts_against_clearing(world):
    """§9.6: each side of a household transfer is imported independently against
    a clearing account, so the residual is the visible signal of a missing side."""
    add_document(world, "d-" + "7" * 16, "plaid-transactions", {"transactions": [
        tx("move", amount="500.00", name="Transfer to Savings",
           original_description="ONLINE TRANSFER TO SAVINGS"),
    ]})
    files, _ = gen.generate(world)
    gen.write_generated(world, files)
    text = generated(world, "transactions/example-checking-2024.beancount")
    assert "Assets:Clearing:Transfers" in text


# --- balance assertions (§9.7) -------------------------------------------------------


def test_statement_balance_asserts_on_the_next_day(world):
    """Beancount checks an assertion at the start of the day, so a balance as of
    D must be asserted D+1 or it fights that day's postings."""
    doc_id = "d-" + "8" * 16
    record = {
        "doc-id": doc_id, "sha256": doc_id[-16:].replace("d-", "") * 4, "size": 10,
        "path": f"_inbox/{doc_id}.json", "original-filename": "statement.json",
        "doc-type": "statement", "institution": "example-fcu",
        "accounts": ["example-checking"], "owner": "self",
        "period-end": "2024-03-31", "retrieved": "2024-04-01",
        "registered": "2024-04-01T00:00:00+00:00", "retrieval": "portal",
        "description": "March statement", "status": "active", "history": [],
    }
    save_record(world, record)
    document = {
        "header": {"doc-id": doc_id, "sha256": record["sha256"],
                   "extractor": {"name": "test", "version": "1"},
                   "extracted-at": "2024-04-01T00:00:00+00:00",
                   "doc-type": "statement", "source-format": "test/summary",
                   "accounts": ["example-checking"]},
        "records": [{"record-id": f"{doc_id}:summary", "type": "statement-summary",
                     "source-doc": doc_id, "account-slug": "example-checking",
                     "as-of": "2024-03-31", "closing-balance": "3710.00"}],
    }
    path = ex.extraction_path(world, record)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2), encoding="utf-8")
    gen.clear_caches()

    files, report = gen.generate(world)
    gen.write_generated(world, files)
    text = generated(world, "balances/2024.beancount")
    assert text, report
    assert "2024-04-01 balance Assets:Bank:ExampleFcu:ExampleChecking  3710.00 USD" in text
    assert report.assertions == 1


def test_waived_account_produces_no_assertion(world):
    """§9.7: the waiver is per account and deliberate, so honoring it must not
    look like an accident of provenance."""
    doc_id = "d-" + "9" * 16
    record = {
        "doc-id": doc_id, "sha256": doc_id[-16:].replace("d-", "") * 4, "size": 10,
        "path": f"_inbox/{doc_id}.json", "original-filename": "visa-statement.json",
        "doc-type": "statement", "institution": "example-fcu",
        "accounts": ["example-visa"], "owner": "self",
        "period-end": "2024-03-31", "retrieved": "2024-04-01",
        "registered": "2024-04-01T00:00:00+00:00", "retrieval": "portal",
        "description": "Card statement", "status": "active", "history": [],
    }
    save_record(world, record)
    document = {
        "header": {"doc-id": doc_id, "sha256": record["sha256"],
                   "extractor": {"name": "test", "version": "1"},
                   "extracted-at": "2024-04-01T00:00:00+00:00",
                   "doc-type": "statement", "source-format": "test/summary",
                   "accounts": ["example-visa"]},
        "records": [{"record-id": f"{doc_id}:summary", "type": "statement-summary",
                     "source-doc": doc_id, "account-slug": "example-visa",
                     "as-of": "2024-03-31", "closing-balance": "1200.00"}],
    }
    path = ex.extraction_path(world, record)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2), encoding="utf-8")
    gen.clear_caches()

    files, report = gen.generate(world)
    gen.write_generated(world, files)
    assert report.assertions == 0
    assert "example-visa" in report.skipped


# --- document references (§9.5) --------------------------------------------------------


def test_document_reference_is_a_custom_directive_not_a_path(world):
    """§9.1: the ledger must validate with no raw files present, so references
    carry a document identifier and never a path."""
    add_document(world, "d-" + "a" * 16, "plaid-transactions", {"transactions": [tx("z")]})
    files, _ = gen.generate(world)
    gen.write_generated(world, files)
    text = generated(world, "documents/example-checking.beancount")
    assert text
    assert 'custom "plaid-transactions"' in text
    assert "d-" in text
    assert "/home/" not in text and "raw/" not in text


# --- trades ---------------------------------------------------------------------------

SEC = {"security_id": "sec-tmix", "name": "Total Market Index Fund",
       "ticker_symbol": "TMIX", "type": "etf", "is_cash_equivalent": False}


def test_purchase_books_a_lot_with_cost(world):
    add_document(world, "d-" + "b" * 16, "plaid-investments", {
        "investment_transactions": [{
            "investment_transaction_id": "inv-1", "account_id": "ex-acct-brokerage",
            "security_id": "sec-tmix", "date": "2024-03-10", "name": "BUY TMIX",
            "quantity": 10, "amount": 2500.0, "price": 250.0, "fees": 0.0,
            "type": "buy", "subtype": "buy"}],
        "securities": [SEC]}, institution="example-custodian")
    files, _ = gen.generate(world)
    gen.write_generated(world, files)
    text = generated(world, "transactions/example-brokerage-2024.beancount")
    assert text
    assert "10 TMIX {250.00 USD}" in text
    assert "-2500.00 USD" in text


def test_ambiguous_trade_is_skipped_not_guessed(world):
    """A mis-directed trade corrupts cash and position totals at once and stays
    invisible until a balance assertion fails, so it waits for a decision."""
    add_document(world, "d-" + "c" * 16, "plaid-investments", {
        "investment_transactions": [{
            "investment_transaction_id": "inv-2", "account_id": "ex-acct-brokerage",
            "security_id": "sec-tmix", "date": "2024-03-12", "name": "TRANSFER",
            "quantity": 5, "amount": -100.0, "price": 20.0,
            "type": "transfer", "subtype": "trade"}],
        "securities": [SEC]}, institution="example-custodian")
    files, report = gen.generate(world)
    gen.write_generated(world, files)
    assert report.transactions == 0
    assert any("cannot be booked" in reason for reason in report.skipped.values())


# --- integrity --------------------------------------------------------------------------


def test_generation_is_byte_deterministic(world):
    """§13: regenerating from unchanged inputs produces no diff. This is what
    makes the ledger reviewable in git, and a timestamp would defeat it."""
    add_document(world, "d-" + "d" * 16, "plaid-transactions", {"transactions": [
        tx("one"), tx("two", amount="-5.00")]})
    first, _ = gen.generate(world)
    second, _ = gen.generate(world)
    assert first == second


def test_stale_generated_file_is_removed(world):
    """A leftover generated file keeps posting after the record that justified it
    is gone, and the ledger is then wrong in a way that looks like history."""
    add_document(world, "d-" + "e" * 16, "plaid-transactions", {"transactions": [tx("keep")]})
    files, _ = gen.generate(world)
    gen.write_generated(world, files)
    assert generated(world, "transactions/example-checking-2024.beancount")
    stale = world.ledger / "generated" / "transactions" / "gone-2024.beancount"
    stale.write_text("2024-01-01 * \"orphan\"\n  Assets:Bank:ExampleFcu:ExampleChecking  1.00 USD\n")
    files, _ = gen.generate(world)
    gen.write_generated(world, files)
    assert not stale.exists()


def test_unknown_account_slug_is_a_hard_error(world):
    """An entry posted to an account nobody named is a silent orphan."""
    doc_id = "d-" + "f" * 16
    record = {
        "doc-id": doc_id, "sha256": doc_id[-16:].replace("d-", "") * 4, "size": 10,
        "path": f"_inbox/{doc_id}.json", "original-filename": "ghost.json",
        "doc-type": "statement", "institution": "example-fcu", "accounts": ["ghost-account"],
        "owner": "self", "period-end": "2024-03-31", "retrieved": "2024-04-01",
        "registered": "2024-04-01T00:00:00+00:00", "retrieval": "portal",
        "description": "ghost", "status": "active", "history": [],
    }
    save_record(world, record)
    path = ex.extraction_path(world, record)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "header": {"doc-id": doc_id, "sha256": record["sha256"],
                   "extractor": {"name": "t", "version": "1"},
                   "extracted-at": "2024-04-01T00:00:00+00:00",
                   "doc-type": "statement", "source-format": "t/x",
                   "accounts": ["ghost-account"]},
        "records": [{"record-id": "ghost-account:t1", "type": "transaction-row",
                     "source-doc": doc_id, "account-slug": "ghost-account",
                     "date": "2024-03-05", "amount": "5.00",
                     "amount-accounting": "-5.00", "raw-description": "Mystery"}]},
        indent=2), encoding="utf-8")
    gen.clear_caches()
    with pytest.raises(gen.GenerationError, match="not in config/accounts.yaml"):
        files, _ = gen.generate(world)
        gen.write_generated(world, files)


def test_malformed_rule_is_a_hard_error(world):
    """A silently ignored match condition makes a rule catch more than intended,
    so an unknown field stops generation."""
    (world.config / "rules" / "rules.yaml").write_text(
        'version: 1\nrules:\n  - id: typo\n    match:\n      description-contains: X\n'
        '      ammount-under: 10\n    into: "Expenses:Typo"\n', encoding="utf-8")
    with pytest.raises(RuleError, match="unknown match field"):
        load_rules(world)


def test_rule_without_an_id_is_rejected(world):
    (world.config / "rules" / "rules.yaml").write_text(
        'version: 1\nrules:\n  - match:\n      account: example-checking\n'
        '    into: "Expenses:Nameless"\n', encoding="utf-8")
    with pytest.raises(RuleError, match="needs an id"):
        load_rules(world)


# --- the real verification -----------------------------------------------------------------


def test_generated_ledger_passes_bean_check(world):
    """The test that matters. Everything else checks the generator said what it
    meant; this checks what it meant is a valid ledger."""
    add_document(world, "d-" + "1" * 16, "plaid-transactions", {"transactions": [
        tx("g1", amount="84.15", name="Corner Grocery",
           original_description="SQ 4471 CORNER GROCERY #12"),
        tx("g2", amount="-3200.00", name="Payroll"),
        tx("g3", amount="112.03", name="Electric Utility", merchant_name="Electric Utility Co",
           account="ex-acct-visa"),
    ]})
    add_document(world, "d-" + "b" * 16, "plaid-investments", {
        "investment_transactions": [{
            "investment_transaction_id": "inv-1", "account_id": "ex-acct-brokerage",
            "security_id": "sec-tmix", "date": "2024-03-10", "name": "BUY TMIX",
            "quantity": 10, "amount": 2500.0, "price": 250.0, "fees": 0.0,
            "type": "buy", "subtype": "buy"}],
        "securities": [SEC]}, institution="example-custodian")

    files, report = gen.generate(world)
    gen.write_generated(world, files)
    passed, output = bean_check(world)
    assert passed, f"bean-check failed:\n{output}\n\nreport:\n{report.render()}"


def test_bean_check_is_not_vacuous(world):
    """Negative control.

    A test that asserts a checker passes is worthless if the checker can silently
    no-op. This writes the same valid ledger, confirms it passes, then adds one
    posting to an undeclared account and confirms the checker notices. If this
    test ever fails, every `bean_check` assertion in this file stops meaning
    anything and needs re-examining."""
    add_document(world, "d-" + "1" * 16, "plaid-transactions", {"transactions": [
        tx("ok", amount="12.00", name="Corner Grocery Store"),
    ]})
    files, _ = gen.generate(world)
    gen.write_generated(world, files)
    passed, output = bean_check(world)
    assert passed, f"the valid ledger did not validate: {output}"

    broken = world.ledger / "generated" / "transactions" / "broken-2024.beancount"
    broken.write_text(
        '2024-03-20 * "phantom"\n'
        '  Assets:Nowhere:Nothing  1.00 USD\n'
        '  Expenses:Food:Groceries\n',
        encoding="utf-8",
    )
    passed, output = bean_check(world)
    assert not passed, "bean-check accepted an undeclared account; it is not running"
    assert "unknown account" in output.lower()
    broken.unlink()


def test_an_override_resolves_a_trade_the_map_left_ambiguous(world):
    """§9.12 makes overrides the place a human resolves what the format could
    not. If generation bailed on ambiguity before consulting them, the only way
    forward would be editing generated output — which Rule 2 forbids and the
    next regeneration would erase."""
    (world.config / "overrides").mkdir(parents=True, exist_ok=True)
    (world.config / "overrides" / "overrides.yaml").write_text(
        'version: 1\noverrides:\n'
        '  - import-id: "example-brokerage:inv-2"\n'
        '    into: "Assets:Clearing:Transfers"\n'
        '    reason: confirmed internal sweep against the custodian statement\n',
        encoding="utf-8")
    add_document(world, "d-" + "c" * 16, "plaid-investments", {
        "investment_transactions": [{
            "investment_transaction_id": "inv-2", "account_id": "ex-acct-brokerage",
            "security_id": "sec-tmix", "date": "2024-03-12", "name": "TRANSFER",
            "quantity": 5, "amount": 100.0, "price": 20.0,
            "type": "transfer", "subtype": "trade"}],
        "securities": [SEC]}, institution="example-custodian")
    files, report = gen.generate(world)
    gen.write_generated(world, files)
    text = generated(world, "transactions/example-brokerage-2024.beancount")
    assert text and "inv-2" in text
    assert "Assets:Clearing:Transfers" in text
    assert 'classified-by: "override"' in text
    assert report.transactions == 1


def test_an_ignore_override_suppresses_a_trade_entirely(world):
    """Suppression, not deletion: the raw document still says what it says, and
    the override records that it has no ledger consequence."""
    (world.config / "overrides").mkdir(parents=True, exist_ok=True)
    (world.config / "overrides" / "overrides.yaml").write_text(
        'version: 1\noverrides:\n'
        '  - import-id: "example-brokerage:inv-3"\n    ignore: true\n'
        '    reason: institution-side rounding artifact, no cash movement\n',
        encoding="utf-8")
    add_document(world, "d-" + "c" * 16, "plaid-investments", {
        "investment_transactions": [{
            "investment_transaction_id": "inv-3", "account_id": "ex-acct-brokerage",
            "security_id": "sec-tmix", "date": "2024-03-13", "name": "ADJUSTMENT",
            "quantity": 0.000001, "amount": 0.0, "price": 20.0,
            "type": "cash", "subtype": "adjustment"}],
        "securities": [SEC]}, institution="example-custodian")
    files, report = gen.generate(world)
    gen.write_generated(world, files)
    assert report.transactions == 0
    assert any("ignored by override" in reason for reason in report.skipped.values())


# --- statement PDFs -> balance assertions -----------------------------------------


def _statement_record(world, doc_hex: str, filename: str, slug: str):
    from personal_finance import registry
    from tests.test_pdfstat import overview_page

    record = {
        "doc-id": f"d-{doc_hex * 16}",
        "sha256": doc_hex * 64,
        "size": 1000,
        "path": f"2024/statements/d-{doc_hex * 16}.pdf",
        "original-filename": filename,
        "doc-type": "statement",
        "institution": "example-custodian",
        "accounts": [slug],
        "owner": "self",
        "period-start": "2024-01-01",
        "period-end": "2024-03-31",
        "retrieved": "2024-04-03",
        "registered": "2024-04-03T00:00:00+00:00",
        "retrieval": "portal",
        "description": "Example plan statement",
        "status": "active",
        "history": [],
    }
    (world.raw / "2024/statements").mkdir(parents=True, exist_ok=True)
    (world.raw / record["path"]).write_bytes(overview_page())
    registry.save_record(world, record)
    gen.clear_caches()
    return record


def test_a_statement_pdf_becomes_a_balance_assertion(world):
    """The full loop on a document shaped like a real statement: register the
    PDF, extract its printed total, generate, and the ledger carries an
    assertion. This is what §9.7 was waiting for."""
    record = _statement_record(world, "a", "2024-03-31_statement.pdf", "example-checking")
    out = ex.extract_document(world, record, ExtractorRegistry([]))
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["records"][0]["type"] == "statement-summary"
    assert doc["records"][0]["balance-kind"] == "period-end"

    files, report = gen.generate(world)
    gen.write_generated(world, files)
    assert report.assertions >= 1
    body = (world.ledger / "generated/balances/2024.beancount").read_text(encoding="utf-8")
    # Asserted the day AFTER the statement date: Beancount checks at day start.
    assert "2024-04-01 balance Assets:ExampleCustodian:Checking" in body or \
           "2024-04-01 balance" in body, body
    assert "12345.67" in body
    assert record["doc-id"] in body


def test_a_waived_account_ignores_its_statement(world):
    """The waiver must stay meaningful once real balances are extractable, or it
    silently becomes a way to switch verification off."""
    record = _statement_record(world, "b", "2024-03-31_visa.pdf", "example-visa")
    ex.extract_document(world, record, ExtractorRegistry([]))
    files, report = gen.generate(world)
    assert report.assertions == 0
    assert any("waived" in str(v) for v in report.skipped.values())


def test_generated_assertion_is_valid_beancount(world):
    """The assertion must parse and be understood, not merely look right.

    It is expected to *fail* bean-check here, and that is the point: this fixture
    has a statement but no postings, and an assertion over an account with no
    transactions is a genuine ledger error, not a syntax one. Distinguishing the
    two is what makes this test worth having — a generator emitting malformed
    directives would produce a parse error instead, and ingesting statements
    before their transactions must fail loudly rather than silently pass.
    """
    record = _statement_record(world, "c", "2024-03-31_statement.pdf", "example-checking")
    ex.extract_document(world, record, ExtractorRegistry([]))
    files, _ = gen.generate(world)
    gen.write_generated(world, files)
    write_ledger(world, load_config(world).accounts)
    ok, output = bean_check(world)
    assert not ok
    assert "Balance failed" in output, output
    assert "expected 12345.67 USD != accumulated 0 USD" in output, output


def test_assertion_passes_once_the_postings_exist(world):
    """The complement: with transactions summing to the statement total, the
    same generated assertion must pass. Without this pair, the previous test
    could be read as 'assertions never work'."""
    from personal_finance import registry

    record = _statement_record(world, "c", "2024-03-31_statement.pdf", "example-checking")
    ex.extract_document(world, record, ExtractorRegistry([]))
    files, _ = gen.generate(world)
    gen.write_generated(world, files)
    # A manual entry supplying the balance the statement asserts.
    (world.ledger / "manual").mkdir(parents=True, exist_ok=True)
    (world.ledger / "manual/seed.beancount").write_text(
        '2020-01-01 open Equity:Opening USD\n'
        '2024-03-01 * "Opening funding"\n'
        '  Assets:Bank:ExampleFcu:ExampleChecking  12345.67 USD\n'
        '  Equity:Opening\n\n',
        encoding="utf-8",
    )
    main = world.ledger / "main.beancount"
    text = main.read_text(encoding="utf-8")
    if "manual/seed.beancount" not in text:
        main.write_text(text + '\ninclude "manual/seed.beancount"\n', encoding="utf-8")
    write_ledger(world, load_config(world).accounts)
    ok, output = bean_check(world)
    assert ok, output


# --- consolidated statements resolve their account from config ------------------------


def _consolidated(world, ref: str, closing: str = "1,164.23", hexchar: str = "d"):
    """Register and extract a statement whose summary names the account by the
    institution's reference rather than a household slug."""
    from personal_finance import registry
    from tests.test_pdfstat import fidelity_pdf, fidelity_account_page

    doc_id = f"d-{hexchar * 16}"
    record = {
        "doc-id": doc_id, "sha256": "e" * 64, "size": 10,
        "path": f"2024/statements/{doc_id}.pdf",
        "original-filename": "consolidated.pdf", "doc-type": "statement",
        "institution": "example-custodian", "accounts": [], "owner": "self",
        "period-end": "2024-03-31", "retrieved": "2024-04-03",
        "registered": "2024-04-03T00:00:00+00:00", "retrieval": "portal",
        "description": "Consolidated report", "status": "active", "history": [],
    }
    (world.raw / "2024/statements").mkdir(parents=True, exist_ok=True)
    (world.raw / record["path"]).write_bytes(
        fidelity_pdf([fidelity_account_page(ref=f"Z04-{ref}", end=closing)]))
    import hashlib
    record["sha256"] = hashlib.sha256(
        (world.raw / record["path"]).read_bytes()).hexdigest()
    registry.save_record(world, record)
    gen.clear_caches()
    ex.extract_document(world, record, ExtractorRegistry([]))
    return record


def _set_last4(world, slug: str, last4: str):
    text = (world.config / "accounts.yaml").read_text(encoding="utf-8")
    if "last4:" not in text:
        text = text.replace(f"  - slug: {slug}\n", f"  - slug: {slug}\n    last4: \"{last4}\"\n")
        (world.config / "accounts.yaml").write_text(text, encoding="utf-8")
    gen.clear_caches()


def test_a_consolidated_statement_asserts_once_config_names_the_account(world):
    """The loop for a multi-account document: the statement says 'account 3456',
    configuration says which ledger account that is, and the assertion lands."""
    # example-brokerage, not example-checking: the resolver matches on
    # institution as well as last4, and the statement's institution is
    # example-custodian. Matching on the digits alone would let two institutions
    # that happen to share a last-four collide.
    _set_last4(world, "example-brokerage", "3456")
    _consolidated(world, "113456")
    files, report = gen.generate(world)
    gen.write_generated(world, files)
    assert report.assertions == 1, dict(report.skipped)
    # 2023, not the registry record's 2024: the assertion date comes from the
    # period the document itself prints, which is the correct precedence — a
    # registry field must not override what the institution wrote.
    bal = world.ledger / "generated/balances/2023.beancount"
    assert bal.exists(), f"generate returned {sorted(files)}"
    body = bal.read_text(encoding="utf-8")
    assert "1164.23" in body


def test_an_unmatched_account_reference_is_skipped_with_a_reason(world):
    """Not guessing is the point. An assertion booked against the wrong account
    is a reconciliation mystery; a skipped one is a line in the report naming
    the file and the fix."""
    _set_last4(world, "example-brokerage", "9999")
    _consolidated(world, "113456", hexchar="f")
    files, report = gen.generate(world)
    assert report.assertions == 0
    reasons = " ".join(str(v) for v in report.skipped.values())
    assert "matches no configured account" in reasons


def test_an_ambiguous_reference_is_refused_not_arbitrarily_chosen(world):
    """Two configured accounts sharing a last-four and an institution is a real
    possibility, and picking one would be a coin flip presented as a reading."""
    _set_last4(world, "example-brokerage", "3456")
    text = (world.config / "accounts.yaml").read_text(encoding="utf-8")
    # A second custodian account with the same last four. Appending a whole new
    # entry is clearer than mutating example-visa, whose institution line would
    # otherwise appear twice and be resolved by YAML's last-wins rule.
    text += (
        "  - slug: example-second\n"
        "    institution: example-custodian\n"
        '    last4: "3456"\n'
        "    type: brokerage\n"
        "    owner: self\n"
        "    tax-treatment: taxable\n"
        '    opened: "2020-01-01"\n'
        "    balance-assertions: asserted\n"
    )
    (world.config / "accounts.yaml").write_text(text, encoding="utf-8")
    gen.clear_caches()
    _consolidated(world, "113456", hexchar="a")
    files, report = gen.generate(world)
    assert report.assertions == 0, dict(report.skipped)
    reasons = " ".join(str(v) for v in report.skipped.values())
    assert "matches 2 configured accounts" in reasons, reasons
