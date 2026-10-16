# personal-finance

The software and specification for one household's complete financial record:
bank, credit, brokerage, and retirement accounts, payroll detail, and the
historical tax record.

**This repository holds the code and the design. It does not hold the data.**
Everything here is written to be useful to someone who has none of the
household's financial information. If you are reading this on a machine that
does not have the data, every document in this repository should still make
sense, and the tests should still pass.

## Status

The specification is complete, and the repository carries the scaffold it
describes: schemas, controlled vocabularies, the tooling package, tests, and a
reusable setup skill.

**No data has been ingested into this repository's `data/`.** The ledger is an
empty, valid skeleton and the registry is empty. That is deliberate: the pipeline
was built and validated against synthetic fixtures and against a read-only review
of a predecessor corpus, not by running production ingestion from a development
session.

What is implemented and tested:

- two-phase registration (§6.2), auto-triage of derivable fields, and extraction
- statement-PDF parsing with per-document arithmetic self-verification, plus a
  cross-document balance chain
- the audit stage, including the optional sampled semantic tier
- ledger generation with provenance on every posting, and the §13 invariant set
- `scripts/run-pipeline.sh`, the unattended entrypoint

What is not:

- **fetching.** Documents must arrive in `inbox/` by some other means. The Plaid
  link is built and its extractors tested against recorded fixtures, but the
  credentials are not issued.
- **tax-form extraction.** Forms are recognized and refused with a clear reason
  rather than mis-parsed; 1099-B is the only source of tax lots.
- **transaction-level ingestion.** Statements carry balances; the ledger needs
  postings underneath them, which is the migration's next phase.

See [Setting up](#setting-up) to create the data layer for a household and
[Running it](#running-it) for the pipeline, or
[Status](#status-1) below for the exact inventory.

## The privacy model

The whole design rests on one split:

> **Code is public; data is private.**

The software, documentation, schemas, reference material, and tests are
published. The household's financial data lives in `data/`, which this
repository ignores entirely and which is its own separate **private** git
repository nested in the working tree. The private repository never has a
remote on any third-party hosting service.

This is not just a matter of not committing spreadsheets. The public repository
must contain nothing from which the household's data could be reconstructed:
no account numbers, no employer or payee names, no categorization rules, no
household dates, no amounts — not in code, comments, tests, commit messages,
or example output. Test fixtures are synthetic and are never made by redacting
real documents, because redaction is error-prone.

Parsing logic for a particular institution's *file format* is fine here: a
format is not personal data. The mapping from that institution to this
household's specific accounts is not, and lives in private configuration.

The full rules are in `DATA_ARCHITECTURE.md` §5.

## How the data is organized

Data moves in one direction through tiers, and each tier is authoritative for
exactly one kind of question:

| Tier | Holds | Authoritative for |
|---|---|---|
| **T0 Raw** | Statements, exports, pay stubs, tax forms, filed returns, IRS transcripts — exactly as received | What the institutions provided |
| **R Registry** | One record per raw file: hash, provenance, location, description | Which source documents exist, and where |
| **T1 Extracted** | Faithful machine-readable transcription of each document, no judgment applied | What each document says |
| **C Configuration** | Human judgment: accounts, household facts, categorization rules, overrides | Decisions and classifications |
| **T2-L Ledger** | Beancount double-entry ledger | What happened |
| **T2-T Tax record** | Filed returns (with amendment chains) and IRS transcripts | What was reported; what the IRS has on record |
| **T3 Derived** | Computed tables for analysis and visualization | Nothing — always recomputable |

A few properties matter more than the rest:

**Raw data is immutable.** Files are never edited or deleted. Everything above
them can be rebuilt from raw plus configuration.

**Every fact is traceable.** Any number can be followed
ledger entry → `source-doc` → registry record → raw file. A number without
provenance is treated as a defect, not as a minor gap.

**Judgment and transcription are kept apart.** Extraction transcribes what a
document says; configuration decides what it means. That separation is what
makes it possible to verify ingestion against an institution's own numbers
independently of any accounting decision.

**There are three views of the truth and they are never merged.** The ledger
records what *happened*, filed returns record what was *reported*, transcripts
record what the IRS has *on record*. They are expected to differ in explainable
ways, and those differences are themselves information. Any answer about taxes
should say which view it comes from.

**Gaps are explicit.** Missing data is recorded as a gap and affected entries
carry a fidelity level (`itemized`, `net-only`, `synthetic`, `estimated`,
`manual`). Nothing is quietly estimated.

**Text is authoritative; databases are derived.** Everything authoritative is
diffable text — Beancount, YAML, JSON. Analytical databases and columnar files
are build artifacts that can be deleted and regenerated at any time.

The system records **who holds an account** — `self`, `spouse`, or `joint` —
because tax documents, payroll, and per-person attributes like HSA limits are
individual. It deliberately does **not** classify property as marital or
separate, trace the character of contributions, or allocate appreciation: those
are legal conclusions, not observations, and they depend on jurisdiction and
judgment. A household that needs them decides them outside this system, from the
dated facts the ledger does record. See `DATA_ARCHITECTURE.md` §9.9 and §16.

## Setting up

The data layer is a separate **private** git repository nested at `data/`. It is
created by tooling, not by hand, and there is a skill that walks an agent through
it end to end:

```
.agents/skills/personal-finance-setup/     the setup procedure and the interview
```

By hand, from a fresh clone:

```bash
scripts/setup-env.sh          # .venv with PyYAML, jsonschema, beancount; enables .githooks
scripts/pf check --preflight  # verify the public/private boundary before writing anything
scripts/pf bootstrap --dry-run
scripts/pf bootstrap
scripts/pf status
scripts/pf check
```

`scripts/pf` resolves the repository root from its own location, so it works from
any directory. The data root defaults to `data/` at the repository root and can be
moved with the `FINANCE_DATA_ROOT` environment variable; `--data PATH` overrides
both.

Configuration lives in `data/config/` and is where every human judgment about the
household's data goes: which accounts exist, whose they are, whether they predate
the marriage, which employers send pay stubs. The templates document every field
inline. `scripts/pf check --config` reports precisely which fields are still
unanswered, using one rule throughout:

> **an absent key has not been answered; a key present with `null` has been
> answered, and the answer is "none".**

Tests run with the venv:

```bash
.venv/bin/python -m pytest -q
```

## Running it

One command does the whole pipeline and is safe to put in cron:

```bash
scripts/run-pipeline.sh              # register → triage → extract → audit → generate → check → commit
```

Exit codes are the alerting path: **0** clean, **1** it ran and found something
needing attention, **2** the run itself failed. A cron mail on non-zero is the
intended notification; findings are also written to `data/review-queue.json`,
because cron discards stdout and an audit whose results vanish with the log is an
audit nobody performs. The run takes a lock file so overlapping invocations cannot
both write, rotates its own logs, and commits whatever it produced to the private
repository — including nothing, when there is nothing, so the history stays
readable.

It is idempotent: running it twice in a row changes nothing the second time, so a
retry after a crash is not a special case.

### The stages, and why each exists

| verb | what it decides |
|---|---|
| `pf register` | moves files from `inbox/` into `raw/` with a record. Deliberately **two-phase**: judgment fields are staged as `<UNKNOWN>` and extraction refuses marked records, so nothing enters the ledger nobody described. |
| `pf triage` | fills the fields the document or configuration already answers — type, period end, institution, account via last-four, owner when the household is unambiguous — and finalizes what becomes complete. Genuinely undecided fields stay marked and are **reported, not guessed**. |
| `pf extract` | transcribes each document into T1, in the document's own terms. Statement PDFs and native bulk-export CSVs (Vanguard transactions and holdings, Fidelity transactions and hub activity) are parsed; one unreadable file degrades to a `raw-payload` record rather than aborting a batch. |
| `pf audit` | the decision stage. Contradictions between two documents about one date, negative or future-dated balances, missing totals → **quarantine**. Unverifiable figures, implausible moves, coverage holes, stale feeds → **review**. |
| `pf generate` | rebuilds the ledger from T1 and configuration. Quarantined documents are excluded here, at one gate. |
| `pf check` | the §13 invariants, beancount validation, schemas, config completeness, and the leak check. |

Quarantine is a status, not a deletion: the raw file is never touched, the record
keeps its history with a reason, and the decision is reversible. A document no
format can read is quarantined as *unclassifiable* rather than left to fail every
run — an alert that always fires is an alert nobody reads.

### Optional: the semantic tier

`config/audit.yaml` in the **private** repository enables a second opinion:

```yaml
llm:
  model: some-model
  base-url: http://127.0.0.1:4000/v1
  api-key-env: PF_AUDIT_API_KEY     # the variable holding the key, never the key
  sample-fraction: 0.05
  max-samples: 12
```

When present, `pf audit` samples extracted balances and asks a model to transcribe
the printed total from a rendered page image. This is the only tier that can catch
a figure that is well-formed, chains correctly, and *means something else*.

Two properties are deliberate. **The model proposes and code decides**: every
answer is checked against a closed vocabulary, so a hallucinated owner or
institution is rejected and the field stays marked — a model has no path to the
registry. **A failed call is a finding, not a pass**: an unreachable endpoint
produces `semantic-audit-unavailable` saying plainly that the document was not
verified, because the dangerous failure of an auditing component is that it stops
auditing and looks clean.

### Secrets

Credentials live in one file, `data/secrets/env`, mode `0600`, ignored by the
private repository:

```bash
scripts/pf secrets create   # write the template
scripts/pf secrets list     # names and lengths — never values
scripts/pf secrets check    # exit non-zero if something needed is missing
```

Configuration names the variable (`api-key-env: PF_AUDIT_API_KEY`) and never holds
the value, so config files remain safe to commit to the private repo. The file is
parsed rather than executed, takes precedence over the environment — cron's
environment is not your shell's — and `pf secrets check` asks git whether anything
under `secrets/` is *actually tracked*, because an ignore rule is not proof that
nothing was committed before it existed.

The key file is not encrypted, deliberately: the private repository already holds
every raw statement with account numbers and SSNs in plaintext on the same disk,
and an unattended cron job can only open an encrypted file with a key stored beside
it. The threat worth engineering against is a secret reaching the public repo or a
stage silently running without one, and both are checked. See §5.7.

### Bulk exports rank above statements

Where an institution offers a native CSV or OFX export, it is the better source
(§7.1): exact amounts and per-trade detail, no column-position reconstruction. A
bulk export also usually spans several accounts in one file, so each row carries
its own account reference, reduced to **last four digits** at parse time — the
source column contains the owner's full legal name and full account number, and
neither reaches T1. There is no code path through the reference extractor that
returns more than four digits.

A reference that configuration cannot map to an account is reported, not dropped:
the rows are extracted, and generation says which ones it could not book and why.

### Verifying accuracy

```bash
scripts/verify-accuracy.py DATA/raw/...          # read-only, amounts hidden by default
```

Re-derives printed totals by a naive text scan — no coordinates, no format classes
— so it is a different code path over the same bytes. Self-consistency is not
correctness: every other check asks a document to agree with itself, which a parser
reading the wrong column passes, because the wrong column often does add up.

## Layout

```
personal-finance/                 this (public) repository
├── DATA_ARCHITECTURE.md          the specification — the contract for everything here
├── README.md                     this file
├── AGENTS.md                     rules for agents working in this repository
├── .gitignore                    ignores data/ entirely
├── .githooks/pre-commit          runs the leak check on every commit
├── .agents/skills/               the setup skill, for agents and for people
├── scripts/
│   ├── pf                        CLI wrapper: bootstrap, register, extract, check, status
│   ├── setup-env.sh              create .venv and enable the git hooks
│   └── leakcheck.py              stdlib-only guard against committing personal data
├── src/personal_finance/         bootstrap, registration, preflight, schemas, ledger, status
├── schemas/                      JSON Schema for registry, extraction, config, tax records
├── reference/                    non-personal reference material
│   ├── tax-concepts.yaml         cross-year map of tax concepts to form fields
│   ├── vocabularies/             controlled vocabularies: doc types, metadata keys,
│   │                             tags, fidelity levels, account types, enums
│   └── account-tree.md           account naming conventions
├── tests/
│   └── fixtures/                 SYNTHETIC sample data only (empty until ingestion lands)
│
└── data/                         PRIVATE repository (own .git) — ignored by this one
```

Tooling resolves every path relative to the repository root and locates the data
root through configuration, so the system works wherever it is cloned and can run
against synthetic fixtures with no data present at all.

## Where the design lives

`DATA_ARCHITECTURE.md` is the authoritative specification. It describes *what
the system is*, not how to build it: implementation choices are open, provided
they honor the document. If an implementation has to deviate, the document is
updated in the same change so the two never disagree.

Read it first. It is long, and it is the source of truth for anything these two
files summarize.

## Status

What exists today:

- `DATA_ARCHITECTURE.md` — the specification, including §16 recording the
  amendments made alongside the first scaffold.
- `README.md`, `AGENTS.md` — this overview and the agent rules.
- `.gitignore` — excludes `data/`.
- `schemas/` — JSON Schema for the registry record, the T1 extraction and its
  record types, the four configuration files, and the tax record.
- `reference/` — controlled vocabularies (doc types, metadata keys, tags,
  fidelity levels, account types, closed enums), the account naming conventions,
  and `tax-concepts.yaml` in its documented-but-unpopulated shape.
- `src/personal_finance/` — path resolution, the data layout, preflight boundary
  checks, `bootstrap`, `check`, `status`, schema validation, ledger generation,
  and the register/extract **interfaces**.
- `scripts/` — `pf` (the CLI), `setup-env.sh`, and `leakcheck.py`.
- `.githooks/pre-commit` — runs the leak check on every commit.
- `tests/` — 68 tests covering the bootstrap's idempotency, the boundary checks,
  vocabulary/schema agreement, ledger generation against real `bean-check`, and
  the leak check itself.
- `.agents/skills/personal-finance-setup/` — the setup procedure and the
  household interview, written so someone reusing this repository can run it
  against their own facts.

What does not exist yet:

- **Ingestion at scale.** `pf register` exists and is tested, but no real
  document has been registered yet; `data/raw/`, `data/documents/`, and
  `data/extracted/` are empty by construction. `pf extract` is an interface.
- **The Plaid extractors** for transactions, investments, and liabilities, and
  the synthetic fixture corpus in `tests/fixtures/` that would exercise them.
- **Categorization rules, transfer matching, clearing-account reconciliation,
  the derived tier (T3), and the tax record writers.** All specified, none built.
- **`reference/tax-concepts.yaml` content.** The shape is documented; the
  cross-year form map is not filled in, because a mapping written from memory
  would be worse than none.
- **Backups.** §5.4 requires raw files to have at least one copy outside the
  NAS, and the private repository's only permitted remote is a bare repo on the
  NAS. Neither is configured. Nothing errors about this, which is what makes it
  easy to forget — and it is the one gap that can turn a disk failure into
  permanent loss.

The repository is currently private on its host and is held to the public
standard from the first commit, so that nothing has to be scrubbed later.

## Working here

Agents: read `AGENTS.md`, then `DATA_ARCHITECTURE.md`. The short version is
that nothing personal is ever committed here, generated output is regenerated
rather than hand-edited, and when the specification does not cover a case, the
right move is to ask or to amend the specification — not to invent a convention.
