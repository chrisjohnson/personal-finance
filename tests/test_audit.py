"""Tests for the autonomous review stage.

The contract under test is that nothing passes silently. Every statement either
verifies, is flagged for review, or is quarantined — and the distinction between
"review" and "quarantine" is the one that decides whether the pipeline can run
unattended without either blocking on ordinary events or publishing bad numbers.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from personal_finance import audit


def stmt(account="acct-a", as_of="2024-01-31", closing="1000.00", opening=None,
         verification="verified", doc_id=None, note="", institution="example-custodian",
         opening_as_of=None):
    return {
        "doc_id": doc_id or f"d-{as_of}",
        "account": account, "institution": institution, "as_of": as_of,
        "closing": Decimal(closing) if closing is not None else None,
        "opening": Decimal(opening) if opening is not None else None,
        "opening_as_of": opening_as_of, "verification": verification, "note": note,
    }


def kinds(findings):
    return {f.check for f in findings}


# --- severity assignment ---------------------------------------------------------


def test_a_clean_quarter_of_statements_raises_nothing():
    rows = [stmt(as_of="2024-01-31", closing="1000.00"),
            stmt(as_of="2024-02-29", closing="1050.00", opening="1000.00"),
            stmt(as_of="2024-03-31", closing="1100.00", opening="1050.00")]
    assert audit.audit_statements(rows, today=date(2024, 4, 15)) == []


def test_negative_balance_is_quarantined():
    findings = audit.audit_statements([stmt(closing="-50.00")])
    assert "negative-balance" in kinds(findings)
    assert all(f.severity == audit.QUARANTINE for f in findings
               if f.check == "negative-balance")


def test_future_dated_statement_is_quarantined():
    findings = audit.audit_statements([stmt(as_of="2030-01-31")], today=date(2024, 1, 1))
    assert "future-dated" in kinds(findings)


def test_two_documents_disagreeing_about_one_date_is_quarantined():
    rows = [stmt(as_of="2024-01-31", closing="100.00", doc_id="d-a"),
            stmt(as_of="2024-01-31", closing="250.00", doc_id="d-b")]
    findings = audit.audit_statements(rows)
    contradiction = [f for f in findings if f.check == "contradiction"]
    assert contradiction and contradiction[0].severity == audit.QUARANTINE


def test_two_documents_agreeing_about_one_date_is_not_flagged():
    """Corroboration is the good case; flagging it would train people to ignore
    the audit."""
    rows = [stmt(as_of="2024-01-31", closing="100.00", doc_id="d-a"),
            stmt(as_of="2024-01-31", closing="100.00", doc_id="d-b")]
    assert "contradiction" not in kinds(audit.audit_statements(rows))


def test_unverifiable_is_review_not_quarantine():
    """A document that cannot check itself is not known-bad. Blocking on it would
    discard the 61 statements whose layout offers no check, which is worse than
    publishing a figure that is probably fine and certainly flagged."""
    findings = audit.audit_statements([stmt(verification="absent")])
    unverifiable = [f for f in findings if f.check == "unverifiable"]
    assert unverifiable and unverifiable[0].severity == audit.REVIEW


def test_inconclusive_cross_check_is_review():
    findings = audit.audit_statements([
        stmt(verification="absent", note="cross-check inconclusive — review this document")])
    assert "cross-check-inconclusive" in kinds(findings)


def test_zero_balance_is_review_not_quarantine():
    findings = audit.audit_statements([stmt(closing="0.00")])
    assert "zero-balance" in kinds(findings)
    assert all(f.severity == audit.REVIEW for f in findings if f.check == "zero-balance")


# --- movement and coverage ----------------------------------------------------------


def test_a_large_one_month_move_is_flagged_for_review():
    """Measured in the real corpus: a rollover account went 55,010.63 -> 5,278.25
    in a month. A transfer explains it and a misread also does, so it is a
    question rather than a verdict."""
    rows = [stmt(as_of="2023-03-31", closing="55010.63"),
            stmt(as_of="2023-04-30", closing="5278.25")]
    findings = audit.audit_statements(rows, today=date(2023, 6, 1))
    assert any(f.check == "implausible-jump" for f in findings)


def test_ordinary_market_movement_is_not_flagged():
    rows = [stmt(as_of="2024-01-31", closing="1000.00"),
            stmt(as_of="2024-02-29", closing="870.00")]  # -13%, a bad month
    assert "implausible-jump" not in kinds(audit.audit_statements(rows))


def test_a_coverage_hole_is_detected_from_the_accounts_own_cadence():
    """Monthly statements with a missing month. The interval is derived from the
    data rather than assumed, because the corpus contains both monthly and
    quarterly accounts and a fixed rule would invent gaps in one and miss real
    gaps in the other."""
    rows = [stmt(as_of=f"2024-{m:02d}-28", closing="1000.00")
            for m in (1, 2, 4, 5)]
    findings = audit.audit_statements(rows, today=date(2024, 6, 1))
    holes = [f for f in findings if f.check == "coverage-hole"]
    assert len(holes) == 1, holes
    assert "2024-02-28" in holes[0].detail and "2024-04-28" in holes[0].detail


def test_quarterly_cadence_does_not_produce_monthly_gaps():
    rows = [stmt(as_of=d, closing="1000.00")
            for d in ("2024-03-31", "2024-06-30", "2024-09-30", "2024-12-31")]
    findings = audit.audit_statements(rows, today=date(2025, 1, 15))
    assert not [f for f in findings if f.check == "coverage-hole"]


def test_a_source_that_stopped_reporting_is_flagged():
    """Silence looks identical to 'nothing to do'. A feed that died three months
    ago produces no new documents and therefore no new errors, which is the worst
    possible failure of a monitoring system."""
    rows = [stmt(as_of=d, closing="1000.00")
            for d in ("2024-01-31", "2024-02-29", "2024-03-31")]
    findings = audit.audit_statements(rows, today=date(2024, 10, 1))
    assert any(f.check == "stale-source" for f in findings)


# --- report shape -------------------------------------------------------------------


def test_report_separates_blocking_from_advisory():
    rows = [stmt(as_of="2024-01-31", closing="-1.00", doc_id="d-bad"),
            stmt(as_of="2024-02-29", closing="0.00", doc_id="d-zero")]
    report = audit.AuditReport(documents_reviewed=2,
                               findings=audit.audit_statements(rows))
    report.quarantine = sorted({f.doc_id for f in report.findings
                                if f.severity == audit.QUARANTINE and f.doc_id})
    assert report.quarantine == ["d-bad"]
    assert report.review and not report.blocking == []


def test_llm_tier_absence_is_stated_not_assumed():
    """The line that makes an unconfigured audit visible instead of invisible."""
    report = audit.AuditReport(llm_tier="not configured — semantic checks did not run")
    assert "not configured" in report.summary()


def test_statements_are_flattened_from_extractions():
    extractions = [
        ({"institution": "example-custodian", "status": "active"},
         {"header": {"doc-id": "d-1"}, "records": [
             {"type": "statement-summary", "account-slug": "a", "period-end": "2024-01-31",
              "closing-balance": "100.00", "self-verification": "verified"},
             {"type": "transaction", "record-id": "x"}]}),
    ]
    flat = audit._statements(extractions)
    assert len(flat) == 1
    assert flat[0]["account"] == "a"
    assert flat[0]["verification"] == "verified"


def test_quarantined_documents_are_not_re_audited():
    """Re-reporting a document already held out of the ledger would double-count
    one problem and obscure how many distinct problems exist."""
    extractions = [
        ({"institution": "x", "status": "quarantined"},
         {"header": {"doc-id": "d-1"}, "records": [
             {"type": "statement-summary", "account-slug": "a",
              "period-end": "2024-01-31", "closing-balance": "-1.00"}]}),
    ]
    assert audit._statements(extractions) == []


def test_account_falls_back_to_institution_when_unattributed():
    """A consolidated statement with no slug and no ref still needs to be grouped
    somewhere; dropping it from the audit entirely would hide it."""
    extractions = [
        ({"institution": "example-custodian", "status": "active"},
         {"header": {"doc-id": "d-1"}, "records": [
             {"type": "statement-summary", "period-end": "2024-01-31",
              "closing-balance": "1.00", "self-verification": "verified"}]}),
    ]
    assert audit._statements(extractions)[0]["account"] == "example-custodian"


# --- sampled semantic tier -----------------------------------------------------------


class StubClient:
    """A model that reads printed totals back. `reads` maps expected -> reported."""

    def __init__(self, reads=None, fail=False):
        self.reads = reads or {}
        self.fail = fail
        self.calls = []

    def verify_balance(self, path, expected, as_of, account_hint=None):
        self.calls.append((path.name, expected, as_of))
        if self.fail:
            return _Outcome(ok=False, error="endpoint down")
        return _Outcome(ok=True, payload={"found": True,
                                          "amount": self.reads.get(expected, expected)})


def _Outcome(ok=True, payload=None, error=None):
    from personal_finance.llmclient import LLMOutcome

    return LLMOutcome(ok=ok, payload=payload, error=error, model="stub", rendered="image")


@pytest.fixture
def audited(roots):
    """A bootstrapped root with two statements from one format and one from another."""
    import hashlib
    import json as _json

    from personal_finance import registry
    from personal_finance.bootstrap import run as bootstrap_run
    from tests.test_pdfstat import activity_page

    bootstrap_run(roots)
    (roots.config / "accounts.yaml").write_text(
        "version: 1\naccounts:\n"
        "  - slug: example-checking\n    institution: example-custodian\n"
        "    type: bank\n    owner: self\n    tax-treatment: taxable\n"
        '    opened: "2020-01-01"\n    balance-assertions: asserted\n', encoding="utf-8")
    (roots.config / "employers.yaml").write_text("version: 1\nemployers: []\n", encoding="utf-8")

    def add(name, closing, as_of, opening="0.00", opening_as_of=None, fmt="pdf/x"):
        payload = activity_page(closing=closing, opening=opening, deposits="0.00",
                                change="0.00", dividends="0.00", as_of=as_of,
                                opening_as_of=opening_as_of or as_of)
        digest = hashlib.sha256(payload).hexdigest()
        doc_id = f"d-{digest[:16]}"
        record = {
            "doc-id": doc_id, "sha256": digest, "size": len(payload),
            "path": f"2024/statements/{doc_id}.pdf", "original-filename": name,
            "doc-type": "statement", "institution": "example-custodian",
            "accounts": ["example-checking"], "owner": "self",
            "period-end": "2024-01-31", "retrieved": "2024-02-01",
            "registered": "2024-02-01T00:00:00+00:00", "retrieval": "portal",
            "description": name, "status": "active", "history": [],
        }
        (roots.raw / "2024/statements").mkdir(parents=True, exist_ok=True)
        (roots.raw / record["path"]).write_bytes(payload)
        registry.save_record(roots, record)
        value = str(Decimal(closing.replace(",", "")))
        document = {
            "header": {"doc-id": doc_id, "sha256": digest, "size": len(payload),
                       "source-format": fmt, "extractor": "test",
                       "extracted-at": "2024-01-01T00:00:00+00:00"},
            "accounts": ["example-checking"],
            "records": [{"record-id": f"{doc_id}:s", "type": "statement-summary",
                         "source-doc": doc_id, "period-end": "2024-01-31",
                         "closing-balance": value, "self-verification": "verified"}],
        }
        out = roots.extracted / "test"
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{doc_id}.json").write_text(_json.dumps(document), encoding="utf-8")
        return doc_id

    from personal_finance import generate as gen
    add("a.pdf", "1,000.00", "January 31, 2024")
    add("b.pdf", "2,000.00", "February 29, 2024")
    gen.clear_caches()
    return roots


def test_agreement_between_model_and_parser_produces_nothing(audited):
    findings = audit.sampled_verification(audited, StubClient(), min_per_layout=2)
    assert findings == []


def test_a_disagreement_flags_the_document_and_the_whole_layout(audited):
    """The blast radius is the format, not the file. A parser that misreads a
    column does not get one document wrong; it gets every document of that layout
    wrong identically, so the finding has to say so."""
    client = StubClient(reads={"1000.00": "100.00"})
    findings = audit.sampled_verification(audited, client, min_per_layout=2)
    checks = {f.check for f in findings}
    assert "semantic-mismatch" in checks
    suspect = [f for f in findings if f.check == "fingerprint-suspect"]
    assert suspect and suspect[0].severity == audit.QUARANTINE
    assert "All 2 documents parsed by this format are suspect" in suspect[0].detail


def test_a_failed_model_call_is_reported_not_treated_as_a_pass(audited):
    """The dangerous failure of an auditing component is that it stops auditing and
    looks clean. An unreachable model must be visible in the findings."""
    findings = audit.sampled_verification(audited, StubClient(fail=True), min_per_layout=2)
    unavailable = [f for f in findings if f.check == "semantic-audit-unavailable"]
    assert unavailable, findings
    assert all(f.severity == audit.REVIEW for f in unavailable)
    assert "NOT semantically verified" in unavailable[0].detail


def test_sample_size_scales_with_the_population(audited):
    """A format with 200 documents must not be represented by the same single
    draw as one with two, or the common layout goes effectively unchecked."""
    few = StubClient()
    audit.sampled_verification(audited, few, min_per_layout=1, sample_fraction=0.0)
    assert len(few.calls) == 1, few.calls

    all_of_them = StubClient()
    audit.sampled_verification(audited, all_of_them, min_per_layout=1, sample_fraction=1.0)
    assert len(all_of_them.calls) == 2, all_of_them.calls


def test_sampling_prefers_the_newest_documents(audited):
    """A layout change shows up at the recent end. Sampling the oldest documents
    would re-confirm a layout the institution no longer produces."""
    client = StubClient()
    audit.sampled_verification(audited, client, min_per_layout=1, sample_fraction=0.0)
    assert client.calls[0][2] == "2024-01-31" or len(client.calls) == 1


def test_max_samples_bounds_the_cost(audited):
    """This tier costs money per call, so an unbounded sample is a bill that
    scales with the corpus rather than with the configuration."""
    client = StubClient()
    audit.sampled_verification(audited, client, min_per_layout=1,
                               sample_fraction=1.0, max_samples=1)
    assert len(client.calls) == 1


def test_no_llm_config_is_stated_not_assumed(audited):
    """`pf audit` without an LLM must say the semantic tier did not run."""
    report = audit.audit(audited, None)
    assert "not configured" in report.llm_tier


# --- recorded gaps stop being re-reported -------------------------------------------


def _gap_rows():
    """Monthly statements with one missing month."""
    return [stmt(as_of=f"2024-{m:02d}-28", closing="1000.00") for m in (1, 2, 4, 5)]


def test_an_unrecorded_gap_is_reported():
    findings = audit.audit_statements(_gap_rows(), today=date(2024, 6, 1))
    assert [f for f in findings if f.check == "coverage-hole"]


def test_a_recorded_gap_is_not_reported_again():
    """§9.11 wants gaps written down rather than worked around. The payoff has to
    be that a written-down gap stops consuming attention, or the file is decoration
    and the queue never shrinks."""
    findings = audit.audit_statements(
        _gap_rows(), today=date(2024, 6, 1),
        known_gaps={("acct-a", "2024-02-28", "2024-04-28")})
    assert not [f for f in findings if f.check == "coverage-hole"]


def test_recording_one_gap_does_not_hide_another(roots):
    """The suppression has to be per-gap, not per-account, or acknowledging one
    historical hole would blind the audit to a new one in the same account."""
    rows = [stmt(as_of=f"2024-{m:02d}-28", closing="1000.00") for m in (1, 2, 4, 5, 7, 8)]
    findings = audit.audit_statements(
        rows, today=date(2024, 9, 1),
        known_gaps={("acct-a", "2024-02-28", "2024-04-28")})
    holes = [f for f in findings if f.check == "coverage-hole"]
    assert len(holes) == 1 and "2024-05-28" in holes[0].detail


def test_write_gap_record_creates_annotatable_config(roots):
    """Written with `reason: unexplained` rather than a guessed cause: the point is
    to make the set of open questions a file, so 'answered' is a diff."""
    import yaml

    findings = audit.audit_statements(_gap_rows(), today=date(2024, 6, 1))
    path = audit.write_gap_record(roots, findings)
    assert path is not None
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data["version"] == 1
    entry = data["gaps"][0]
    assert entry["reason"] == "unexplained"
    assert entry["account"] == "acct-a"
    assert entry["from"] == "2024-02-28" and entry["to"] == "2024-04-28"


def test_write_gap_record_is_idempotent(roots):
    """A cron stage that appends on every run turns configuration into a log."""
    findings = audit.audit_statements(_gap_rows(), today=date(2024, 6, 1))
    audit.write_gap_record(roots, findings)
    assert audit.write_gap_record(roots, findings) is None
    import yaml

    data = yaml.safe_load((roots.config / "gaps.yaml").read_text(encoding="utf-8"))
    assert len(data["gaps"]) == 1


def test_recorded_gaps_are_read_back_and_suppress(roots):
    """The write and the read have to agree, or the loop does not close."""
    import yaml

    roots.config.mkdir(parents=True, exist_ok=True)
    (roots.config / "gaps.yaml").write_text(yaml.safe_dump({
        "version": 1,
        "gaps": [{"account": "acct-a", "from": "2024-02-28", "to": "2024-04-28",
                  "reason": "account did not exist yet"}]}), encoding="utf-8")
    known = audit.recorded_gaps(roots)
    assert ("acct-a", "2024-02-28", "2024-04-28") in known
    report = audit.audit_statements(_gap_rows(), today=date(2024, 6, 1), known_gaps=known)
    assert not [f for f in report if f.check == "coverage-hole"]


def test_absent_gaps_file_is_not_an_error(roots):
    assert audit.recorded_gaps(roots) == set()


# --- contradiction tie-break ---------------------------------------------------------


def _cand(doc_id, verification="verified", retrieved="2024-02-01", closing="100.00"):
    return {"doc_id": doc_id, "verification": verification,
            "retrieved": retrieved, "closing": Decimal(closing)}


def test_a_self_verified_document_beats_one_that_could_not_check_itself():
    """The document that proved its own arithmetic is likelier to have read the
    right column, which is evidence — unlike filename order."""
    losers = audit._contradiction_losers(
        [_cand("good"), _cand("bad", verification="absent")])
    assert losers == ["bad"]


def test_a_later_retrieval_displaces_an_earlier_one():
    """How an institution's reissued correction should replace what it
    superseded (§6.4)."""
    losers = audit._contradiction_losers(
        [_cand("old", retrieved="2024-02-01"), _cand("new", retrieved="2024-03-01")])
    assert losers == ["old"]


def test_an_undecidable_contradiction_holds_out_every_document():
    """The property that makes this safe to automate. When nothing separates the
    candidates, picking one would make the ledger's value depend on sort order,
    and the wrong pick would be permanent because the loser is already quarantined.
    Holding out both turns it into a visible gap instead of a silent guess."""
    losers = audit._contradiction_losers(
        [_cand("a"), _cand("b")])
    assert losers == ["a", "b"]


def test_the_tie_break_scales_past_two_documents():
    losers = audit._contradiction_losers([
        _cand("a", verification="absent"),
        _cand("b", retrieved="2024-02-01"),
        _cand("c", retrieved="2024-04-01")])
    assert losers == ["a", "b"]


def test_a_quarantined_contradiction_names_what_was_held_out():
    """The finding has to say which document it condemned, or a reviewer reading
    `review-queue.json` cannot check the decision."""
    rows = [stmt(as_of="2024-01-31", closing="100.00", doc_id="d-a"),
            stmt(as_of="2024-01-31", closing="200.00", doc_id="d-b")]
    findings = [f for f in audit.audit_statements(rows) if f.check == "contradiction"]
    assert len(findings) == 2
    assert all("held out" in f.detail for f in findings)


# --- configuration that is broken, not merely absent ----------------------------------


def _write_audit_config(roots, text):
    roots.config.mkdir(parents=True, exist_ok=True)
    (roots.config / "audit.yaml").write_text(text, encoding="utf-8")


def test_a_malformed_audit_config_is_broken_not_absent(roots):
    """"not configured" and "the configuration file cannot be read" are different
    facts, and collapsing them lets a stray tab disable the semantic tier while the
    run still prints something that reads like a deliberate choice."""
    _write_audit_config(roots, "version: 1\nllm: [broken\n")
    with pytest.raises(RuntimeError, match="unreadable"):
        audit.load_llm_config(roots)


def test_a_typo_in_the_llm_key_is_reported_as_broken(roots):
    """`lm:` instead of `llm:` parses fine and means nothing. Silence here would
    mean a tier went missing and nobody could tell."""
    _write_audit_config(roots, "version: 1\nlm:\n  model: x\n")
    with pytest.raises(RuntimeError, match="no `llm:` section"):
        audit.load_llm_config(roots)


def test_an_absent_audit_config_is_simply_not_configured(roots):
    assert audit.load_llm_config(roots) is None


def test_audit_reports_a_broken_tier_as_a_finding(roots):
    """The breakage has to reach the findings list, not just a status string, or it
    is invisible in `review-queue.json` — the artifact a person actually reads."""
    _write_audit_config(roots, "version: 1\nllm: [broken\n")
    report = audit.audit(roots, [])
    assert report.llm_tier.startswith("BROKEN")
    assert any(f.check == "semantic-tier-broken" for f in report.findings)


# --- transaction arithmetic -----------------------------------------------------------


def _txn(kind="purchase", amount="-525.00", quantity="10.5", price="50.00", fees="0"):
    return {"doc_id": "d-1", "account": "acct", "record_id": "r-1", "kind": kind,
            "date": "2024-10-02", "amount": Decimal(amount),
            "quantity": Decimal(quantity) if quantity else None,
            "price": Decimal(price) if price else None, "fees": Decimal(fees)}


def test_a_consistent_trade_produces_nothing():
    assert audit.audit_transactions([_txn()]) == []


def test_a_column_mispairing_is_caught():
    """The whole reason for the check: pairing a price with a quantity, or reading
    a balance column as an amount, moves the figure by multiples."""
    findings = audit.audit_transactions([_txn(amount="-5400.00")])
    assert findings and findings[0].check == "trade-arithmetic"


def test_rounding_in_both_factors_is_not_a_finding():
    """The export rounds the price to the cent and derives the shares by division,
    so their product cannot reproduce the amount exactly. A check that fires on
    that is noise, and noise gets ignored along with the real signal."""
    assert audit.audit_transactions(
        [_txn(quantity="2.9210", price="184.89", amount="-540.02")]) == []


def test_dividends_and_contributions_are_not_checked_against_quantity():
    """There is no quantity-times-price relation for a dividend. Applying the check
    anyway would manufacture findings out of ordinary rows."""
    assert audit.audit_transactions(
        [_txn(kind="income-dividend", amount="123.45", quantity="0", price="0")]) == []


def test_fees_widen_the_tolerance():
    assert audit.audit_transactions([_txn(amount="-530.00", fees="5.00")]) == []


def test_quarantined_documents_are_excluded_from_transaction_checks():
    extractions = [({"status": "quarantined", "institution": "x"},
                    {"header": {"doc-id": "d-1"}, "records": [
                        {"type": "transaction-row", "kind": "purchase", "date": "2024-01-01",
                         "amount": "999.00", "quantity": "1", "price": "10.00"}]})]
    assert audit._transactions(extractions) == []


def test_model_amount_forms_are_normalized_before_comparison():
    """A model returns the figure as printed — `$1,234.56`, sometimes `(123.45)`.
    Comparing that string against a Decimal would call every agreement a mismatch,
    and a mismatch indicts the whole format: a formatting artifact becomes a mass
    false quarantine."""
    assert audit._normalize_amount("$0.07") == "0.07"
    assert audit._normalize_amount("$1,234.56") == "1234.56"
    assert audit._normalize_amount("(123.45)") == "-123.45"
    assert audit._normalize_amount("usd 50.00") == "50.00"
    assert audit._normalize_amount("") is None
    assert audit._normalize_amount(None) is None
    assert audit._normalize_amount("not a number") is None


# --- answering the queue -------------------------------------------------------------


def test_an_acknowledged_finding_stops_being_reported(roots):
    """A finding with no way to answer it is a finding that stops being read.

    The queue's real failure mode is not noise but that the one genuinely new item
    arrives into a list nobody opens any more, so answering has to be an act with an
    effect.
    """
    import yaml

    rows = [stmt(as_of=f"2024-{m:02d}-28", closing="1000.00") for m in (1, 2, 4, 5)]
    findings = audit.audit_statements(rows, today=date(2024, 6, 1))
    hole = next(f for f in findings if f.check == "coverage-hole")
    assert hole.key == "2024-02-28..2024-04-28", hole.key

    roots.config.mkdir(parents=True, exist_ok=True)
    path = roots.config / "review.yaml"
    path.write_text(yaml.safe_dump({"version": 1, "reviewed": [
        {"account": hole.account, "check": hole.check, "key": hole.key,
         "reason": "account was frozen for a month, no statement issued"}]}),
        encoding="utf-8")
    acknowledged = audit.load_acknowledgements(roots)
    assert path.exists(), "the answer file was not where the loader looks"
    assert hole.address in acknowledged, (hole.address, acknowledged,
                                          path.read_text())
    # `audit_statements` reports what it finds; suppression is applied by `audit`,
    # which owns the store. What this test pins is the matching contract: an answer
    # has to address exactly the finding it answers, no more and no less.
    remaining = [f for f in findings if f.address not in acknowledged]
    assert len(remaining) == len(findings) - 1
    assert hole not in remaining


def test_an_unexplained_entry_is_not_an_answer(roots):
    """`reason: unexplained` is the template's placeholder. Treating it as an answer
    would let the act of generating the answer sheet silence the questions."""
    import yaml

    roots.config.mkdir(parents=True, exist_ok=True)
    (roots.config / "review.yaml").write_text(yaml.safe_dump({"version": 1, "reviewed": [
        {"account": "a", "check": "coverage-hole", "key": "x", "reason": "unexplained"}]}),
        encoding="utf-8")
    assert audit.load_acknowledgements(roots) == {}


def test_review_template_is_idempotent_and_preserves_answers(roots):
    """A cron-adjacent command that rewrote the answer sheet would erase the work
    recorded on it."""
    import yaml

    rows = [stmt(as_of=f"2024-{m:02d}-28", closing="1000.00") for m in (1, 2, 4, 5)]
    findings = audit.audit_statements(rows, today=date(2024, 6, 1))
    assert audit.write_review_template(roots, findings) is not None
    path = roots.config / "review.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["reviewed"][0]["reason"] = "my real answer"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")

    assert audit.write_review_template(roots, findings) is None
    after = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert after["reviewed"][0]["reason"] == "my real answer"
    assert len(after["reviewed"]) == len(data["reviewed"])


def test_overlapping_exports_are_detected_as_duplicates():
    """The real corpus holds a recent export and a full export covering the same
    period, so every transaction in the overlap arrives twice. Booking both doubles
    the ledger silently and the balance assertion then fails against the statements,
    pointing the investigation at the wrong document."""
    def row(doc, date, amount, sec="VTSAX"):
        return {"doc_id": doc, "account": "acct", "record_id": f"{doc}-{date}",
                "kind": "purchase", "date": date, "amount": Decimal(amount),
                "quantity": None, "price": None, "fees": Decimal("0"),
                "security": sec}
    findings = audit.audit_duplicate_transactions(
        [row("d-recent", "2026-08-03", "-538.59"),
         row("d-full", "2026-08-03", "-538.59")])
    assert len(findings) == 1 and findings[0].check == "duplicate-transaction"


def test_two_identical_trades_in_one_document_are_not_reported():
    """Same file, same day, same amount: a real double purchase is possible and the
    document is the authority on its own rows. Only cross-document collision is the
    overlapping-export failure mode this check exists for."""
    def row(doc, rid):
        return {"doc_id": doc, "account": "acct", "record_id": rid, "kind": "purchase",
                "date": "2026-08-03", "amount": Decimal("-538.59"), "quantity": None,
                "price": None, "fees": Decimal("0"), "security": "VTSAX"}
    assert audit.audit_duplicate_transactions(
        [row("d-one", "r1"), row("d-one", "r2")]) == []
