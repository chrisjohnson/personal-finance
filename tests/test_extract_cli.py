"""Cross-document identity and the `pf extract` command surface.

The registration and per-format tests cover one document at a time. The promises
that actually matter for §8 — the same real transaction in two overlapping
fetches producing one identity, a modification keeping the identity it was
created with — only exist across documents, and nothing else would catch their
breakage.

The CLI half covers the failure modes a person hits first: a typo'd doc-id, a
`--dry-run` that secretly wrote something, and a run that reported success while
a document failed.
"""

from __future__ import annotations

import json

import pytest

from personal_finance import extraction as ex
from personal_finance import registry
from personal_finance.__main__ import main
from personal_finance.bootstrap import run as bootstrap_run
from personal_finance.extraction import ExtractorRegistry
from personal_finance.plaid import AccountResolver
from personal_finance.plaid_extractors import PlaidTransactionsExtractor
from personal_finance.registry import save_record

PLAID_ACCOUNT = "pa-1"
SLUG = "example-checking"

CONFIG = f"""\
version: 1
items:
  - slug: example-item
    institution: example-bank
    accounts:
      - plaid-account-id: {PLAID_ACCOUNT}
        account-slug: {SLUG}
"""


@pytest.fixture
def ready(roots):
    bootstrap_run(roots)
    (roots.config / "plaid.yaml").write_text(CONFIG, encoding="utf-8")
    return roots


def record_for(doc_id, description):
    return {
        "doc-id": doc_id, "sha256": "9" * 64, "size": 10,
        "path": f"_inbox/{doc_id}.json", "original-filename": f"{doc_id}.json",
        "doc-type": "plaid-transactions", "institution": "example-bank",
        "accounts": [SLUG], "owner": "self",
        "period-start": "2024-03-01", "period-end": "2024-03-31",
        "retrieved": "2024-04-01", "registered": "2024-04-01T00:00:00+00:00",
        "retrieval": "plaid api", "description": description,
        "status": "active", "history": [],
    }


def write(roots, record, payload):
    path = roots.raw / record["path"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    save_record(roots, record)


def extractors(roots):
    return ExtractorRegistry([PlaidTransactionsExtractor(AccountResolver(roots))])


def rows_of(roots, record):
    path = ex.extract_document(roots, record, extractors(roots))
    return json.loads(path.read_text(encoding="utf-8"))["records"]


# --- identity across documents ----------------------------------------------------


def test_overlapping_fetches_produce_the_same_record_id(ready):
    """§8's central promise. Two fetches whose windows overlap describe the same
    transaction; if they mint different ids the ledger posts it twice and the
    balance is wrong by that amount forever, with nothing failing to announce
    it."""
    shared = {"transaction_id": "tx-shared", "account_id": PLAID_ACCOUNT,
              "date": "2024-03-10", "name": "Overlapping Charge", "amount": "12.00",
              "pending": False}
    first = record_for("d-" + "1" * 16, "Fetch one")
    second = record_for("d-" + "2" * 16, "Fetch two")
    write(ready, first, {"transactions": [shared]})
    write(ready, second, {"transactions": [shared]})

    a = rows_of(ready, first)[0]["record-id"]
    b = rows_of(ready, second)[0]["record-id"]
    assert a == b == f"{SLUG}:tx-shared"


def test_a_modification_keeps_the_identity_it_was_created_with(ready):
    """The ledger updates a row in place only if the id survives the change. A
    modified transaction that minted a new id would leave the original posted
    and add a second one."""
    original = {"transaction_id": "tx-mod", "account_id": PLAID_ACCOUNT,
                "date": "2024-03-11", "name": "Charge", "amount": "10.00",
                "pending": False}
    changed = dict(original, amount="10.50")
    first, second = record_for("d-" + "3" * 16, "Before"), record_for("d-" + "4" * 16, "After")
    write(ready, first, {"transactions": [original]})
    write(ready, second, {"transactions": [changed]})
    assert rows_of(ready, first)[0]["record-id"] == rows_of(ready, second)[0]["record-id"]


def test_two_documents_yield_no_colliding_ids_within_either(ready):
    """§13: no import-id twice. Within one document a collision is a bug; across
    two documents it is expected and is what deduplication consumes."""
    shared = {"transaction_id": "tx-x", "account_id": PLAID_ACCOUNT,
              "date": "2024-03-12", "name": "Same", "amount": "1.00", "pending": False}
    a, b = record_for("d-" + "5" * 16, "A"), record_for("d-" + "6" * 16, "B")
    write(ready, a, {"transactions": [shared]})
    write(ready, b, {"transactions": [shared, dict(shared, transaction_id="tx-y")]})
    assert [r["record-id"] for r in rows_of(ready, a)] == [f"{SLUG}:tx-x"]
    assert len({r["record-id"] for r in rows_of(ready, b)}) == 2


# --- the command surface -----------------------------------------------------------


def test_extract_reports_a_typo_document(ready, capsys):
    record = record_for("d-" + "7" * 16, "Known")
    save_record(roots=ready, record=record)
    code = main(["extract", "--repo", str(ready.repo), "--data", str(ready.data),
                 "d-doesnotexist"])
    assert code == 1
    assert "no registry record" in capsys.readouterr().err


def test_extract_with_no_arguments_is_a_usage_error(ready, capsys):
    code = main(["extract", "--repo", str(ready.repo), "--data", str(ready.data)])
    assert code == 2
    assert "name document identifiers" in capsys.readouterr().err


def test_extract_all_with_an_empty_registry_is_not_a_failure(ready, capsys):
    code = main(["extract", "--repo", str(ready.repo), "--data", str(ready.data), "--all"])
    assert code == 0
    assert "nothing to do" in capsys.readouterr().out


def test_dry_run_writes_nothing(ready, capsys):
    record = record_for("d-" + "8" * 16, "Dry")
    write(ready, record, {"transactions": [
        {"transaction_id": "t", "account_id": PLAID_ACCOUNT, "date": "2024-03-01",
         "name": "X", "amount": "1.00", "pending": False}]})
    code = main(["extract", "--repo", str(ready.repo), "--data", str(ready.data),
                 record["doc-id"], "--dry-run"])
    assert code == 0
    assert not ex.extraction_path(ready, record).exists()
    assert "would write 0" in capsys.readouterr().out


def test_extract_reports_a_failing_document_and_exits_nonzero(ready, capsys):
    """A run that wrote four files and silently skipped one would read as
    success. The exit code has to carry the failure."""
    good = record_for("d-" + "9" * 16, "Good")
    bad = record_for("d-" + "a" * 16, "Broken")
    write(ready, good, {"transactions": [
        {"transaction_id": "g1", "account_id": PLAID_ACCOUNT, "date": "2024-03-01",
         "name": "X", "amount": "1.00", "pending": False}]})
    write(ready, bad, {"unexpected": "shape"})
    code = main(["extract", "--repo", str(ready.repo), "--data", str(ready.data), "--all"])
    out = capsys.readouterr().out
    assert code == 1
    assert "failed 1" in out
    assert "no extractor" in out


def test_extract_succeeds_and_names_the_written_file(ready, capsys):
    record = record_for("d-" + "b" * 16, "Clean")
    write(ready, record, {"transactions": [
        {"transaction_id": "c1", "account_id": PLAID_ACCOUNT, "date": "2024-03-01",
         "name": "X", "amount": "1.00", "pending": False}]})
    code = main(["extract", "--repo", str(ready.repo), "--data", str(ready.data), "--all"])
    assert code == 0
    out = capsys.readouterr().out
    assert "wrote 1" in out
    assert record["doc-id"] in out


def test_extraction_refuses_an_unfinalized_document_from_the_cli(ready, capsys):
    """Registration leaves markers; extracting at that point would produce
    provenance pointing at a <UNKNOWN>."""
    (ready.inbox / "seed.json").write_text(
        json.dumps({"transactions": []}), encoding="utf-8")
    for plan in registry.plan_all(roots=ready):
        registry.execute(roots=ready, plan=plan)
    records = registry.load_registry(ready)
    incomplete = next(r for r in records.values() if registry.has_markers(r))
    code = main(["extract", "--repo", str(ready.repo), "--data", str(ready.data),
                 incomplete["doc-id"]])
    assert code == 1
    assert "incomplete" in capsys.readouterr().out
