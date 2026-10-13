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

Design complete, implementation not started. The repository currently contains
the specification and nothing else. See [Status](#status-1) below for what
exists and what does not.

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

The household's assets also have to stay traceable as **marital or separate**
property, including accounts that predate the marriage but later received
marital contributions. The system records the facts that tracing needs —
a marriage-date balance assertion, `"premarital"` lot labels, a `character`
marker on each later inflow — and does the allocation only in the derived tier,
under an explicitly named method. It never presents an output as a legal
determination of what is marital or separate property.

## Layout

```
personal-finance/                 this (public) repository
├── DATA_ARCHITECTURE.md          the specification — the contract for everything here
├── README.md                     this file
├── AGENTS.md                     rules for agents working in this repository
├── .gitignore                    ignores data/ entirely
├── src/                          ingestion, extraction, matching, build tooling
├── schemas/                      schemas for registry, extraction, tax, and config files
├── reference/                    non-personal reference material
│   ├── tax-concepts.yaml         cross-year map of tax concepts to form fields
│   ├── vocabularies/             doc types, metadata keys, tags, fidelity levels
│   └── account-tree.md           account naming conventions
├── tests/
│   └── fixtures/                 SYNTHETIC sample data only
│
└── data/                         PRIVATE repository (own .git) — ignored by this one
```

Tooling resolves every path relative to the repository root and locates the
data root through configuration, so the system works wherever it is cloned and
can run against synthetic fixtures with no data present at all.

## Where the design lives

`DATA_ARCHITECTURE.md` is the authoritative specification. It describes *what
the system is*, not how to build it: implementation choices are open, provided
they honor the document. If an implementation has to deviate, the document is
updated in the same change so the two never disagree.

Read it first. It is long, and it is the source of truth for anything these two
files summarize.

## Status

What exists today:

- `DATA_ARCHITECTURE.md` — the specification.
- `README.md`, `AGENTS.md` — this overview and the agent rules.
- `.gitignore` — excludes `data/`.

What does not exist yet: `src/`, `schemas/`, `reference/`, `tests/`, and the
`data/` tree with its private repository. The repository is currently private
on its host and is held to the public standard from the first commit, so that
nothing has to be scrubbed later.

Two safeguards described in the specification are not yet built: the schema
definitions in `schemas/`, and the pre-commit check that refuses commits adding
data-like files outside `tests/fixtures/` or content matching account-number
and SSN patterns. Until that check exists, the `.gitignore` rule and review are
the only thing standing between this repository and a leaked number.

## Working here

Agents: read `AGENTS.md`, then `DATA_ARCHITECTURE.md`. The short version is
that nothing personal is ever committed here, generated output is regenerated
rather than hand-edited, and when the specification does not cover a case, the
right move is to ask or to amend the specification — not to invent a convention.
