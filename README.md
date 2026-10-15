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

The specification is complete, and the repository now carries the scaffold it
describes: schemas, controlled vocabularies, the tooling package, tests, and a
reusable setup skill.

**No data has been ingested.** The ledger is an empty, valid skeleton and the
document registry is empty. `pf register` is implemented — two-phase
registration per §6.2 — but has never been run against real documents. The Plaid
extractors (`pf extract`) and the synthetic fixture corpus are the next body of
work.

See [Setting up](#setting-up) to create the data layer for a household, and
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
