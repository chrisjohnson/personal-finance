"""Tests for bulk-import planning.

The rule under test is a boundary, not a feature: this module may fill in what a
document *states* and must not fill in what a human *decides*. A guessed account
attribution produces a balance asserted against the wrong account, which surfaces
weeks later as a reconciliation mystery rather than as an error where it was made.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from personal_finance import migration
from pdfbuild import build_pdf
from tests.test_pdfstat import fidelity_account_page, fidelity_pdf, overview_page


@pytest.fixture
def corpus(tmp_path):
    """A directory tree imitating the predecessor's layout."""
    (tmp_path / "vanguard" / "statements").mkdir(parents=True)
    (tmp_path / "fidelity" / "hub_statements").mkdir(parents=True)
    (tmp_path / "not-documents").mkdir(parents=True)
    (tmp_path / "vanguard/statements/2024-03-31_roth.pdf").write_bytes(overview_page())
    # Two account pages: a consolidated document is the case that needs a note,
    # and a single-account one must not claim to be one.
    (tmp_path / "fidelity/hub_statements/2023-11-30_hub.pdf").write_bytes(
        fidelity_pdf([
            fidelity_account_page(ref="Z04-773456"),
            fidelity_account_page(ref="233-779876", begin="3,571.71", add="718.68",
                                  sub="-1,389.69", change="14.23", end="2,914.93"),
        ]))
    (tmp_path / "not-documents/random.pdf").write_bytes(
        build_pdf([(40, 100, "an unrelated document")]))
    return tmp_path


def test_a_statement_yields_its_type_and_period_without_any_human_input(corpus):
    plans = migration.plan_directory(corpus)
    by_name = {p.source.name: p for p in plans}
    plan = by_name["2024-03-31_roth.pdf"]
    assert plan.document_type == "statement"
    assert plan.period_end == "2024-03-31"
    assert plan.ready


def test_judgment_fields_stay_outstanding_even_for_a_perfect_document(corpus):
    """The whole point. A document that parses flawlessly still has an owner and
    an account attribution that only a human can supply."""
    plan = next(p for p in migration.plan_directory(corpus)
                if p.source.name == "2024-03-31_roth.pdf")
    assert plan.outstanding == ["owner", "accounts", "description", "retrieval"]


def test_the_institution_hint_comes_from_the_source_directory(corpus):
    hints = {p.source.name: p.institution_hint for p in migration.plan_directory(corpus)}
    assert hints["2024-03-31_roth.pdf"] == "vanguard"
    assert hints["2023-11-30_hub.pdf"] == "fidelity"


def test_scanning_a_leaf_directory_yields_no_hint_rather_than_a_wrong_one(tmp_path):
    """Using the filename as an institution hint reads as a plausible grouping
    and is nonsense. Absence is the honest answer, and it is the difference
    between a reviewer seeing 'no hint' and seeing confident garbage."""
    (tmp_path / "only-here.pdf").write_bytes(overview_page())
    plan = migration.plan_directory(tmp_path)[0]
    assert plan.institution_hint is None
    assert plan.ready, "the document still plans fine; only the hint is withheld"


def test_an_unrecognized_document_is_refused_not_guessed(corpus):
    plan = next(p for p in migration.plan_directory(corpus)
                if p.source.name == "random.pdf")
    assert not plan.ready
    assert "no registered statement format" in plan.error


def test_a_consolidated_document_says_so_with_its_account_references(corpus):
    plan = next(p for p in migration.plan_directory(corpus)
                if p.source.name == "2023-11-30_hub.pdf")
    assert any("consolidated" in n for n in plan.notes)
    assert "3456" in " ".join(plan.notes)


def test_doc_id_is_the_content_hash_prefix_and_matches_the_file(corpus):
    """The document identifier must be derivable from the bytes alone, or the
    provenance chain (§3) cannot be re-established from a raw file."""
    for plan in migration.plan_directory(corpus):
        digest = hashlib.sha256(plan.source.read_bytes()).hexdigest()
        assert plan.doc_id == f"d-{digest[:16]}"
        assert plan.sha256 == digest


def test_fill_applies_derived_fields_and_leaves_markers():
    record = {
        "doc-id": "d-x", "doc-type": "<UNKNOWN: doc-type>",
        "owner": "<UNKNOWN: owner>", "accounts": [], "description": "<UNKNOWN>",
    }
    plan = migration.MigrationPlan(
        source=Path("f.pdf"), doc_id="d-x", sha256="0" * 64, size=1,
        document_type="statement", period_end="2024-03-31",
        outstanding=["owner", "accounts", "description", "retrieval"],
    )
    filled = plan.fill(record)
    assert filled["doc-type"] == "statement"
    assert filled["period-end"] == "2024-03-31"
    assert filled["owner"] == "<UNKNOWN: owner>", "a judgment field must survive untouched"


def test_summarize_counts_by_institution_and_date_range(corpus):
    summary = migration.summarize(migration.plan_directory(corpus))
    assert summary["documents"] == 3
    assert summary["planned"] == 2
    assert summary["refused"] == 1
    assert summary["by_institution"] == {"fidelity": 1, "vanguard": 1}
    assert summary["date_range"] == ("2023-11-30", "2024-03-31")


def test_one_unreadable_file_does_not_abort_the_survey(tmp_path):
    """A truncated download is one bad file, not a reason to stop planning the
    other three hundred."""
    (tmp_path / "x").mkdir()
    (tmp_path / "x/good.pdf").write_bytes(overview_page())
    (tmp_path / "x/truncated.pdf").write_bytes(b"%PDF-1.4 cut off")
    plans = migration.plan_directory(tmp_path / "x")
    assert len(plans) == 2
    assert any(p.error and "unreadable" in p.error for p in plans)


def test_the_cli_surveys_a_directory(corpus, capsys):
    """`pf survey` is the only way this work reaches a human before a migration,
    so the wiring is tested rather than assumed."""
    from personal_finance.__main__ import main

    assert main(["survey", str(corpus)]) == 0
    out = capsys.readouterr().out
    assert "planned" in out and "owner" in out


def test_the_cli_lists_refusals_on_demand(corpus, capsys):
    from personal_finance.__main__ import main

    assert main(["survey", str(corpus), "--refusals"]) == 0
    assert "refused" in capsys.readouterr().out


def test_the_cli_rejects_a_path_that_is_not_a_directory(tmp_path):
    from personal_finance.__main__ import main

    missing = tmp_path / "nope"
    assert main(["survey", str(missing)]) == 2
