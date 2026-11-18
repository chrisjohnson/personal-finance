# AGENTS.md — working in this repository

`DATA_ARCHITECTURE.md` is the specification and the source of truth. Read it
before making substantive changes. This file is the short list of rules that
bite hardest, not a substitute for it. When this file and the specification
disagree, the specification wins and this file is a bug.

## What this repository is

The **public** code and documentation repository: software, schemas,
non-personal reference material, synthetic tests. It is currently private on its
host and is held to the public standard regardless, so that nothing needs
scrubbing later.

The household's data lives in `data/`, which is gitignored here and is its own
separate **private** repository. The private repository never gets a remote on
any third-party host — if it has one at all, it is a bare repo on the household
NAS. Never push data anywhere else.

Two software efforts coexist in this repository:

- `src/personal_finance` — the original document-driven pipeline (raw
  documents → registry → `ledger/generated/`), the subject of
  `DATA_ARCHITECTURE.md`. Treated as a **reference**: its concepts
  (content-addressed provenance, invariants, tier discipline) are good
  input, its implementation details are not gospel.
- `apps/plaid-beangulp` — the active, standalone live-feed app (Plaid →
  append-only raw log → recompute pipeline → dashboard). **Before adding a
  new data source** (credit card, investments, CSV imports, …), read
  `apps/plaid-beangulp/DATA_SOURCES.md`: it records the provenance
  strategy, the canonical record/identity/dedup decisions, the account
  tree, and the phase plan. Update its decisions log when a decision
  changes.

## Operating protocol — how agents drive the software

The applications in this repository (e.g. `apps/plaid-beangulp`) **own their
own data**: config files, state stores, ingested records, generated ledgers,
raw logs. An agent working on or with the software follows a strict three-tier
change policy:

1. **Change by changing the code, always when you can.** If the right fix is
   a behavior, default, or interface change, fix it in the source, test it,
   and let the running software pick it up. The code is the durable
   expression of intent.
2. **Change by using the app, when you must.** Configuration and state are
   changed only through the application's own interfaces — its web UI, its
   HTTP API, or its CLI. The app validates, persists, and (where it
   recomputes) regenerates downstream artifacts consistently.
3. **Never hand-edit an app's data stores.** No direct writes to a
   configuration file, state file, raw log, generated ledger, or any other
   artifact the application owns — not even "temporarily", not even to
   unblock a test. Inspect them freely (reading is how you diagnose),
   modify them only through tier 1 or 2. If a test needs isolated data,
   point the app at a temporary directory via its supported configuration,
   don't repoint or rewrite the real one.

Why: the software layer must be able to **fully recompute** its derived data
any time the logic or configuration changes (rules engine, account maps,
rendering). Hand-edited stores break that invariant silently — a byte that
no code path wrote is a byte no recompute can explain.

## Rule 1 — no personal data, ever

Nothing personal may enter this repository, in **any** file: code, comments,
tests, fixtures, commit messages, PR/issue text, example output, or docs.
Specifically excluded:

- institution account numbers, **including last-four digits**
- names of the household's employers, payees, or institutions where the name
  would reveal a relationship
- categorization rules and pay-stub label maps (they embed payee and employer
  names)
- personal dates that identify the household
- amounts

Full account numbers and SSNs exist only in `raw/` and are never transcribed
into extractions, the registry, configuration, the ledger, the tax record, or
derived data. Other tiers identify accounts by slug and last four, and people
as `self` or `spouse`.

**Test fixtures are synthetic.** They may imitate real formats. They must never
be produced by redacting real documents — redaction is error-prone, and a
missed field is permanent history in a public repo.

**Format-specific logic is allowed.** A parser for a particular bank's CSV
layout is fine: a format is not personal data. The *mapping* from that
institution to this household's accounts is private configuration.

Watch for this when porting material from the predecessor local-only
repository: its `finance/docs/` references are good design input but contain
real account numbers and client identifiers. Rewrite them against the public
standard; do not copy them in.

Before any commit, confirm nothing above is present. Two automated guards exist:
the `.gitignore` rule for `data/`, and `.githooks/pre-commit`, which runs
`scripts/leakcheck.py` over staged content and refuses data-like filenames
outside `tests/fixtures/` and `reference/`, plus content matching account-number,
SSN, and credential shapes. It enforces the ban on **amounts** mechanically too:
it reads the household's private raw log at run time and refuses any committed
file containing a money-shaped decimal (two places, at least a dollar, not a
section reference or a version) that equals a real balance or transaction
amount. Whole-dollar values and sub-dollar rates are generic and stay allowed.
The checker embeds no amounts, and its output names file and line only, never
the value; where no private store is present the rule is vacuous, and it never
needs the network. A synthetic value that
legitimately trips the check belongs in `leakcheck.allow` with a comment saying
what it is — never behind a `--no-verify`.

## Rule 2 — tier discipline

- **Never modify, rename, or delete anything in `raw/`.** New files enter only
  through registration from `inbox/`, with a complete registry record: a clear
  `description` and enough `retrieval` detail to obtain the document again.
- **Generated output is regenerated, never hand-edited.** Every judgment —
  a category, a transfer match, an ownership attribution, an ignored record
  — is expressed as a rule or override in `config/` so regeneration reproduces
  it. `ledger/generated/` is machine-owned; `ledger/manual/` is for entries
  with no automatable source, each carrying `fidelity: "manual"`.
- **Extraction carries no judgment.** Transcribe what a document says in the
  document's own terms. No categorizing, no account selection, no reconciling
  in T1. Preserve raw descriptions verbatim; normalized forms go alongside,
  never in place.
- **Never estimate silently.** Record the gap in configuration and mark
  affected entries with the correct fidelity (`itemized`, `net-only`,
  `synthetic`, `estimated`, `manual`).
- **Amounts are exact decimals.** No floating-point arithmetic anywhere amounts
  are stored or computed.
- **Importers are single-sided.** Each importer knows only its own account;
  household transfers and payroll route through clearing accounts so each side
  can be imported independently and matched later.

## Rule 3 — provenance is not optional

The chain is always ledger or tax entry → `source-doc` → registry record →
`path` → raw file. Every generated transaction carries `import-id` and
`source-doc`. Documents are referenced by **document identifier**
(`d-` + first 16 hex of the file's SHA-256), never by file path — the ledger
must validate on a machine with no raw files present. A number without
provenance is a defect.

## Rule 4 — say which view of the truth an answer uses

The ledger is what *happened*. Filed returns are what was *reported*. IRS
transcripts are what the IRS has *on record*. These are never merged, and they
differ in explainable ways. State which view an answer comes from, and for
years with amended returns say whether the original or the current filing is
used.

Surface fidelity caveats whenever they affect an answer. The standing one:
`spouse`'s income comes from deposits and W-2s rather than pay stubs, so it
reflects Medicare wages rather than true gross pay, its deductions are not
itemized, and in a year whose W-2 has not arrived it exists only as "net pay
received to date" from the payroll clearing balance. A large or negative
unitemized residual means missing or misattributed data, not a real expense.

Do not copy sensitive identifiers into chat output, notes, or derived data.

## Rule 5 — check the invariants

§13 of the specification lists them. Ingestion must not report success with any
of them violated unless the violation is explicitly acknowledged in
configuration. The ones most often broken in practice: regenerating
`ledger/generated/` from unchanged inputs must produce no diff; every balance
assertion passes on a machine with no raw files; clearing accounts net to zero
or are reported as unmatched; no full account number or SSN appears outside
`raw/`.

## Rule 6 — portability

Resolve every path relative to the repository root, never the working
directory, and locate the data root through configuration (default `data/`).
Code must be runnable against synthetic fixtures with no data present, and
nothing may depend on where the repository is cloned.

## When the specification does not cover something

Stop and ask, or propose an amendment to `DATA_ARCHITECTURE.md` in the same
change. Do not invent a convention. If an implementation must deviate from the
document, update the document in the same commit so the two never disagree.

## Commit conventions

Code changes go to this repository and never touch `data/`. Changes to the
private data repository — each ingestion run, configuration change, or manual
ledger edit — are committed there separately, with a message explaining the
decision. Commit messages here must satisfy Rule 1 like any other file.
