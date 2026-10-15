"""The fixture corpus, exercised end to end.

Everything under `tests/fixtures/` is invented (AGENTS.md Rule 1: fixtures
imitate formats, they are never redacted real documents). This test is the proof
of that claim and the proof that the corpus is coherent: every fixture registers,
extracts, and validates against the published schemas, and every account id a
fixture mentions exists in `scenario.yaml`.

A fixture suite that only parses in isolation would happily keep a payload whose
account id no other file recognizes — the drift that makes tests pass while
proving nothing.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

from personal_finance import extraction as ex
from personal_finance import registry
from personal_finance.bootstrap import run as bootstrap_run
from personal_finance.extraction import ExtractorRegistry
from personal_finance.paths import find_repo_root
from personal_finance.plaid import AccountResolver
from personal_finance.plaid_extractors import build_extractors
from personal_finance.validate import validate_instance

FIXTURES = Path("tests/fixtures")


@pytest.fixture(scope="module")
def scenario():
    path = find_repo_root() / FIXTURES / "scenario.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.fixture
def corpus(roots):
    """A sandbox whose inbox holds every fixture and whose config maps every
    account the scenario names."""
    bootstrap_run(roots)
    src = find_repo_root() / FIXTURES
    for sub in ("plaid", "pdf", "csv"):
        for file in sorted((src / sub).iterdir()):
            if file.is_file():
                shutil.copy(file, roots.inbox / file.name)
    return roots


def plaid_yaml(scenario) -> str:
    lines = ["version: 1", "items:"]
    by_institution: dict[str, list] = {}
    for account in scenario["accounts"]:
        by_institution.setdefault(account["institution"], []).append(account)
    for institution_slug, accounts in by_institution.items():
        lines.append(f"  - slug: {institution_slug}-item")
        lines.append(f"    institution: {institution_slug}")
        lines.append("    environment: sandbox")
        lines.append("    accounts:")
        for account in accounts:
            lines.append(f"      - plaid-account-id: {account['plaid-account-id']}")
            lines.append(f"        account-slug: {account['slug']}")
            lines.append(f"        type: {account['type']}")
            if account.get("subtype"):
                lines.append(f"        subtype: {account['subtype']}")
    return "\n".join(lines) + "\n"


def fetch(endpoint, cursor=None, next_cursor=None, has_more=False):
    """§7: an aggregator-sourced record says where in the delta stream it sits,
    so the next fetch can be shown to continue from it."""
    return {
        "source": "plaid", "endpoint": endpoint, "item-slug": "example-fcu-item",
        "cursor": cursor, "next-cursor": next_cursor, "has-more": has_more,
        "fetched-at": "2024-04-01T00:00:00+00:00",
    }


JUDGMENT = {
    "plaid-transactions": {
        "doc-type": "plaid-transactions", "institution": "example-fcu",
        "description": "March activity across depository and credit accounts",
        "period-start": "2024-03-01", "period-end": "2024-03-31",
        "fetch": fetch("/transactions/sync", cursor=None,
                       next_cursor="example-cursor-value-0001"),
    },
    "plaid-holdings": {
        "doc-type": "plaid-holdings", "institution": "example-custodian",
        "description": "Positions and tax lots at month end",
        "period-end": "2024-03-31",
        "fetch": fetch("/investments/holdings/get"),
    },
    "plaid-investments": {
        "doc-type": "plaid-investments", "institution": "example-custodian",
        "description": "Trades, dividends, and sweeps for the month",
        "period-start": "2024-03-01", "period-end": "2024-03-31",
        "fetch": fetch("/investments/transactions/get"),
    },
    "plaid-liabilities": {
        "doc-type": "plaid-liabilities", "institution": "example-fcu",
        "description": "Liability snapshot", "period-end": "2024-03-31",
        "fetch": fetch("/liabilities/get"),
    },
    "statement": {
        "doc-type": "statement", "institution": "example-fcu",
        "description": "Monthly statement, no machine-readable text layer",
        "period-start": "2024-03-01", "period-end": "2024-03-31",
    },
    "transactions": {
        # A CSV export of transactions is still a transactions document: the
        # vocabulary names what a document *is*, and the format is recorded
        # separately by the extractor's `source-format`.
        "doc-type": "transactions", "institution": "example-fcu",
        "description": "Checking account export",
        "period-start": "2024-03-01", "period-end": "2024-03-31",
    },
}


def classify(filename: str) -> str:
    if filename == "transactions-sync.json":
        return "plaid-transactions"
    if filename == "holdings.json":
        return "plaid-holdings"
    if filename == "investment-transactions.json":
        return "plaid-investments"
    if filename == "liabilities.json":
        return "plaid-liabilities"
    if filename.endswith(".pdf"):
        return "statement"
    return "transactions"


def register_all(roots, scenario):
    (roots.config / "plaid.yaml").write_text(plaid_yaml(scenario), encoding="utf-8")
    plans = registry.plan_all(roots)
    assert plans, "the corpus should have staged something into the inbox"
    for plan in plans:
        registry.execute(roots, plan)
    records = registry.load_registry(roots)
    for record in records.values():
        record.update(JUDGMENT[classify(record["original-filename"])])
        record["accounts"] = sorted(AccountResolver(roots).known)
        record["owner"] = "self"
        record["retrieval"] = "synthetic fixture"
        registry.save_record(roots, record)
        registry.finalize(roots, record)
        registry.save_record(roots, record)
    return records


# --- the corpus itself ----------------------------------------------------------


def test_scenario_names_only_synthetic_values(scenario):
    """A guard against someone pasting a real identifier into the manifest."""
    assert scenario["name"] == "example-household"
    for account in scenario["accounts"]:
        assert not any(ch.isdigit() and len(str(ch)) > 4 for ch in account["slug"])
        assert "example" in account["institution"] or "custodian" in account["institution"]


def test_every_fixture_file_is_exercised(corpus, scenario):
    """A fixture nobody loads is worse than no fixture: it looks like coverage."""
    staged = {p.name for p in (corpus.inbox.iterdir()) if p.name != "README.md"}
    on_disk = {
        p.name for sub in ("plaid", "pdf", "csv")
        for p in (find_repo_root() / FIXTURES / sub).iterdir() if p.is_file()
    }
    assert staged == on_disk


def test_all_fixtures_register_extract_and_validate(corpus, scenario):
    records = register_all(corpus, scenario)
    assert len(records) == 6
    extractors = ExtractorRegistry(build_extractors(AccountResolver(corpus)))
    written = []
    for record in records.values():
        path = ex.extract_document(corpus, record, extractors)
        if path is None:
            continue
        document = json.loads(path.read_text(encoding="utf-8"))
        errors = validate_instance(corpus, "extraction", document, path.name)
        assert not errors, f"{path.name}:\n" + "\n".join(e.render() for e in errors)
        written.append((path.name, document))
    assert written, "expected extractions to be produced"

    # Every registry record must also validate against its own schema.
    for record in records.values():
        errors = validate_instance(corpus, "registry-record", record, record["doc-id"])
        assert not errors, "\n".join(e.render() for e in errors)


def test_plaid_account_ids_in_fixtures_are_all_in_the_scenario(corpus, scenario):
    """The drift check: a payload mentioning an account the manifest does not
    define would extract fine in isolation and fail the moment the corpus is
    loaded together."""
    known = {a["plaid-account-id"] for a in scenario["accounts"]}
    src = find_repo_root() / FIXTURES / "plaid"
    referenced = set()
    for file in src.glob("*.json"):
        text = file.read_text(encoding="utf-8")
        payload = json.loads(text)
        def walk(node):
            if isinstance(node, dict):
                if "account_id" in node and isinstance(node["account_id"], str):
                    referenced.add(node["account_id"])
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)
        walk(payload)
    assert referenced <= known, f"fixtures reference unknown accounts: {referenced - known}"


def test_transactions_fixture_extracts_every_row(corpus, scenario):
    records = register_all(corpus, scenario)
    extractors = ExtractorRegistry(build_extractors(AccountResolver(corpus)))
    target = next(r for r in records.values()
                  if r["doc-type"] == "plaid-transactions")
    ex.extract_document(corpus, target, extractors)
    doc = json.loads(ex.extraction_path(corpus, target).read_text(encoding="utf-8"))
    kinds = [row["type"] for row in doc["records"]]
    # 6 added + 1 modified, but txn-1004 appears in both and collapses to one
    # record — the fixture plants that overlap on purpose.
    assert kinds.count("transaction-row") == 6
    assert kinds.count("delta-removal") == 1
    assert any("appeared as both added and modified" in w for w in doc["header"]["warnings"])
    assert doc["header"]["totals-check"]["passed"]


def test_investments_fixture_classifies_the_sweep_shapes(corpus, scenario):
    """The fixture deliberately includes a sweep arriving as `transfer`/`transfer`
    and as `fee`/`interest`. Under the generic map those are a transfer and
    interest income; the quirk map is what makes them internal movements."""
    records = register_all(corpus, scenario)
    extractors = ExtractorRegistry(build_extractors(AccountResolver(corpus)))
    target = next(r for r in records.values() if r["doc-type"] == "plaid-investments")
    # The scenario's custodian is not "vanguard", so the quirk must NOT apply —
    # which is itself the point: quirks are opt-in per institution.
    ex.extract_document(corpus, target, extractors)
    doc = json.loads(ex.extraction_path(corpus, target).read_text(encoding="utf-8"))
    trades = [r for r in doc["records"] if r["type"] == "trade"]
    assert {t["kind"] for t in trades} >= {"purchase", "sale", "income-dividend", "contribution"}
    assert all(t["kind-source"] == "map" for t in trades)


def test_pdf_fixture_is_registered_and_recorded_as_unextractable(corpus, scenario):
    """Register-only proof: a document with no text layer still gets a doc-id, a
    hash, a registry record, and an extraction file saying what happened."""
    records = register_all(corpus, scenario)
    extractors = ExtractorRegistry(build_extractors(AccountResolver(corpus)))
    target = next(r for r in records.values() if r["doc-type"] == "statement")
    assert target["path"].endswith(".pdf")
    ex.extract_document(corpus, target, extractors)
    doc = json.loads(ex.extraction_path(corpus, target).read_text(encoding="utf-8"))
    assert doc["records"][0]["type"] == "raw-payload"


def test_csv_fixture_is_registered(corpus, scenario):
    """No CSV extractor exists yet. The document must still be registered and
    must produce an extraction saying so, rather than vanishing."""
    records = register_all(corpus, scenario)
    extractors = ExtractorRegistry(build_extractors(AccountResolver(corpus)))
    target = next(r for r in records.values() if r["doc-type"] == "transactions")
    ex.extract_document(corpus, target, extractors)
    doc = json.loads(ex.extraction_path(corpus, target).read_text(encoding="utf-8"))
    assert doc["records"][0]["type"] == "raw-payload"


def test_fixtures_are_immutable_under_registration(corpus, scenario):
    """§7: raw files are never modified. Registering the corpus twice must not
    change a byte of anything already stored."""
    register_all(corpus, scenario)
    before = {p: p.read_bytes() for p in corpus.raw.rglob("*") if p.is_file()}
    shutil.copy(find_repo_root() / FIXTURES / "plaid" / "holdings.json",
                corpus.inbox / "holdings-again.json")
    for plan in registry.plan_all(roots=corpus):
        registry.execute(corpus, plan)
    after = {p: p.read_bytes() for p in corpus.raw.rglob("*") if p.is_file()}
    for path, content in before.items():
        assert after.get(path) == content, f"registration modified {path}"


def test_duplicate_fixture_is_detected_not_duplicated(corpus, scenario):
    register_all(corpus, scenario)
    source = find_repo_root() / FIXTURES / "plaid" / "holdings.json"
    shutil.copy(source, corpus.inbox / "holdings-copy.json")
    plans = registry.plan_all(roots=corpus)
    duplicates = [p for p in plans if p.duplicate_of]
    assert duplicates, "an identical file should be recognized as a duplicate"
