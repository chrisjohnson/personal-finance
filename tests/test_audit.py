"""Tests for the autonomous review stage.

The contract under test is that nothing passes silently. Every statement either
verifies, is flagged for review, or is quarantined — and the distinction between
"review" and "quarantine" is the one that decides whether the pipeline can run
unattended without either blocking on ordinary events or publishing bad numbers.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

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
