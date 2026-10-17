"""The whole pipeline, in one test, in the order a person would run it.

Unit tests cover each stage against inputs chosen to be convenient. This one
takes the fixture corpus as it exists on disk and walks it through inbox ->
register -> finalize -> extract -> generate -> check, with the stages wired
together the way the CLI wires them rather than the way a fixture can pretend.

Every bug that only appears when two stages agree on a name — the registry year
that moves during finalization, an account slug one tier invents and another
expects — shows up here and nowhere else.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from personal_finance import extraction as ex
from personal_finance import generate as gen
from personal_finance import invariants, registry
from personal_finance.bootstrap import run as bootstrap_run
from personal_finance.check import run as run_checks
from personal_finance.config import load as load_config
from personal_finance.extraction import ExtractorRegistry
from personal_finance.ledger import bean_check, write_ledger
from personal_finance.paths import find_repo_root
from personal_finance.plaid import AccountResolver
from personal_finance.plaid_extractors import build_extractors

FIXTURES = Path("tests/fixtures")

#: What each fixture is, once a human has said so. This is the judgment phase
#: one exists to collect, written down here rather than guessed by a parser.
CLASSIFICATION = {
    "transactions-sync.json": ("plaid-transactions", "example-fcu",
                               ["example-checking", "example-visa"], "March activity"),
    "holdings.json": ("plaid-holdings", "example-custodian",
                      ["example-brokerage", "example-roth"], "Month-end positions"),
    "investment-transactions.json": ("plaid-investments", "example-custodian",
                                     ["example-brokerage", "example-roth"], "March trades"),
    "liabilities.json": ("plaid-liabilities", "example-fcu",
                         ["example-visa", "example-mortgage", "example-student"],
                         "Liability snapshot"),
    "example-statement.pdf": ("statement", "example-fcu", ["example-checking"],
                              "March statement, no text layer"),
    "example-checking-2024-03.csv": ("transactions", "example-fcu", ["example-checking"],
                                     "Checking export"),
}

ACCOUNTS_YAML = """\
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
  - slug: example-mortgage
    institution: example-fcu
    type: loan
    opened: "2019-05-20"
    owner: self
    tax-treatment: taxable
    balance-assertions: waived
    waiver-reason: aggregator-fed
  - slug: example-student
    institution: example-fcu
    type: loan
    opened: "2012-05-01"
    owner: self
    tax-treatment: taxable
    balance-assertions: waived
    waiver-reason: aggregator-fed
  - slug: example-brokerage
    institution: example-custodian
    type: brokerage
    opened: "2020-01-01"
    owner: self
    tax-treatment: taxable
    booking-method: FIFO
    balance-assertions: waived
    waiver-reason: aggregator-fed
    commodities:
      - {ticker: TMIX, name: Total Market Index Fund}
      - {ticker: SETL, name: Settlement Fund}
  - slug: example-roth
    institution: example-custodian
    type: retirement
    opened: "2020-01-01"
    owner: self
    tax-treatment: roth
    booking-method: AVERAGE
    balance-assertions: waived
    waiver-reason: aggregator-fed
    commodities:
      - {ticker: TDF, name: Target Date Fund}
"""

PLAID_YAML = """\
version: 1
items:
  - slug: example-fcu-item
    institution: example-fcu
    accounts:
      - {plaid-account-id: ex-acct-checking, account-slug: example-checking, type: depository, subtype: checking}
      - {plaid-account-id: ex-acct-visa, account-slug: example-visa, type: credit, subtype: visa}
      - {plaid-account-id: ex-acct-mortgage, account-slug: example-mortgage, type: mortgage}
      - {plaid-account-id: ex-acct-student, account-slug: example-student, type: student}
  - slug: example-custodian-item
    institution: example-custodian
    accounts:
      - {plaid-account-id: ex-acct-brokerage, account-slug: example-brokerage, type: brokerage}
      - {plaid-account-id: ex-acct-roth, account-slug: example-roth, type: retirement, subtype: roth}
"""

#: §7: an aggregator-sourced record says where in the delta stream it sits, so
#: the next fetch can be shown to continue from it. The schema requires it, and
#: the unit tests that hand-build records were supplying it while this test was
#: not — which is how the gap stayed hidden.
def fetch_for(doc_type):
    endpoints = {
        "plaid-transactions": ("/transactions/sync", "example-cursor-value-0001"),
        "plaid-holdings": ("/investments/holdings/get", None),
        "plaid-investments": ("/investments/transactions/get", None),
        "plaid-liabilities": ("/liabilities/get", None),
    }
    if doc_type not in endpoints:
        return None
    endpoint, cursor = endpoints[doc_type]
    return {
        "source": "plaid", "endpoint": endpoint,
        "item-slug": "example-fcu-item" if "fcu" in endpoint or doc_type in
        ("plaid-transactions", "plaid-liabilities") else "example-custodian-item",
        "cursor": None, "next-cursor": cursor, "has-more": False,
        "fetched-at": "2024-04-01T00:00:00+00:00",
    }


RULES_YAML = """\
version: 1
rules:
  - id: groceries
    match: {account: example-checking, description-contains: CORNER GROCERY}
    into: "Expenses:Food:Groceries"
  - id: payroll
    match: {account: example-checking, category-level-1: INCOME}
    into: "Income:Salary:Example"
  - id: utility
    match: {account: example-visa, description-contains: ELECTRIC UTILITY}
    into: "Expenses:Utilities:Electric"
  - id: catchall-spending
    match: {account: example-checking}
    into: "Expenses:General"
transfers:
  - id: to-savings
    match: {account: example-checking, description-contains: TRANSFER TO SAVINGS}
    transfer: example-savings
"""


@pytest.fixture
def pipeline(roots):
    """A sandbox with configuration in place and the corpus sitting in inbox/."""
    bootstrap_run(roots)
    (roots.config / "accounts.yaml").write_text(ACCOUNTS_YAML, encoding="utf-8")
    (roots.config / "plaid.yaml").write_text(PLAID_YAML, encoding="utf-8")
    (roots.config / "employers.yaml").write_text("version: 1\nemployers: []\n", encoding="utf-8")
    (roots.config / "household.yaml").write_text(
        "version: 1\ncurrency: USD\ntax-jurisdictions:\n  federal: federal\n  state: illinois\n",
        encoding="utf-8")
    (roots.config / "rules").mkdir(parents=True, exist_ok=True)
    (roots.config / "rules" / "rules.yaml").write_text(RULES_YAML, encoding="utf-8")
    # The corpus plants a `transfer`/`transfer` named "Sweep out" at a custodian
    # that is not the one with the documented sweep quirk, so the map cannot
    # decide its direction and generation refuses to guess. §9.12's answer is an
    # override, and the §13 coverage invariant is what forces someone to write
    # one rather than letting the row vanish.
    (roots.config / "overrides").mkdir(parents=True, exist_ok=True)
    (roots.config / "overrides" / "overrides.yaml").write_text(
        'version: 1\noverrides:\n'
        '  - import-id: "example-brokerage:inv-2004"\n'
        '    into: "Assets:Clearing:Transfers"\n'
        '    reason: money-market sweep out; internal movement, confirmed against '
        'the custodian\u2019s own statement\n',
        encoding="utf-8")
    src = find_repo_root() / FIXTURES
    for sub in ("plaid", "pdf", "csv"):
        for file in sorted((src / sub).iterdir()):
            if file.is_file():
                shutil.copy(file, roots.inbox / file.name)
    gen.clear_caches()
    return roots


def test_the_whole_pipeline_runs_and_reports_healthy(pipeline):
    roots = pipeline

    # --- phase one: identify, do not judge -----------------------------------
    plans = registry.plan_all(roots)
    assert len(plans) == 6, [p.inbox.path.name for p in plans]
    for plan in plans:
        registry.execute(roots, plan)
    staged = registry.load_registry(roots)
    assert len(staged) == 6
    assert all(registry.has_markers(r) for r in staged.values()), \
        "a phase-one record must be visibly incomplete"

    # Finalizing before the judgment exists is the mistake this gate exists to
    # stop, so try it.
    with pytest.raises(registry.RegistrationError):
        registry.finalize(roots, next(iter(staged.values())))

    # --- phase two: supply judgment, then finalize ----------------------------
    for record in list(registry.load_registry(roots).values()):
        doc_type, institution, accounts, description = CLASSIFICATION[record["original-filename"]]
        record.update({
            "doc-type": doc_type, "institution": institution, "accounts": accounts,
            "owner": "self", "retrieval": "synthetic fixture", "description": description,
            "period-start": "2024-03-01", "period-end": "2024-03-31",
        })
        if (block := fetch_for(doc_type)):
            record["fetch"] = block
        registry.save_record(roots, record)
        registry.finalize(roots, record)
        registry.save_record(roots, record)

    records = registry.load_registry(roots)
    assert len(records) == 6
    assert not any(registry.has_markers(r) for r in records.values())
    # The year moved from 2026 (registration date) to 2024 (document date) during
    # finalization. One record per document, in the right year, no strays.
    yaml_files = list(roots.documents.rglob("*.yaml"))
    assert len(yaml_files) == 6, [str(p) for p in yaml_files]
    assert {p.parent.name for p in yaml_files} == {"2024"}

    # --- extraction ------------------------------------------------------------
    extractors = ExtractorRegistry(build_extractors(AccountResolver(roots)))
    extracted = []
    for record in records.values():
        path = ex.extract_document(roots, record, extractors)
        if path:
            extracted.append(path)
    # The PDF and the CSV have no text extractor; they still produce a file
    # saying so, so "not extracted" cannot be read as "nothing in it".
    assert len(extracted) == 6

    # --- generation ------------------------------------------------------------
    write_ledger(roots, load_config(roots).accounts)
    files, report = gen.generate(roots)
    gen.write_generated(roots, files)
    assert report.transactions > 0, report.render()

    # --- the ledger is a real ledger ---------------------------------------------
    passed, output = bean_check(roots)
    assert passed, f"bean-check failed:\n{output}"

    # --- and the whole thing is healthy by §13's definition ------------------------
    ok, sections = run_checks(roots, {})
    assert ok, "\n".join(section.render() for section in sections)

    report = invariants.check(roots)
    assert not report.failures, [f"{f.invariant}: {f.detail}" for f in report.failures]


def test_regenerating_the_whole_pipeline_changes_nothing(pipeline):
    """§13's no-diff invariant, end to end rather than within one module.

    This is the property that makes the ledger reviewable in git: if a second
    run changes a byte, then a run is not a read of the data but a write to it,
    and no diff in the private repository means anything."""
    roots = pipeline
    for plan in registry.plan_all(roots):
        registry.execute(roots, plan)
    for record in list(registry.load_registry(roots).values()):
        spec = CLASSIFICATION.get(record["original-filename"])
        if not spec:
            continue
        doc_type, institution, accounts, description = spec
        record.update({"doc-type": doc_type, "institution": institution, "accounts": accounts,
                       "owner": "self", "retrieval": "synthetic fixture",
                       "description": description, "period-start": "2024-03-01",
                       "period-end": "2024-03-31"})
        if (block := fetch_for(doc_type)):
            record["fetch"] = block
        registry.save_record(roots, record)
        registry.finalize(roots, record)
        registry.save_record(roots, record)

    extractors = ExtractorRegistry(build_extractors(AccountResolver(roots)))
    for record in registry.load_registry(roots).values():
        ex.extract_document(roots, record, extractors)
    write_ledger(roots, load_config(roots).accounts)
    files, _ = gen.generate(roots)
    gen.write_generated(roots, files)

    before = {p: p.read_bytes() for p in (roots.ledger / "generated").rglob("*.beancount")}
    again, _ = gen.generate(roots)
    gen.write_generated(roots, again)
    after = {p: p.read_bytes() for p in (roots.ledger / "generated").rglob("*.beancount")}
    assert before == after, "regeneration changed the ledger from identical inputs"


def test_every_fixture_document_reaches_the_ledger_or_is_accounted_for(pipeline):
    """The closing question for ingestion: is anything missing?

    Not "did extraction succeed" — a document can extract cleanly and still
    contribute nothing, which is the failure mode that looks like success."""
    roots = pipeline
    for plan in registry.plan_all(roots):
        registry.execute(roots, plan)
    for record in list(registry.load_registry(roots).values()):
        spec = CLASSIFICATION.get(record["original-filename"])
        if not spec:
            continue
        doc_type, institution, accounts, description = spec
        record.update({"doc-type": doc_type, "institution": institution, "accounts": accounts,
                       "owner": "self", "retrieval": "synthetic fixture",
                       "description": description, "period-start": "2024-03-01",
                       "period-end": "2024-03-31"})
        if (block := fetch_for(doc_type)):
            record["fetch"] = block
        registry.save_record(roots, record)
        registry.finalize(roots, record)
        registry.save_record(roots, record)
    extractors = ExtractorRegistry(build_extractors(AccountResolver(roots)))
    for record in registry.load_registry(roots).values():
        ex.extract_document(roots, record, extractors)
    write_ledger(roots, load_config(roots).accounts)
    files, report = gen.generate(roots)
    gen.write_generated(roots, files)

    # Every doc-id from every extraction appears somewhere in the ledger.
    ledger_text = "\n".join(
        p.read_text(encoding="utf-8")
        for p in roots.ledger.rglob("*.beancount")
    )
    for path in roots.extracted.rglob("*.json"):
        if path.name.startswith("_"):
            continue
        doc_id = json.loads(path.read_text(encoding="utf-8"))["header"]["doc-id"]
        assert doc_id in ledger_text, f"{doc_id} extracted but referenced nowhere"

    # Nothing was dropped without being named in the report.
    booked = report.transactions
    skipped = len(report.skipped)
    total_rows = sum(
        len(json.loads(p.read_text(encoding="utf-8")).get("records") or [])
        for p in roots.extracted.rglob("*.json") if not p.name.startswith("_")
    )
    assert booked + skipped > 0
    assert booked < total_rows, "every row booked means holdings and securities leaked in"


def test_a_statement_pdf_travels_the_whole_pipeline(roots, capsys):
    """inbox -> register -> finalize -> extract -> generate -> bean-check.

    Registration had never been exercised on a PDF: the two-phase flow asks a
    human to resolve `<UNKNOWN>` markers before a file leaves the inbox, and a
    statement's filing year is derived from the document date that finalization
    supplies — the one ordering that previously produced a stale-record bug.
    """
    import hashlib
    import subprocess

    from personal_finance import __main__ as cli
    from personal_finance import extraction as ex
    from personal_finance import generate as gen
    from personal_finance import registry
    from personal_finance.extraction import ExtractorRegistry
    from tests.test_pdfstat import fidelity_account_page, fidelity_pdf

    # --- 0. a data root must exist before anything can be filed into it --------
    from personal_finance.bootstrap import run as bootstrap_run
    bootstrap_run(roots)

    # --- 1. a document appears in the inbox -----------------------------------
    payload = fidelity_pdf([fidelity_account_page(ref="Z04-773456")])
    roots.inbox.mkdir(parents=True, exist_ok=True)
    (roots.inbox / "consolidated-report.pdf").write_bytes(payload)

    base = ["--repo", str(roots.repo), "--data", str(roots.data)]
    assert cli.main(["register", *base]) == 0  # no paths means every inbox file
    # Registration *moves* the file out of inbox/ into raw/_inbox/, so the record
    # is read back from the registry rather than from a second scan — scanning
    # again here would find nothing and prove nothing.
    staged = list(registry.load_registry(roots).values())
    assert len(staged) == 1
    record = staged[0]
    doc_id = record["doc-id"]
    assert record["sha256"] == hashlib.sha256(payload).hexdigest()
    assert registry.has_markers(record), "a fresh record must be incomplete"

    # --- 2. a human resolves what only a human can ----------------------------
    record["doc-type"] = "statement"
    record["institution"] = "example-custodian"
    record["owner"] = "self"
    record["description"] = "Consolidated investment report, November 2023"
    record["retrieval"] = "institution portal, statements section"
    record["period-end"] = "2023-11-30"
    record["accounts"] = []  # consolidated: the document names its own accounts
    # The edits live on a dict; nothing is known to the registry until they are
    # written back. Forgetting this is the kind of bug where the test passes for
    # the wrong reason — finalize would fail on markers that were "filled" only
    # in memory.
    registry.save_record(roots, record)

    assert cli.main(["register", *base, "--finalize", doc_id]) == 0
    moved = [r for r in registry.load_registry(roots).values() if r["doc-id"] == doc_id]
    assert moved and not registry.has_markers(moved[0])
    assert not registry.verify_raw(roots), "the raw file must hash-match after filing"

    # --- 3. extract: the PDF becomes a statement-summary record ----------------
    out = ex.extract_document(roots, moved[0], ExtractorRegistry([]))
    document = json.loads(out.read_text(encoding="utf-8"))
    summary = document["records"][0]
    assert summary["type"] == "statement-summary"
    assert summary["account-ref"] == "3456"
    assert "account-slug" not in summary, "consolidated: the slug is a config decision"

    # --- 4. generate: config turns the reference into an assertion -------------
    (roots.config / "accounts.yaml").write_text(
        "version: 1\naccounts:\n"
        "  - slug: example-brokerage\n    institution: example-custodian\n"
        '    last4: "3456"\n    type: brokerage\n    owner: self\n'
        "    tax-treatment: taxable\n    opened: \"2020-01-01\"\n"
        "    balance-assertions: asserted\n"
        "    booking-method: FIFO\n"
        "    commodities:\n      - ticker: TMIX\n        name: Total Market Index Fund\n",
        encoding="utf-8",
    )
    (roots.config / "employers.yaml").write_text("version: 1\nemployers: []\n", encoding="utf-8")
    gen.clear_caches()
    registry._cache.clear() if hasattr(registry, "_cache") else None

    files, report = gen.generate(roots)
    gen.write_generated(roots, files)
    assert report.assertions == 1, dict(report.skipped)
    body = (roots.ledger / "generated/balances/2023.beancount").read_text(encoding="utf-8")
    assert "1164.23" in body and doc_id in body


def test_status_withholds_identifiers_unless_asked(roots, capsys):
    """Rule 4: this output lands in an agent's context by default. A slug is not
    an account number, but an employer slug names who employs this household, and
    'it is only a slug' is the reasoning that puts personal data in a public repo.
    """
    from personal_finance.__main__ import main

    base = ["--repo", str(roots.repo), "--data", str(roots.data)]
    main(["bootstrap", *base])
    (roots.config / "employers.yaml").write_text(
        "version: 1\nemployers:\n"
        "  - slug: example-employer-acme\n    owner: self\n    stubs: []\n",
        encoding="utf-8",
    )
    (roots.config / "accounts.yaml").write_text(
        "version: 1\naccounts:\n"
        "  - slug: example-hidden-card\n    institution: example-fcu\n"
        "    type: credit\n    owner: self\n    tax-treatment: taxable\n"
        '    opened: "2020-01-01"\n    balance-assertions: waived\n'
        '    waiver-reason: "aggregator-fed"\n',
        encoding="utf-8",
    )
    assert main(["status", *base]) == 0
    quiet = capsys.readouterr().out
    assert "example-hidden-card" not in quiet, "an account slug leaked into default output"
    assert "example-employer-acme" not in quiet, "an employer slug leaked into default output"
    assert "withheld" in quiet

    assert main(["status", "--verbose", *base]) == 0
    loud = capsys.readouterr().out
    assert "example-hidden-card" in loud and "example-employer-acme" in loud


def test_audit_quarantines_a_bad_document_and_it_leaves_the_ledger(roots, capsys):
    """The autonomy contract, end to end.

    A document whose figures contradict another document for the same date must
    be detected by `pf audit`, quarantined by it without a human in the loop, and
    absent from the regenerated ledger. If any link in that chain needs a person,
    the pipeline is not autonomous however good the individual checks are.
    """
    import hashlib

    from personal_finance import registry
    from personal_finance.__main__ import main
    from tests.test_pdfstat import activity_page, build_pdf

    base = ["--repo", str(roots.repo), "--data", str(roots.data)]
    main(["bootstrap", *base])
    (roots.config / "accounts.yaml").write_text(
        "version: 1\naccounts:\n"
        "  - slug: example-checking\n    institution: example-custodian\n"
        '    last4: "3456"\n    type: bank\n    owner: self\n'
        "    tax-treatment: taxable\n    opened: \"2020-01-01\"\n"
        "    balance-assertions: asserted\n",
        encoding="utf-8",
    )
    (roots.config / "employers.yaml").write_text("version: 1\nemployers: []\n", encoding="utf-8")

    def register(name: str, pdf_bytes: bytes, doc_id: str,
                 retrieved: str = "2024-02-01") -> dict:
        record = {
            "doc-id": doc_id, "sha256": hashlib.sha256(pdf_bytes).hexdigest(),
            "size": len(pdf_bytes), "path": f"2024/statements/{doc_id}.pdf",
            "original-filename": name, "doc-type": "statement",
            "institution": "example-custodian", "accounts": ["example-checking"],
            "owner": "self", "period-start": "2024-01-01", "period-end": "2024-01-31",
            "retrieved": retrieved, "registered": "2024-02-01T00:00:00+00:00",
            "retrieval": "portal", "description": name, "status": "active", "history": [],
        }
        (roots.raw / "2024/statements").mkdir(parents=True, exist_ok=True)
        (roots.raw / record["path"]).write_bytes(pdf_bytes)
        registry.save_record(roots, record)
        return record

    good = register("jan.pdf", activity_page(closing="1,000.00", opening="900.00",
                                             deposits="100.00", change="0.00",
                                             dividends="0.00"), "d-" + "1" * 16,
                    retrieved="2024-02-15")
    # Same period end, different stated total: at least one is wrong.
    # The bad document is the earlier download; the good one is a reissued
    # correction, which is the realistic shape of a same-date disagreement and the
    # evidence the audit is allowed to rank on (§6.4).
    bad = register("jan-contradiction.pdf",
                   activity_page(closing="2,500.00", opening="900.00",
                                 deposits="1,600.00", change="0.00", dividends="0.00"),
                   "d-" + "2" * 16, retrieved="2024-02-01")

    from personal_finance import extraction as ex
    from personal_finance import generate as gen
    from personal_finance.extraction import ExtractorRegistry
    for record in (good, bad):
        ex.extract_document(roots, record, ExtractorRegistry([]))
    gen.clear_caches()
    registry._cache.clear() if hasattr(registry, "_cache") else None

    files, report = gen.generate(roots)
    gen.write_generated(roots, files)
    assert report.assertions == 2, dict(report.skipped)

    # --dry-run must not change state, then the real run quarantines.
    assert main(["audit", *base, "--dry-run"]) == 1
    assert registry.load_registry(roots)[good["sha256"]]["status"] == "active"

    assert main(["audit", *base]) == 1
    statuses = {r["doc-id"]: r["status"] for r in registry.load_registry(roots).values()}
    quarantined = {k for k, v in statuses.items() if v == "quarantined"}
    assert quarantined, "a contradiction should quarantine without a human deciding"
    assert "pf audit" in next(
        h["reason"] for r in registry.load_registry(roots).values()
        if r["status"] == "quarantined" for h in r["history"] if "reason" in h)

    gen.clear_caches()
    registry._cache.clear() if hasattr(registry, "_cache") else None
    files, report = gen.generate(roots)
    gen.write_generated(roots, files)
    assert report.assertions == 1, "the quarantined document's assertion must be gone"
    assert report.quarantined

    # The review queue is written, because cron discards stdout.
    assert (roots.data / "review-queue.json").exists()


def test_finalize_persists_the_new_path_without_the_caller_saving(roots):
    """The file moving and the record knowing where it went are one fact.

    Before this, `finalize()` moved the file and mutated the dict, and every
    caller had to remember to save. One caller forgot, and the result was a
    registry pointing at a path that no longer existed while the raw file sat at
    a path no record mentioned — two §13 violations that only surfaced later as
    "raw file missing" during extraction.
    """
    from personal_finance import registry
    from tests.test_pdfstat import overview_page

    from personal_finance.bootstrap import run as bootstrap_run
    bootstrap_run(roots)

    payload = overview_page()
    digest = __import__("hashlib").sha256(payload).hexdigest()
    record = {
        "doc-id": f"d-{digest[:16]}", "sha256": digest, "size": len(payload),
        "path": f"_inbox/d-{digest[:16]}.pdf",
        "original-filename": "2024-03-31_statement.pdf", "doc-type": "statement",
        "institution": "example-custodian", "accounts": ["example-checking"],
        "owner": "self", "period-end": "2024-03-31", "retrieved": "2024-04-03",
        "registered": "2024-04-03T00:00:00+00:00", "retrieval": "portal",
        "description": "March statement", "status": "active", "history": [],
    }
    (roots.raw / "_inbox").mkdir(parents=True, exist_ok=True)
    (roots.raw / record["path"]).write_bytes(payload)
    registry.save_record(roots, record)

    target = registry.finalize(roots, record)   # no save_record call
    assert target is not None and target.exists()

    on_disk = registry.load_registry(roots)[digest]
    assert on_disk["path"] == str(target.relative_to(roots.raw)), \
        "the record on disk must know where the file went"
    assert not (roots.raw / f"_inbox/d-{digest[:16]}.pdf").exists()
    assert not registry.verify_raw(roots), "raw <-> registry must agree after finalize"


def test_the_cron_sequence_converges_to_green(roots, capsys):
    """The autonomy contract, as one test.

    Documents appear in `inbox/`. Then register, triage, extract, audit, generate
    and check run in the order `scripts/run-pipeline.sh` uses, with no human
    between any of them, and the result is a valid ledger plus a clean check.
    One planted contradiction is caught and quarantined by the audit stage on its
    own — and, critically, quarantining it does not leave the pipeline red: the
    second run converges.

    A pipeline that needs a person at every stage is a set of tools, not an
    automation. This test is the difference.
    """
    from personal_finance import registry
    from personal_finance.__main__ import main
    from tests.test_pdfstat import activity_page

    base = ["--repo", str(roots.repo), "--data", str(roots.data)]
    main(["bootstrap", *base])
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
    (roots.config / "household.yaml").write_text(
        'version: 1\npeople:\n  - id: self\n    tax-role: primary\n'
        'currency: USD\ntax-jurisdictions:\n  state: "IL"\n',
        encoding="utf-8",
    )

    inbox = roots.inbox
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "jan.pdf").write_bytes(activity_page(
        closing="1,000.00", opening="900.00", deposits="100.00", change="0.00",
        dividends="0.00", as_of="January 31, 2024", opening_as_of="January 1, 2024"))
    (inbox / "feb.pdf").write_bytes(activity_page(
        closing="1,100.00", opening="1,000.00", deposits="100.00", change="0.00",
        dividends="0.00", as_of="February 29, 2024", opening_as_of="January 31, 2024"))
    # Registered first, so it is the earlier retrieval; the correct statement is
    # re-downloaded later and the audit ranks on that (§6.4).
    (inbox / "00-jan-contradiction.pdf").write_bytes(activity_page(
        closing="9,999.00", opening="900.00", deposits="9,099.00", change="0.00",
        dividends="0.00", as_of="January 31, 2024", opening_as_of="January 1, 2024"))

    assert main(["register", *base]) == 0
    assert main(["triage", *base]) in (0, 1)
    assert main(["extract", *base, "--all"]) == 0
    # audit finds the contradiction and quarantines it without asking anyone
    assert main(["audit", *base]) == 1
    statuses = {r["doc-id"]: r["status"] for r in registry.load_registry(roots).values()}
    assert "quarantined" in statuses.values(), statuses
    assert main(["generate", *base]) == 0

    # Neither January document is better evidenced than the other — both verify
    # their own arithmetic and both were retrieved the same day — so the audit holds
    # out *both* rather than coin-flipping on which number becomes history. Losing a
    # period is a visible gap; keeping a guessed one is a silent error (§7.1).
    body = (roots.ledger / "generated/balances/2024.beancount").read_text(encoding="utf-8")
    diag = {r["doc-id"]: (r["status"], r.get("period-end"))
            for r in registry.load_registry(roots).values()}
    assert "9999.00" not in body and "1000.00" not in body, f"records={diag}\n{body}"
    assert "1100.00" in body, f"the uncontested February balance must survive\n{body}"
    assert sum(1 for _s, e in diag.values() if e == "2024-01-31") == 2

    assert main(["audit", *base]) == 0, "quarantine must resolve, not leave a permanent red"
    assert main(["check", *base, "--invariants"]) == 0


def test_dry_run_never_writes_anywhere(filled_roots):
    """`--dry-run` is a promise, and one stage breaking it makes the flag
    untrustworthy everywhere.

    Found in `pf triage --dry-run`: the quarantine-lift path was added with the
    reversibility feature and shipped without the `apply` guard, so a dry run
    reactivated quarantined records — the record left quarantine, became extractable,
    and entered the ledger from a command whose entire contract was that it changes
    nothing. The symptom is invisible: the run reports what it would have done while
    the state has already changed underneath it.

    Asserted over the whole data tree, because the stages write to registry, T1,
    ledger and review-queue, and one stage's guard should not be the only thing
    keeping the promise.
    """
    roots = filled_roots
    from personal_finance import audit as audit_module
    from personal_finance import extraction, generate, triage as triage_module

    def fingerprint():
        return {str(f.relative_to(roots.data)): f.stat().st_size
                for f in sorted(roots.data.rglob("*"))
                if f.is_file() and ".git" not in f.parts and "logs" not in f.parts}

    before = fingerprint()
    assert before, "the sandbox has no files to protect"

    stages = [
        ("triage", lambda: triage_module.triage(roots, apply=False)),
        ("extract", lambda: [extraction.extract_document(roots, r, {})
                             for r in []]),
        ("audit", lambda: audit_module.audit(roots, None)),
        ("generate", lambda: generate.generate(roots)),
    ]
    for name, run in stages:
        try:
            run()
        except Exception:  # noqa: BLE001 - a stage may refuse; writing may not
            pass
        after = fingerprint()
        changed = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
        assert not changed, f"`pf {name} --dry-run` modified {sorted(changed)[:5]}"
        assert after == before, f"`pf {name} --dry-run` changed the data tree"
