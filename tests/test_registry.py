"""Tests for registration (§6.2, §6.3, §6.5).

Registration is the only door into `raw/`, and `raw/` is the one tier nothing
can be rebuilt from if it is damaged. So the tests are weighted toward the
destructive edges: duplicates, collisions, half-filled records, and the rule
that a file already in `raw/` is never touched again.
"""

from __future__ import annotations

import hashlib
import re
from datetime import date

import pytest
import yaml

from personal_finance import registry
from personal_finance.bootstrap import run as bootstrap_run


@pytest.fixture
def ready(roots):
    bootstrap_run(roots)
    return roots


def drop(roots, name: str, content: bytes):
    """Put a file in the inbox the way a human would."""
    path = roots.inbox / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


def fill(record, **fields):
    """Replace the judgment markers the way the interview would."""
    for key, value in fields.items():
        record[key] = value
    return record


# --- identity ---------------------------------------------------------------


def test_doc_id_is_the_hash_prefix(ready):
    content = b"date,amount\n2024-01-01,-10.00\n"
    sha = hashlib.sha256(content).hexdigest()
    drop(ready, "statement.csv", content)
    plans = registry.plan_all(ready)
    assert len(plans) == 1
    assert plans[0].inbox.doc_id == f"d-{sha[:16]}"
    assert re.match(r"^d-[0-9a-f]{16}$", plans[0].inbox.doc_id)


def test_filename_date_is_prefilled_and_flagged_as_a_guess(ready):
    drop(ready, "2024-03-31_statement.csv", b"a,b\n")
    record = registry.plan_all(ready)[0].record
    assert record["document-date"] == "2024-03-31"
    # The guess is recorded as a guess, not passed off as knowledge (§2).
    assert any("filename" in entry["change"] for entry in record["history"])


def test_no_date_in_filename_means_no_invented_date(ready):
    drop(ready, "mystery.pdf", b"%PDF-1.4\n")
    record = registry.plan_all(ready)[0].record
    assert "document-date" not in record


# --- the two phases ---------------------------------------------------------


def test_registration_moves_to_staging_and_writes_a_marked_record(ready):
    drop(ready, "statement.csv", b"a,b\n1,2\n")
    for plan in registry.plan_all(ready):
        registry.execute(ready, plan)

    staged = list((ready.raw / registry.STAGING).iterdir())
    assert len(staged) == 1
    assert staged[0].name.startswith("d-")
    assert not (ready.inbox / "statement.csv").exists(), "inbox file must be moved"

    records = list(registry.load_registry(ready).values())
    assert len(records) == 1
    assert registry.has_markers(records[0]), "a fresh record must be visibly incomplete"


def test_dry_run_moves_nothing(ready):
    drop(ready, "statement.csv", b"a,b\n")
    for plan in registry.plan_all(ready):
        registry.execute(ready, plan, dry_run=True)
    assert (ready.inbox / "statement.csv").exists()
    assert not (ready.raw / registry.STAGING).exists()


def test_finalize_refuses_to_invent_a_path(ready):
    drop(ready, "statement.csv", b"a,b\n")
    plan = registry.plan_all(ready)[0]
    registry.execute(ready, plan)
    record = registry.load_registry(ready)[plan.inbox.sha256]
    with pytest.raises(registry.RegistrationError, match="cannot build a canonical path"):
        registry.finalize(ready, record)


def test_finalize_moves_to_the_canonical_path_and_logs_it(ready):
    drop(ready, "statement.csv", b"a,b\n")
    plan = registry.plan_all(ready)[0]
    registry.execute(ready, plan)
    record = registry.load_registry(ready)[plan.inbox.sha256]
    fill(
        record,
        **{
            "doc-type": "statement",
            "institution": "example-bank",
            "accounts": ["example-checking"],
            "owner": "self",
            "retrieval": "portal download",
            "description": "March 2024 checking statement",
            "period-start": "2024-03-01",
            "period-end": "2024-03-31",
        },
    )
    target = registry.finalize(ready, record)
    assert target is not None
    # §6.5 shape, and the doc-id is in the filename so it survives a rename.
    assert target.parent == ready.raw / "example-bank" / "example-checking" / "2024"
    assert target.name.endswith(f"_{record['doc-id']}.csv")
    assert "2024-03-31_statement_" in target.name
    assert not (ready.raw / registry.STAGING / target.name).exists()
    assert any("canonical" in entry["change"] for entry in record["history"])
    assert record["path"] == str(target.relative_to(ready.raw))


def test_finalize_is_idempotent(ready):
    drop(ready, "statement.csv", b"a,b\n")
    plan = registry.plan_all(ready)[0]
    registry.execute(ready, plan)
    record = registry.load_registry(ready)[plan.inbox.sha256]
    fill(
        record,
        **{
            "doc-type": "statement",
            "institution": "example-bank",
            "accounts": ["example-checking"],
            "owner": "self",
            "retrieval": "portal",
            "description": "March statement",
            "period-end": "2024-03-31",
        },
    )
    registry.finalize(ready, record)
    assert registry.finalize(ready, record) is None, "second finalize must be a no-op"


def test_documents_without_an_account_use_a_descriptive_slug(ready):
    """§6.5: non-account documents use a slug like `household` or `irs`."""
    drop(ready, "irs-transcript.pdf", b"%PDF-1.4\n")
    plan = registry.plan_all(ready)[0]
    registry.execute(ready, plan)
    record = registry.load_registry(ready)[plan.inbox.sha256]
    fill(
        record,
        **{
            "doc-type": "transcript",
            "institution": "irs",
            "owner": "joint",
            "retrieval": "IRS online account",
            "description": "2023 account transcript",
            "document-date": "2024-05-01",
        },
    )
    target = registry.finalize(ready, record)
    assert "irs/household/2024/" in str(target)


# --- duplicates and collisions ----------------------------------------------


def test_duplicate_content_is_reported_not_registered(ready):
    content = b"a,b\n1,2\n"
    drop(ready, "statement.csv", content)
    drop(ready, "copy-of-statement.csv", content)
    plans = registry.plan_all(ready)
    duplicates = [p for p in plans if p.is_duplicate]
    assert len(duplicates) == 1
    for plan in plans:
        registry.execute(ready, plan)
    assert len(registry.load_registry(ready)) == 1
    # The duplicate is left where the human put it. §6.2 says "discarded", but
    # deleting a file someone dropped in the inbox is not this tool's call.
    survivor = duplicates[0].inbox.path
    assert survivor.exists(), f"{survivor.name} should have been left in place"


def test_verify_raw_ignores_documents_marked_lost(ready):
    drop(ready, "gone.csv", b"a,b\n")
    plan = registry.plan_all(ready)[0]
    registry.execute(ready, plan)
    record = registry.load_registry(ready)[plan.inbox.sha256]
    record["status"] = "lost"
    record["path"] = "_inbox/does-not-exist.csv"
    registry.save_record(ready, record)
    plan.staging_path.unlink()
    assert registry.verify_raw(ready) == [], "a lost document is recorded, not an error"


def test_re_registering_an_existing_hash_leaves_the_record_alone(ready):
    content = b"a,b\n1,2\n"
    drop(ready, "statement.csv", content)
    plan = registry.plan_all(ready)[0]
    registry.execute(ready, plan)
    first = dict(registry.load_registry(ready)[plan.inbox.sha256])

    drop(ready, "again.csv", content)
    plans = registry.plan_all(ready)
    assert plans[0].is_duplicate
    assert registry.load_registry(ready)[plan.inbox.sha256]["registered"] == first["registered"]


def test_execute_refuses_to_overwrite_a_different_file_at_the_target(ready):
    """The one rule that cannot bend: nothing in raw/ is ever replaced."""
    drop(ready, "statement.csv", b"original\n")
    plan = registry.plan_all(ready)[0]
    plan.staging_path.parent.mkdir(parents=True, exist_ok=True)
    plan.staging_path.write_bytes(b"something else entirely\n")
    with pytest.raises(registry.RegistrationError, match="refusing to overwrite"):
        registry.execute(ready, plan)
    assert plan.staging_path.read_bytes() == b"something else entirely\n"


# --- §13 verification --------------------------------------------------------


def test_verify_raw_catches_a_missing_file(ready):
    drop(ready, "statement.csv", b"a,b\n")
    plan = registry.plan_all(ready)[0]
    registry.execute(ready, plan)
    assert registry.verify_raw(ready) == []
    plan.staging_path.unlink()
    problems = registry.verify_raw(ready)
    assert len(problems) == 1 and "missing" in problems[0]


def test_verify_raw_catches_an_altered_file(ready):
    drop(ready, "statement.csv", b"a,b\n")
    plan = registry.plan_all(ready)[0]
    registry.execute(ready, plan)
    plan.staging_path.write_bytes(b"tampered\n")
    assert any("hash does not match" in p for p in registry.verify_raw(ready))




def test_moving_a_record_between_years_leaves_exactly_one_file(ready):
    """The filing year is derived from the document's date, which phase one does
    not know and finalization supplies. If the old copy is left behind,
    `load_registry` can read the stale one and a plainly finalized document
    reports itself incomplete — a bug that looks like it is somewhere else."""
    record = {
        "doc-id": "d-" + "c" * 16, "sha256": "c" * 64, "size": 1,
        "path": "_inbox/d-" + "c" * 16 + ".json", "original-filename": "x.json",
        "doc-type": "statement", "institution": "example-bank", "accounts": [],
        "owner": "self", "retrieved": "2024-04-01",
        "registered": "2024-04-01T00:00:00+00:00", "retrieval": "portal",
        "description": "moved", "status": "active", "history": [],
    }
    first = registry.save_record(ready, record)          # filed under 2024
    record["period-end"] = "2019-06-30"
    second = registry.save_record(ready, record)         # now belongs to 2019
    assert first != second
    assert not first.exists(), "the old-year copy survived"
    found = list(ready.documents.rglob("d-" + "c" * 16 + ".yaml"))
    assert len(found) == 1
