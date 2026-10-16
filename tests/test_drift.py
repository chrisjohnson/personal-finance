"""Tests for format-drift monitoring (§7.1 layer 3).

The monitor watches outcomes, not appearance: two fingerprint schemes were tried
against six years of real statements and both failed, because content varies
monthly and the "structural" labels varied with account activity rather than
layout. What *is* reliable is that a format change produces a refusal newer than
the last success.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from personal_finance import drift


def _write_extraction(roots, doc_id, institution, date, *, parsed=True, fmt="pdf/x"):
    """Drop an extraction file and a registry record so `survey` has something
    to read, without involving the PDF parsers at all."""
    from personal_finance import registry

    # Each fixture needs a distinct sha256: the registry is keyed by content
    # hash, so records sharing one collapse into each other on load and the
    # second document silently disappears.
    digest = hashlib.sha256(doc_id.encode()).hexdigest()
    record = {
        "doc-id": doc_id, "sha256": digest, "size": 1,
        "path": f"2024/statements/{doc_id}.pdf",
        "original-filename": f"{doc_id}.pdf", "doc-type": "statement",
        "institution": institution, "accounts": [], "owner": "self",
        "period-end": date, "retrieved": date,
        "registered": f"{date}T00:00:00+00:00", "retrieval": "portal",
        "description": "test", "status": "active", "history": [],
    }
    registry.save_record(roots, record)
    if parsed:
        records = [{"record-id": f"{doc_id}:summary", "type": "statement-summary",
                    "source-doc": doc_id, "period-end": date, "closing-balance": "1.00"}]
        source_format = fmt
    else:
        records = [{"record-id": f"{doc_id}:raw", "type": "raw-payload",
                    "source-doc": doc_id, "reason": "statement PDF, unrecognized layout: nope"}]
        source_format = "pdf/statement"
    document = {
        "header": {"doc-id": doc_id, "sha256": digest, "size": 1,
                   "source-format": source_format, "extractor": "test",
                   "extracted-at": "2024-01-01T00:00:00+00:00"},
        "accounts": [], "records": records,
    }
    out = roots.extracted / "test"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{doc_id}.json").write_text(json.dumps(document), encoding="utf-8")
    # The registry is cached across a process; a test that writes records
    # directly must invalidate it or the loader keeps seeing the old snapshot.
    from personal_finance import generate as gen
    gen.clear_caches()


@pytest.fixture
def sandbox(roots):
    from personal_finance.bootstrap import run as bootstrap_run
    bootstrap_run(roots)
    return roots


def test_a_clean_history_raises_no_alarm(sandbox):
    for i, date in enumerate(("2024-01-31", "2024-02-29", "2024-03-31")):
        _write_extraction(sandbox, f"d-{i}" + "0" * 15, "example-custodian", date)
    assert drift.check_drift(sandbox) == []


def test_a_refusal_newer_than_the_last_success_is_an_alarm(sandbox):
    """The exact shape of 'the institution changed its documents'."""
    _write_extraction(sandbox, "d-" + "1" * 16, "example-custodian", "2024-01-31")
    _write_extraction(sandbox, "d-" + "2" * 16, "example-custodian", "2024-02-29")
    _write_extraction(sandbox, "d-" + "3" * 16, "example-custodian", "2024-03-31",
                      parsed=False)
    alarms = drift.check_drift(sandbox)
    assert len(alarms) == 1
    assert "format change" in alarms[0]
    assert "example-custodian" in alarms[0]


def test_an_old_refusal_is_history_not_an_alarm(sandbox):
    """A document that arrived before a parser existed must not fire on every
    run. Reporting it is how a monitor gets muted, and a muted monitor is worse
    than none because it is trusted."""
    _write_extraction(sandbox, "d-" + "1" * 16, "example-custodian", "2020-01-31",
                      parsed=False)
    _write_extraction(sandbox, "d-" + "2" * 16, "example-custodian", "2024-03-31")
    assert drift.check_drift(sandbox) == []


def test_sources_are_monitored_independently(sandbox):
    """One institution changing its format must not alarm for another."""
    _write_extraction(sandbox, "d-" + "1" * 16, "example-custodian", "2024-03-31")
    _write_extraction(sandbox, "d-" + "2" * 16, "example-bank", "2024-03-31", parsed=False)
    alarms = drift.check_drift(sandbox)
    assert len(alarms) == 1
    assert "example-bank" in alarms[0]


def test_a_switch_of_format_between_two_working_parsers_is_flagged(sandbox):
    """Both parse, so nothing looks broken — but the layout changed underneath,
    and a silent switch is exactly what a later wrong number would be blamed on."""
    _write_extraction(sandbox, "d-" + "1" * 16, "example-custodian", "2024-01-31",
                      fmt="pdf/layout-a")
    _write_extraction(sandbox, "d-" + "2" * 16, "example-custodian", "2024-02-29",
                      fmt="pdf/layout-b")
    alarms = drift.check_drift(sandbox)
    assert any("2 different formats" in a for a in alarms)


def test_non_statement_documents_do_not_dilute_the_rate(sandbox):
    """A pay stub or tax form was never going to yield a balance. Counting it as
    a refusal would report a 0% hit rate for a source with perfect extraction."""
    from personal_finance import registry
    _write_extraction(sandbox, "d-" + "1" * 16, "example-custodian", "2024-03-31")
    health = drift.survey(sandbox)[0]
    assert health.total == 1
    assert health.hit_rate == 1.0


def test_quarantined_documents_are_excluded(sandbox):
    """A quarantined document is already being handled. Counting its failure
    again would double-report one problem as two."""
    from personal_finance import registry
    _write_extraction(sandbox, "d-" + "1" * 16, "example-custodian", "2024-03-31",
                      parsed=False)
    record = next(r for r in registry.load_registry(sandbox).values()
                  if r.get("doc-id") == "d-" + "1" * 16)
    registry.set_status(sandbox, record, "quarantined", "bad parse, under investigation")
    assert drift.check_drift(sandbox) == []


def test_empty_corpus_produces_no_alarms(sandbox):
    assert drift.survey(sandbox) == []
    assert drift.check_drift(sandbox) == []
