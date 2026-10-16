"""Tests for the auto-triage stage.

The contract: derive everything that the document and configuration already
answer, and refuse to guess anything they do not. A stage that fills a field from
a plausible guess is worse than one that leaves it marked, because a marked field
stops the pipeline loudly while a guessed one publishes quietly and is wrong.
"""

from __future__ import annotations

import hashlib
from decimal import Decimal

import pytest

from personal_finance import registry, triage
from personal_finance.bootstrap import run as bootstrap_run
from tests.test_pdfstat import activity_page, fidelity_pdf, fidelity_account_page


def _stage(roots, pdf_bytes, filename="statement.pdf", accounts=None):
    """Put a document in raw/_inbox and return its staged record."""
    digest = hashlib.sha256(pdf_bytes).hexdigest()
    doc_id = f"d-{digest[:16]}"
    record = {
        "doc-id": doc_id, "sha256": digest, "size": len(pdf_bytes),
        "path": f"_inbox/{doc_id}.pdf", "original-filename": filename,
        "doc-type": "<UNKNOWN: doc-type>", "institution": "<UNKNOWN: institution>",
        "accounts": accounts if accounts is not None else [], "owner": "<UNKNOWN: owner>",
        "retrieved": "2024-04-03", "registered": "2024-04-03T00:00:00+00:00",
        "retrieval": "<UNKNOWN: retrieval>", "description": "<UNKNOWN: description>",
        "status": "active", "history": [],
    }
    (roots.raw / "_inbox").mkdir(parents=True, exist_ok=True)
    (roots.raw / record["path"]).write_bytes(pdf_bytes)
    registry.save_record(roots, record)
    return record


@pytest.fixture
def staged(roots):
    """A bootstrapped root with one configured account and one staged statement."""
    bootstrap_run(roots)
    (roots.config / "accounts.yaml").write_text(
        "version: 1\naccounts:\n"
        "  - slug: example-checking\n    institution: example-custodian\n"
        "    type: bank\n    owner: self\n    tax-treatment: taxable\n"
        '    opened: "2020-01-01"\n    balance-assertions: asserted\n',
        encoding="utf-8",
    )
    (roots.config / "employers.yaml").write_text("version: 1\nemployers: []\n", encoding="utf-8")
    (roots.config / "triage.yaml").write_text(
        'version: 1\nretrieval-defaults:\n  "*": portal\n', encoding="utf-8")
    return roots


def vanguard_bytes():
    return activity_page(closing="1,000.00", opening="900.00", deposits="100.00",
                         change="0.00", dividends="0.00",
                         as_of="January 31, 2024", opening_as_of="January 1, 2024")


def test_everything_derivable_is_filled_and_the_record_finalizes(staged):
    record = _stage(staged, vanguard_bytes())
    results = triage.triage(staged)
    assert len(results) == 1
    result = results[0]
    assert result.finalized, result.still_marked
    assert not result.still_marked
    saved = registry.load_registry(staged)[record["sha256"]]
    assert saved["doc-type"] == "statement"
    assert saved["period-end"] == "2024-01-31"
    assert saved["period-start"] == "2024-01-01"
    assert saved["accounts"] == ["example-checking"]
    assert saved["owner"] == "self"
    assert saved["retrieval"] == "portal"
    assert saved["description"], "a description must be composed, not left marked"
    assert not str(saved["path"]).startswith("_inbox"), "the file should have moved"


def test_an_absent_field_is_filled_just_like_a_marked_one(staged):
    """The first version of this module only matched `<UNKNOWN>`, so a record
    that simply lacked `period-end` was never filled and then failed schema
    validation — an error message pointing at the schema for a missing
    derivation."""
    record = _stage(staged, vanguard_bytes())
    record.pop("period-end", None)
    registry.save_record(staged, record)
    results = triage.triage(staged)
    assert results[0].finalized
    assert registry.load_registry(staged)[record["sha256"]]["period-end"] == "2024-01-31"


def test_an_ambiguous_owner_is_left_marked_not_guessed(staged):
    """Two owners configured means the document cannot be attributed by
    elimination. Guessing here puts a balance in the wrong person's ledger."""
    (staged.config / "accounts.yaml").write_text(
        "version: 1\naccounts:\n"
        "  - slug: mine\n    institution: example-custodian\n    type: bank\n"
        "    owner: self\n    tax-treatment: taxable\n"
        '    opened: "2020-01-01"\n    balance-assertions: asserted\n'
        "  - slug: theirs\n    institution: example-custodian\n    type: bank\n"
        "    owner: spouse\n    tax-treatment: taxable\n"
        '    opened: "2020-01-01"\n    balance-assertions: asserted\n',
        encoding="utf-8",
    )
    from personal_finance import generate as gen
    gen.clear_caches()
    _stage(staged, vanguard_bytes())
    results = triage.triage(staged)
    assert not results[0].finalized
    assert "owner" in results[0].still_marked


def test_account_attribution_by_elimination_is_recorded_as_such(staged):
    """The attribution is correct but it is an inference, and the note is what
    lets a reviewer spot a pattern of inferences that turned out wrong."""
    _stage(staged, vanguard_bytes())
    result = triage.triage(staged)[0]
    assert any("by elimination" in n for n in result.notes), result.notes


def test_an_unclassifiable_document_is_quarantined_not_left_to_fail_forever(staged):
    """A document no format can read will fail triage on every future run. Left
    alone that makes the pipeline permanently red, and an alert that always fires
    is an alert nobody reads — which would bury the failures that matter.

    So the state is made explicit instead: quarantined, visible as pending, held
    out of generation, and reversible the moment a parser exists. The raw file is
    never touched (§7)."""
    from pdfbuild import build_pdf

    record = _stage(staged, build_pdf([(40, 100, "an unrelated document")]),
                    filename="mystery.pdf")
    result = triage.triage(staged)[0]
    assert not result.finalized
    assert any("quarantined as unclassifiable" in n for n in result.notes), result.notes
    saved = registry.load_registry(staged)[record["sha256"]]
    assert saved["status"] == "quarantined"
    assert any("no registered format" in str(h.get("reason", "")) for h in saved["history"])


def test_a_record_needing_a_human_decision_is_not_quarantined(staged):
    """The distinction that keeps this safe: 'a person must choose' is not
    'this is unreadable'. Quarantining the first would hide a question behind a
    verdict and silently drop a real document from the ledger."""
    (staged.config / "accounts.yaml").write_text(
        "version: 1\naccounts:\n"
        "  - slug: mine\n    institution: example-custodian\n    type: bank\n"
        "    owner: self\n    tax-treatment: taxable\n"
        '    opened: "2020-01-01"\n    balance-assertions: asserted\n'
        "  - slug: theirs\n    institution: example-custodian\n    type: bank\n"
        "    owner: spouse\n    tax-treatment: taxable\n"
        '    opened: "2020-01-01"\n    balance-assertions: asserted\n',
        encoding="utf-8")
    from personal_finance import generate as gen
    gen.clear_caches()
    record = _stage(staged, vanguard_bytes())
    result = triage.triage(staged)[0]
    assert "owner" in result.still_marked
    assert not any("quarantined" in n for n in result.notes)
    assert registry.load_registry(staged)[record["sha256"]]["status"] == "active"

def test_dry_run_writes_nothing(staged):
    record = _stage(staged, vanguard_bytes())
    triage.triage(staged, apply=False)
    assert registry.load_registry(staged)[record["sha256"]]["doc-type"].startswith("<UNKNOWN")


def test_already_finalized_records_are_left_alone(staged):
    _stage(staged, vanguard_bytes())
    first = triage.triage(staged)
    assert first[0].finalized
    second = triage.triage(staged)
    assert second == [] or all(not r.changed for r in second)


# --- the LLM tier: proposals are validated, never trusted ---------------------------


class FakeClient:
    """A model that answers every question — including the ones it should not."""

    def __init__(self, proposals):
        self._proposals = proposals

    def classify_document(self, path, missing):
        return dict(self._proposals)


def test_a_valid_llm_proposal_is_accepted(staged):
    record = _stage(staged, build_unparsable_pdf(), filename="odd.pdf")
    accepted, rejected = triage.propose_with_llm(
        staged, record, ["owner", "doc-type"], FakeClient({"owner": "self", "doc-type": "statement"}))
    assert accepted == {"owner": "self", "doc-type": "statement"}
    assert rejected == []


def test_a_hallucinated_owner_is_rejected(staged):
    """The whole safety property. A model inventing an account holder must not be
    able to write it into the registry; the value is checked against the same
    closed vocabulary a human answer would be."""
    record = _stage(staged, build_unparsable_pdf(), filename="odd.pdf")
    accepted, rejected = triage.propose_with_llm(
        staged, record, ["owner"], FakeClient({"owner": "Christopher Johnson"}))
    assert accepted == {}
    assert rejected == ["owner"]


def test_a_hallucinated_institution_is_rejected(staged):
    record = _stage(staged, build_unparsable_pdf(), filename="odd.pdf")
    accepted, rejected = triage.propose_with_llm(
        staged, record, ["institution"], FakeClient({"institution": "Fidelity Investments LLC"}))
    assert accepted == {} and rejected == ["institution"]
    # and the configured one is accepted
    ok, bad = triage.propose_with_llm(
        staged, record, ["institution"], FakeClient({"institution": "example-custodian"}))
    assert ok == {"institution": "example-custodian"} and bad == []


def test_a_model_proposal_cannot_introduce_an_unrequested_field(staged):
    record = _stage(staged, build_unparsable_pdf(), filename="odd.pdf")
    accepted, _ = triage.propose_with_llm(
        staged, record, ["owner"], FakeClient({"owner": "self", "status": "lost"}))
    assert accepted == {"owner": "self"}, "the model may only answer what was asked"


def build_unparsable_pdf():
    from pdfbuild import build_pdf

    return build_pdf([(40, 100, "nothing recognizable")])


def test_a_malformed_accounts_config_is_loud_not_silent(staged):
    """The most likely way a cron run stops doing useful work while reporting
    success: `accounts.yaml` gains a syntax error, every lookup returns empty,
    nothing is attributed, and the stage still exits 0.

    A missing config is normal. An unreadable one is a breakage, and the two must
    not look alike."""
    (staged.config / "accounts.yaml").write_text(
        "version: 1\naccounts: [unclosed\n", encoding="utf-8")
    _stage(staged, vanguard_bytes())
    results = triage.triage(staged)
    config_results = [r for r in results if r.doc_id == "config"]
    assert config_results, "a broken config must surface as its own result"
    assert any("CONFIG UNREADABLE" in n for n in config_results[0].notes)
    assert config_results[0].still_marked == ["accounts.yaml"]


def test_a_missing_accounts_config_is_not_reported_as_broken(staged):
    (staged.config / "accounts.yaml").unlink()
    _stage(staged, vanguard_bytes())
    results = triage.triage(staged)
    assert not any("CONFIG UNREADABLE" in n for r in results for n in r.notes)
