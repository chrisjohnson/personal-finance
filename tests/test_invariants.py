"""Tests for the §13 invariant checks.

Each test breaks exactly one thing and asserts that the right invariant notices
and the others stay quiet. A health check that reports a vague "something is
wrong" is not trusted for long, and these invariants are the only thing standing
between a broken dataset and confident answers drawn from it.
"""

from __future__ import annotations

import json
import shutil

import pytest

from personal_finance import extraction as ex
from personal_finance import generate as gen
from personal_finance import invariants
from personal_finance import registry
from personal_finance.bootstrap import run as bootstrap_run
from personal_finance.check import check_invariants
from personal_finance.config import load as load_config
from personal_finance.extraction import ExtractorRegistry
from personal_finance.ledger import write_ledger
from personal_finance.plaid import AccountResolver
from personal_finance.plaid_extractors import build_extractors
from personal_finance.registry import load_registry, save_record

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
"""

PLAID = """\
version: 1
items:
  - slug: example-fcu-item
    institution: example-fcu
    accounts:
      - plaid-account-id: ex-acct-checking
        account-slug: example-checking
"""

RULES = """\
version: 1
rules:
  - id: everything
    match: {account: example-checking}
    into: "Expenses:General"
"""


@pytest.fixture
def world(roots):
    """A sandbox with one registered, extracted, generated document."""
    bootstrap_run(roots)
    (roots.config / "accounts.yaml").write_text(ACCOUNTS, encoding="utf-8")
    (roots.config / "employers.yaml").write_text("version: 1\nemployers: []\n", encoding="utf-8")
    (roots.config / "household.yaml").write_text(
        "version: 1\nhousehold:\n  tax-jurisdictions:\n    state: IL\n", encoding="utf-8")
    (roots.config / "plaid.yaml").write_text(PLAID, encoding="utf-8")
    (roots.config / "rules").mkdir(parents=True, exist_ok=True)
    (roots.config / "rules" / "rules.yaml").write_text(RULES, encoding="utf-8")
    write_ledger(roots, load_config(roots).accounts)
    gen.clear_caches()

    doc_id = "d-" + "1" * 16
    record = {
        "doc-id": doc_id, "sha256": "a" * 64, "size": 10,
        "path": f"_inbox/{doc_id}.json", "original-filename": "feed.json",
        "doc-type": "plaid-transactions", "institution": "example-fcu",
        "accounts": ["example-checking"], "owner": "self",
        "period-end": "2024-03-31", "retrieved": "2024-04-01",
        "registered": "2024-04-01T00:00:00+00:00", "retrieval": "plaid api",
        "description": "March activity", "status": "active", "history": [],
    }
    path = roots.raw / record["path"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"transactions": [
        {"transaction_id": "t1", "account_id": "ex-acct-checking",
         "date": "2024-03-05", "name": "Charge", "amount": "10.00", "pending": False},
    ]}), encoding="utf-8")
    import hashlib
    record["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    save_record(roots, record)
    ex.extract_document(roots, record, ExtractorRegistry(build_extractors(AccountResolver(roots))))
    files, _ = gen.generate(roots)
    gen.write_generated(roots, files)
    gen.clear_caches()
    return roots


def failures(report):
    return [f for f in report.failures]


def violated(report, invariant):
    return [f for f in report.failures if f.invariant == invariant]


# --- baseline ---------------------------------------------------------------------


def test_a_healthy_sandbox_reports_no_violations(world):
    report = invariants.check(world)
    assert not failures(report), "\n".join(f"{f.invariant}: {f.detail}" for f in failures(report))
    assert len(report.checked) == 10


def test_every_invariant_slot_is_accounted_for(world):
    """The checked list is what distinguishes "passed" from "never ran"."""
    report = invariants.check(world)
    assert set(report.checked) == {
        "raw <-> registry", "extractions", "ledger provenance",
        "T1 -> ledger coverage", "regeneration stability",
        "identifiers outside raw", "clearing accounts", "quarantine", "balance chain", "format drift",
    }


# --- raw <-> registry -------------------------------------------------------------


def test_unregistered_file_in_raw_is_a_violation(world):
    stray = world.raw / "example-fcu" / "example-checking" / "2024" / "stray.json"
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_text("{}", encoding="utf-8")
    report = invariants.check(world)
    assert violated(report, "raw <-> registry"), "a raw file with no record must be reported"


def test_missing_raw_file_is_a_violation(world):
    record = next(iter(load_registry(world).values()))
    (world.raw / record["path"]).unlink()
    gen.clear_caches()
    report = invariants.check(world)
    assert violated(report, "raw <-> registry")


# --- extractions ------------------------------------------------------------------


def test_registered_document_without_an_extraction_is_a_violation(world):
    for path in world.extracted.rglob("*.json"):
        path.unlink()
    gen.clear_caches()
    report = invariants.check(world)
    assert violated(report, "extraction completeness")


def test_extraction_hash_disagreeing_with_the_registry_is_a_violation(world):
    path = next(iter(world.extracted.rglob("*.json")))
    document = json.loads(path.read_text(encoding="utf-8"))
    document["header"]["sha256"] = "f" * 64
    path.write_text(json.dumps(document), encoding="utf-8")
    gen.clear_caches()
    report = invariants.check(world)
    assert violated(report, "extraction integrity")


def test_extraction_with_failed_totals_is_a_violation(world):
    path = next(iter(world.extracted.rglob("*.json")))
    document = json.loads(path.read_text(encoding="utf-8"))
    document["header"]["totals-check"]["passed"] = False
    path.write_text(json.dumps(document), encoding="utf-8")
    gen.clear_caches()
    report = invariants.check(world)
    assert violated(report, "extraction totals")


def test_two_extractions_for_one_document_is_a_violation(world):
    original = next(iter(world.extracted.rglob("*.json")))
    shutil.copy(original, original.parent / (original.stem + "-copy.json"))
    gen.clear_caches()
    report = invariants.check(world)
    assert violated(report, "extraction completeness")


# --- ledger provenance --------------------------------------------------------------


def test_unresolvable_source_doc_is_a_violation(world):
    ledger_file = next(p for p in (world.ledger / "generated").rglob("*.beancount")
                       if "source-doc" in p.read_text(encoding="utf-8"))
    text = ledger_file.read_text(encoding="utf-8").replace('source-doc: "d-', 'source-doc: "d9')
    ledger_file.write_text(text + '\n2024-03-06 * "ghost"\n  source-doc: "d-ffffffffffffffff"\n'
                           '  Assets:Bank:ExampleFcu:ExampleChecking  1.00 USD\n'
                           '  Expenses:General\n', encoding="utf-8")
    report = invariants.check(world)
    assert violated(report, "ledger provenance")


def test_duplicate_import_id_is_a_violation(world):
    ledger_file = next(p for p in (world.ledger / "generated").rglob("*.beancount")
                       if "import-id" in p.read_text(encoding="utf-8"))
    text = ledger_file.read_text(encoding="utf-8")
    import_id = next(iter(invariants._IMPORT_ID_RE.findall(text)))
    ledger_file.write_text(text + f'\n2024-03-07 * "dupe"\n  import-id: "{import_id}"\n'
                           '  source-doc: "d-' + "1" * 16 + '"\n'
                           '  Assets:Bank:ExampleFcu:ExampleChecking  1.00 USD\n'
                           '  Expenses:General\n', encoding="utf-8")
    report = invariants.check(world)
    assert violated(report, "ledger provenance")


# --- T1 -> ledger coverage ------------------------------------------------------------


def test_extracted_transaction_missing_from_the_ledger_is_a_violation(world):
    """§13: every T1 transaction is booked once or explicitly ignored. Anything
    else is money that exists in the source and not in the ledger."""
    for path in (world.ledger / "generated").rglob("*.beancount"):
        if path.name == "_placeholder.beancount":
            continue
        path.unlink()
    gen.clear_caches()
    report = invariants.check(world)
    assert violated(report, "T1 -> ledger coverage")


def test_an_ignore_override_satisfies_the_coverage_check(world):
    (world.config / "overrides").mkdir(parents=True, exist_ok=True)
    (world.config / "overrides" / "overrides.yaml").write_text(
        'version: 1\noverrides:\n  - import-id: "example-checking:t1"\n'
        '    ignore: true\n    reason: internal movement already booked elsewhere\n',
        encoding="utf-8")
    for path in (world.ledger / "generated").rglob("*.beancount"):
        if path.name != "_placeholder.beancount":
            path.unlink()
    gen.clear_caches()
    report = invariants.check(world)
    assert not violated(report, "T1 -> ledger coverage")


# --- identifiers ------------------------------------------------------------------------


def test_account_number_shaped_value_in_t1_is_a_violation(world):
    """§5.6: a full account number belongs only in raw/. T1 is private, which is
    not the same as permitted — everything derived inherits it."""
    path = next(iter(world.extracted.rglob("*.json")))
    document = json.loads(path.read_text(encoding="utf-8"))
    document["records"][0]["raw-description"] = "ACCT 1234567890123"
    path.write_text(json.dumps(document), encoding="utf-8")
    gen.clear_caches()
    report = invariants.check(world)
    assert violated(report, "identifiers outside raw")


def test_ssn_shaped_value_in_t1_is_a_violation(world):
    path = next(iter(world.extracted.rglob("*.json")))
    document = json.loads(path.read_text(encoding="utf-8"))
    document["records"][0]["raw-description"] = "SSN 123-45-6789 on file"
    path.write_text(json.dumps(document), encoding="utf-8")
    gen.clear_caches()
    report = invariants.check(world)
    assert violated(report, "identifiers outside raw")


# --- pending, not failing -------------------------------------------------------------------


def test_unmatched_clearing_balance_is_pending_not_a_failure(world):
    """Transfer matching does not exist yet. Reporting it as a failure would make
    `pf check` permanently red and teach everyone to ignore it; reporting it as
    nothing would hide a real gap. Pending is the honest third answer."""
    ledger_file = world.ledger / "generated" / "transactions" / "clearing-2024.beancount"
    ledger_file.parent.mkdir(parents=True, exist_ok=True)
    ledger_file.write_text(
        '2024-03-15 * "transfer"\n'
        '  Assets:Bank:ExampleFcu:ExampleChecking  -500.00 USD\n'
        '  Assets:Clearing:Transfers  500.00 USD\n',
        encoding="utf-8")
    report = invariants.check(world)
    assert report.ok, [f.detail for f in report.failures]
    assert any(f.invariant == "clearing accounts" for f in report.pending)


def test_section_reports_pending_in_its_verdict(world):
    ledger_file = world.ledger / "generated" / "transactions" / "clearing-2024.beancount"
    ledger_file.parent.mkdir(parents=True, exist_ok=True)
    ledger_file.write_text(
        '2024-03-15 * "transfer"\n'
        '  Assets:Bank:ExampleFcu:ExampleChecking  -500.00 USD\n'
        '  Assets:Clearing:Transfers  500.00 USD\n',
        encoding="utf-8")
    section = check_invariants(world)
    assert section.ok
    assert section.status and "pending" in section.status


def test_a_crashing_check_reports_itself_rather_than_disappearing(world, monkeypatch):
    """A check that throws and is swallowed would silently reduce coverage."""
    def explode(roots, records):
        raise RuntimeError("boom")
    monkeypatch.setattr(invariants, "check_extractions", explode)
    report = invariants.check(world)
    assert violated(report, "extractions")
    assert "could not run" in violated(report, "extractions")[0].detail


# --- quarantine (§7.1, Rule 2) ---------------------------------------------------


def _quarantine(roots, reason="audit found the parser read the wrong column"):
    record = next(iter(load_registry(roots).values()))
    registry.set_status(roots, record, "quarantined", reason)
    gen.clear_caches()
    return record


def test_quarantine_requires_a_reason(roots):
    """A status that says "something is wrong" without saying what is
    indistinguishable from an accident."""
    from personal_finance.registry import RegistrationError
    _ = roots  # no fixture setup needed; the guard is argument-level
    with pytest.raises(RegistrationError, match="requires a reason"):
        registry.set_status(roots, {"doc-id": "d-x"}, "quarantined", "   ")


def test_quarantined_document_is_excluded_from_generation(world):
    record = _quarantine(world)
    files, report = gen.generate(world)
    gen.write_generated(world, files)
    assert record["doc-id"] in report.quarantined
    assert report.transactions == 0


def test_quarantine_removes_previously_generated_output(world):
    """Suspect data should leave the ledger, not linger in it from an earlier
    run. This is the property that makes quarantine a real control rather than a
    label."""
    files, _ = gen.generate(world)
    gen.write_generated(world, files)
    assert any("import-id" in p.read_text(encoding="utf-8")
               for p in (world.ledger / "generated").rglob("*.beancount"))
    _quarantine(world)
    files, _ = gen.generate(world)
    gen.write_generated(world, files)
    assert not any("import-id" in p.read_text(encoding="utf-8")
                   for p in (world.ledger / "generated").rglob("*.beancount"))


def test_quarantine_is_pending_not_a_failure(world):
    """§13 allows a violated invariant when the violation is explicitly
    acknowledged, and a quarantine is that acknowledgement. A permanent red
    would train everyone to ignore the check."""
    _quarantine(world)
    report = invariants.check(world)
    assert report.ok, [f.detail for f in report.failures]
    flagged = [f for f in report.pending if f.invariant == "quarantine"]
    assert flagged and "wrong column" in flagged[0].detail


def test_quarantine_does_not_trigger_the_coverage_check(world):
    """The whole point: an intentional exclusion must not also be reported as a
    gap, or the report cries wolf and the real gaps get lost in it."""
    _quarantine(world)
    report = invariants.check(world)
    assert not violated(report, "T1 -> ledger coverage")


def test_quarantine_still_verifies_the_raw_file(world):
    """Quarantine is a statement about the derivation, not the source. The raw
    file stays immutable and its hash must still match — if it does not, that is
    a different and worse problem."""
    record = _quarantine(world)
    (world.raw / record["path"]).write_text("tampered", encoding="utf-8")
    gen.clear_caches()
    report = invariants.check(world)
    assert violated(report, "raw <-> registry"), "tampering with a quarantined raw file must still fail"


def test_status_change_is_logged_in_history(world):
    record = _quarantine(world, reason="duplicate of d-2 after re-download")
    fresh = next(iter(load_registry(world).values()))
    entry = fresh["history"][-1]
    assert "quarantined" in entry["change"]
    assert entry["reason"] == "duplicate of d-2 after re-download"


def test_unquarantine_is_a_status_change_not_a_deletion(world):
    record = _quarantine(world)
    fresh = next(iter(load_registry(world).values()))
    registry.set_status(world, fresh, "active", "parser fixed, re-extracted clean")
    gen.clear_caches()
    _, report = gen.generate(world)
    assert report.quarantined == []
    assert report.transactions > 0


# --- balance chain as an invariant (§7.1 layer 2) --------------------------------


def _statement(world, hexchar: str, period_end: str, closing: str,
               opening: str | None = None, period_start: str | None = None):
    """Register a statement PDF whose printed figures are chosen by the caller.

    The arithmetic gate is satisfied by construction (opening + flows == closing)
    so that a chain failure here can only come from the *sequence*, not from one
    document failing to add up. That separation is the point of the test.
    """
    import hashlib
    from decimal import Decimal

    from personal_finance import registry
    from tests.test_pdfstat import activity_page

    opening_val = Decimal(opening) if opening else Decimal("0.00")
    flows = Decimal(closing) - opening_val
    doc_id = f"d-{hexchar * 16}"
    record = {
        "doc-id": doc_id, "sha256": "", "size": 100,
        "path": f"2024/statements/{doc_id}.pdf",
        "original-filename": f"{period_end}_statement.pdf",
        "doc-type": "statement", "institution": "example-custodian",
        "accounts": ["example-checking"], "owner": "self",
        "period-start": period_start or period_end, "period-end": period_end,
        "retrieved": period_end, "registered": f"{period_end}T00:00:00+00:00",
        "retrieval": "portal", "description": "test statement",
        "status": "active", "history": [],
    }
    (world.raw / "2024/statements").mkdir(parents=True, exist_ok=True)
    from datetime import datetime as _dt
    end_d = _dt.strptime(period_end, "%Y-%m-%d")
    start_d = _dt.strptime(period_start, "%Y-%m-%d") if period_start else end_d
    pdf_bytes = activity_page(
        opening=f"{opening_val:,.2f}", deposits=f"{flows:,.2f}",
        change="0.00", dividends="0.00", closing=f"{Decimal(closing):,.2f}",
        as_of=end_d.strftime("%B %-d, %Y"),
        opening_as_of=start_d.strftime("%B %-d, %Y"),
    )
    (world.raw / record["path"]).write_bytes(pdf_bytes)
    record["sha256"] = hashlib.sha256(pdf_bytes).hexdigest()
    record["size"] = len(pdf_bytes)
    registry.save_record(world, record)
    gen.clear_caches()
    ex.extract_document(world, record, ex.ExtractorRegistry([]))
    return record


def test_a_broken_chain_fails_the_invariant_check(world):
    """The integration proof: a stated opening that contradicts the previous
    closing must make `pf check` fail, not merely note it."""
    _statement(world, "1", "2024-01-31", "100.00")
    _statement(world, "2", "2024-02-29", "150.00", opening="999.00",
               period_start="2024-01-31")
    report = invariants.check(world)
    chain_failures = [f for f in report.failures if f.invariant == "balance chain"]
    assert chain_failures, [f.detail for f in report.findings]
    assert "does not match" in chain_failures[0].detail


def test_a_contiguous_chain_passes(world):
    _statement(world, "1", "2024-01-31", "100.00")
    _statement(world, "2", "2024-02-29", "150.00", opening="100.00",
               period_start="2024-01-31")
    report = invariants.check(world)
    assert not [f for f in report.failures if f.invariant == "balance chain"]


def test_a_restructured_account_is_pending_not_a_failure(world):
    """A zero opening after a non-zero closing is a real event. Making it fail
    would fire on every account opening and drown the signal it shares a name
    with."""
    _statement(world, "1", "2024-01-31", "100.00")
    _statement(world, "2", "2024-02-29", "150.00", opening="0.00",
               period_start="2024-01-31")
    report = invariants.check(world)
    assert not [f for f in report.failures if f.invariant == "balance chain"]
    assert [f for f in report.pending if f.invariant == "balance chain"]
