# Household Financial Data System: Data Architecture

This document describes the structure, meaning, and rules of the household financial data managed by this repository. It is the shared contract between every agent and person who touches the data: agents that build and run ingestion, agents that answer ad-hoc questions or build models and visualizations, and the humans who own the data.

It describes **what the system is**, not how to build it. Implementation choices (languages, libraries, scripts, scheduling) are left to whoever implements them, provided they honor what is written here. If an implementation needs to deviate from this document, the document should be updated in the same change so the two never disagree.

**Location and paths.** This document lives at the root of the public `personal-finance` git repository. Every path in this document is relative to the repository root. Paths beginning with `data/` refer to the private data area described in §4; for brevity, the data tiers are sometimes named by their path within `data/` alone (for example, `raw/` means `data/raw/` and `ledger/generated/` means `data/ledger/generated/`). Nothing in the system may depend on where the repository is cloned.

---

## 1. Scope

The system holds the complete financial record of a married household of two people, referred to throughout as `self` (the owner of this data) and `spouse`.

The initial focus is transaction history and balances for bank accounts, credit accounts, brokerage accounts, and retirement accounts, along with payroll detail and the historical tax record. The design anticipates later growth into physical assets (real estate, vehicles), purchase history, and valuation histories, and those areas are described here so that early decisions do not foreclose them.

One cross-cutting requirement shapes the whole design: the **tax record** (what was reported to taxing authorities, including amended returns) must be kept distinct from, and cross-referenceable against, the record of what actually happened.

The household consists of two people, and an account or a transaction records *which* of them holds it, because tax documents, payroll, and per-person tax attributes are individual. The system does not classify property as marital or separate, and does not trace the character of contributions; see §9.9.

---

## 2. Core principles

**Raw data is immutable.** Files downloaded from institutions are stored exactly as received and are never edited or deleted. Every other tier can be rebuilt from raw data plus human-curated configuration.

**Every fact is traceable.** Any number in the ledger or tax record can be followed to a registered source document and, where possible, a specific record within it. The chain is always: ledger or tax entry → document registry → raw file. A number without provenance is a defect.

**Faithfulness and judgment live in different tiers.** Transcribing what a document says (extraction) is kept separate from interpreting it (choosing accounts and categories). This makes it possible to verify ingestion against the institution's own data independently of any accounting decisions.

**There are three views of the truth, and they are never merged.** The ledger records what *happened*. The filed returns record what was *reported*. IRS transcripts record what the IRS has *on record*. They are expected to differ in explainable ways, and those differences are themselves useful information.

**Text is authoritative; databases are derived.** Everything authoritative other than raw files is stored as diffable text (Beancount files, YAML, JSON). Databases, columnar files, and reports are build artifacts that can be deleted and regenerated at any time.

**Code is public; data is private.** The software, documentation, and reference material are published in a public git repository. No personal financial data, and nothing from which it could be reconstructed, ever enters that repository (see §5).

**Gaps are explicit, never silent.** When data is missing or incomplete (an unavailable pay stub, a statement period that cannot be downloaded), the system records the gap and marks the affected entries with a fidelity level. Nothing is quietly estimated.

**Ingestion is deterministic and idempotent.** Running ingestion twice over the same raw data and configuration produces byte-identical output. Corrections are made by changing configuration, never by hand-editing generated output.

**Amounts are exact decimals.** No floating-point arithmetic is used anywhere amounts are stored or computed.

**Importers are single-sided.** Each importer knows only about the account its source document describes. Movements between the household's own accounts, and payroll flows, pass through clearing accounts so that each side can be imported independently and matched afterward (see §9.6).

---

## 3. Tier overview

| Tier | Name | Contents | Authoritative for | Mutability |
|---|---|---|---|---|
| T0 | Raw | Files exactly as downloaded or scanned: CSV, OFX/QFX, PDF statements, pay stubs, tax forms, filed returns, IRS transcripts, appraisals, receipts | What institutions provided | Append-only, never modified |
| R | Document registry | One record per raw file: identity, hash, location, provenance, description, history | Which source documents exist and where they came from | Append-mostly; changes logged |
| T1 | Extracted | Faithful, machine-readable transcription of each registered document, with no accounting judgment applied | What each document says | Regenerable from T0 |
| C | Configuration | Human judgment: account registry, household facts, categorization rules, overrides, label maps | Decisions and classifications | Curated by hand |
| T2-L | Ledger | Beancount double-entry ledger | What happened | Generated portion regenerable from T1 + C; manual portion curated |
| T2-T | Tax record | Structured record of tax documents received, returns filed (with amendment chains), and IRS transcripts | What was reported and what the IRS has on record | Regenerable from T0 + C, plus curated filing metadata |
| T3 | Derived | Computed tables for analysis, modeling, reconciliation, and visualization | Nothing; always recomputable | Disposable build artifacts |

Data flows in one direction:

```
inbox ──register──► T0 Raw + R Registry ──► T1 Extracted ──┬──► T2-L Ledger ──────┐
                                                           │                     ├──► T3 Derived
                                                           └──► T2-T Tax record ─┘
                                        C Configuration ──► (applies judgment to T2 and T3)
```

The ledger and tax record reference documents only through the registry, and reference each other only by identifier (a synthetic payroll entry cites the W-2 it was derived from; a tax refund deposit cites the filing that produced it). Neither copies data from the other.

---

## 4. Directory layout

The code, documentation, and reference material are tracked by the **public `personal-finance` repository**. Personal data lives in `data/`, which the public repository ignores and which is its own separate **private data repository**, nested inside the public repository's working tree. Some directories inside `data/` are ignored by the private repository as well and exist only on disk (and in backups).

```
personal-finance/                 PUBLIC git repository (root)
├── DATA_ARCHITECTURE.md          this document
├── README.md
├── .gitignore                    ignores data/ entirely
├── src/                          ingestion, extraction, matching, build tooling
├── schemas/                      schemas for registry records, extraction files,
│                                 tax record files, configuration files
├── reference/                    non-personal reference material
│   ├── tax-concepts.yaml         cross-year map of tax concepts to form fields
│   ├── vocabularies/             controlled vocabularies: doc types, metadata
│   │                             keys, tags, fidelity levels
│   └── account-tree.md           the account naming conventions (§9.3)
├── tests/
│   └── fixtures/                 SYNTHETIC sample data only
│
└── data/                         PRIVATE git repository (own .git), nested here
    ├── .gitignore                ignores inbox/, raw/, derived/
    ├── inbox/                    drop zone for new downloads   (not in git)
    ├── raw/                      T0 raw files                  (not in git)
    ├── documents/                R: document registry
    ├── extracted/                T1: one extraction file per document
    ├── config/                   C: personal configuration
    │   ├── household.yaml
    │   ├── accounts.yaml
    │   ├── employers.yaml
    │   ├── rules/
    │   └── overrides/
    ├── ledger/                   T2-L: Beancount
    │   ├── main.beancount
    │   ├── accounts.beancount    generated from config/accounts.yaml (§9.2)
    │   ├── generated/
    │   │   ├── transactions/
    │   │   ├── balances/
    │   │   ├── documents/        account-level document references
    │   │   ├── prices/
    │   │   └── synthetic/
    │   └── manual/
    ├── tax/                      T2-T: tax record
    │   └── <YYYY>/ ...
    └── derived/                  T3: build output              (not in git)
```

The tooling resolves every path relative to the repository root, not the current working directory, so the system works wherever the repository is cloned. It locates the data root through configuration (defaulting to `data/` at the repository root), so that the code never assumes data is present and can be run against synthetic fixtures in tests.

---

## 5. Version control and backup

### 5.1 What is stored where

| Content | Public repo | Private data repo | Backups |
|---|---|---|---|
| Code, tests, schemas, this document | Yes | | Yes (via directory sync) |
| Reference material (tax concept map, vocabularies, account conventions) | Yes | | Yes |
| Synthetic test fixtures | Yes | | Yes |
| Document registry (`documents/`) | | Yes | Yes |
| Extracted data (`extracted/`) | | Yes | Yes |
| Personal configuration (`config/`) | | Yes | Yes |
| Ledger (`ledger/`) | | Yes | Yes |
| Tax record (`tax/`) | | Yes | Yes |
| Raw files (`raw/`), inbox (`inbox/`) | | | Yes, and this is their **only** protection |
| Derived data (`derived/`) | | | Optional; always regenerable |

### 5.2 The public repository

The public repository holds everything that is useful without the household's data: software, documentation, schemas, non-personal reference material, and tests. It must contain **no personal financial data of any kind**, including in code comments, test fixtures, commit messages, issue text, or example output. In particular it must not contain institution account numbers or last-four digits, names of the household's employers, payees, or institutions where they would reveal the household's relationships, categorization rules or pay stub label maps (which embed payee and employer names), personal dates such as the date a household was formed, or amounts.

Software may contain logic specific to an institution's or payroll provider's *file format* (for example, a parser for a particular bank's CSV layout), since a format is not personal data. The *mapping* from that institution to the household's accounts lives in private configuration.

Test fixtures are synthetic. They may imitate real formats but must not be derived from real documents by redaction, because redaction is error-prone.

The public repository includes safeguards against accidental leakage: its `.gitignore` excludes `data/`, and a pre-commit check refuses commits that add files with data-like extensions outside `tests/fixtures/`, or content matching account-number or SSN patterns. It also refuses content whose amounts collide with the household's real figures: the check reads the private raw log at run time — every non-round balance and every non-round absolute transaction amount in it — and rejects a committed file containing one of those numbers, naming only the file and the line, never the value. The set is computed, never stored, so the checker itself publishes nothing. Only money-shaped literals are compared: two decimal places, at least a dollar, and not a section reference or a version — whole-dollar values, sub-dollar rates, and §9.6 are generic, and a check that cries wolf gets bypassed. Where no private store is present the rule is vacuous, and it never needs the network. It is a backstop, not a substitute for the rule: an amount that has never appeared in a statement can still be personal, and Rule 1 forbids amounts regardless of whether this check can recognize one.

### 5.3 The private data repository

The private repository versions every authoritative text artifact: the registry, extractions, configuration, ledger, and tax record. Its history is part of the system: it shows when each document was registered, when a categorization changed, and what the ledger looked like at any past point. Each ingestion run, configuration change, or manual ledger edit is committed with a message describing it.

The private repository never has a remote on any third-party hosting service. If it has a remote at all, it is a bare repository on the household's NAS.

### 5.4 Raw files and backups

Raw files are not stored in either git repository. They are binary, large, and the most sensitive content in the system, and they never change once stored, so git's versioning adds nothing for them. Their preservation relies on direct backups.

The entire repository working tree, including the nested private repository, `data/raw/`, and `data/inbox/`, is synchronized to the household NAS, which keeps periodic btrfs snapshots. Because raw files are immutable and append-only, any snapshot containing a file contains its only version.

Raw files are irreplaceable (institutions purge old statements, and some documents existed only as paper or email attachments), so their backup must meet a higher bar than the rest of the system. The system requires that raw files have at least one copy outside the NAS (an encrypted offsite or cloud backup), because snapshots on a single device do not protect against loss of that device. NAS snapshots of `data/` should be read-only, so that they also protect against accidental or malicious deletion on the working machine.

Synchronization must not corrupt git repositories. Either the sync is one-directional from a single working machine, or the private repository is additionally pushed to its bare remote on the NAS so that a consistent copy of its history exists independently of file-level sync.

### 5.5 Recovery

Because the document registry is in git and records each raw file's hash, the system can always determine exactly which raw files *should* exist and verify any restored file against its hash. After a restore, verification (§13) reports missing or altered raw files by document identifier. If a raw file is permanently lost, its registry record remains, is marked as lost (§6.4), and its extraction in `extracted/` remains the best surviving record of its contents.

### 5.6 Sensitive identifiers

Full account numbers and Social Security numbers exist only in raw files. They are never transcribed into extractions, the registry, configuration, the ledger, the tax record, or derived data. Other tiers identify accounts by slug and last four digits, and people as `self` or `spouse`.

### 5.7 Secrets

Credentials the pipeline uses — an inference-endpoint key today, aggregator tokens such as Plaid's client secret and access token tomorrow — live in **one file**: `data/secrets/env`, mode `0600`, in the private repository's working tree and ignored by it.

The design goal is not cryptographic protection of the key. It is two things that actually fail in practice: a secret must never reach the public repository, and a stage must never silently run without a secret it needs.

Encrypting the key file would serve the first goal and defeat the second. The private repository already holds every raw statement, including account numbers and social security numbers, in plaintext on the same disk; a ciphertext key beside plaintext SSNs protects nothing that the SSNs have not already given up. And an unattended cron job can only open an encrypted file with a passphrase supplied interactively — which cron cannot do — or with a decryption key stored beside it, which is the same security level as the plaintext file with more ways to misconfigure it.

The rules:

- **Configuration names the variable, never the value.** `config/audit.yaml` carries `api-key-env: PF_AUDIT_API_KEY`. That file is committed to the private repository precisely because it contains no secret.
- **The file is parsed, not sourced, by the tooling.** A malformed or edited line cannot execute anything. The pipeline's shell entrypoint does source it, since it needs the variables exported for its children.
- **The file takes precedence over the process environment**, because cron's environment is minimal and is not an interactive shell's. A secret that works when a person runs the script by hand and vanishes under cron is the classic unattended failure.
- **A missing secret is a loud, specific state.** `pf secrets check` exits non-zero naming what is absent, and any stage whose tier depends on it reports that the tier did not run rather than reporting success.
- **Ignoring is not proof of being ignored.** `pf secrets check` asks git whether anything under `secrets/` is actually tracked, which catches a file added before the ignore rule existed or force-added afterwards. Such a file is in history; the check says so and says to rotate the value.
- **Nothing ever prints a value.** `pf secrets list` shows names, presence, and character count — enough to distinguish an empty string from a truncated copy, which are the mistakes that happen, and not enough to reconstruct anything.

Adding a secret later means appending one line to that file and naming the variable in whichever configuration needs it. No code change is required for the check to cover it when the need is expressed in configuration.

---

## 6. The document registry

### 6.1 Purpose

The registry is the authoritative catalog of every raw file the system has ever received. It is where every provenance reference in the system ultimately lands: a ledger transaction or tax record entry cites a **document identifier**, the registry record for that identifier says what the document is, where it came from, and where the file is stored, and the file itself lives in `raw/`. Because the registry is in the private git repository while raw files are not, the registry is also what allows the system to detect missing files, verify restored files, and remember documents that were lost.

### 6.2 Registration

New files are placed in `data/inbox/`. **Registration** is the act that brings a file into the system, and it happens in two phases because the information needed to *name* a file is not the information needed to *identify* one.

**Phase one — identification.** Registration computes the file's SHA-256 hash; if the hash is already registered, the file is a duplicate and no new record is written. Otherwise it assigns a document identifier and moves the file into a flat staging directory under `raw/`, named only after that identifier. The registry record is written immediately, with everything derivable from the file itself filled in and every judgment field — document type, institution, accounts, owner, how it was retrieved, what it is — left as an explicit marker. A file is never referenced by any other tier until it is registered.

**Phase two — finalization.** Once a human or agent has supplied the judgment fields, finalization computes the canonical name (§6.5), moves the file to it, updates the record's `path`, and appends the move to `history`. Finalization refuses to run on a record with unfilled markers, so a document cannot reach the tier above it while its identity is still guesswork.

The split exists because the canonical path is made of decisions — which institution, which account, what kind of document — and a hash answers none of them. Naming a file from fields nobody has filled in would bury a gap inside a filename that looks authoritative. Splitting registration also means the first phase is safe to run unattended over a large inbox: it preserves and describes nothing falsely, and it makes every open question visible as a count.

Nothing in either phase overwrites or deletes. A duplicate is reported and left where it is, because discarding a file the household put in the inbox is not the tool's decision to make.

### 6.3 Document identifiers

A document identifier is `d-` followed by the first 16 hexadecimal characters of the file's SHA-256 hash (for example, `d-3fa29c0be1d84a77`). Deriving the identifier from content means it is stable no matter where the file is stored, can be recomputed from the file itself, and guarantees the same file is never registered twice.

All references to source documents throughout the system use document identifiers, never file paths.

### 6.4 Registry records

Each document has one record, stored as `data/documents/<YYYY>/<doc-id>.yaml`, where the year is the document's own date. A record contains:

| Field | Meaning |
|---|---|
| `doc-id` | Document identifier |
| `sha256` | Full hash of the file |
| `size` | File size in bytes |
| `path` | Location relative to `raw/` |
| `original-filename` | Filename as received |
| `doc-type` | From the controlled vocabulary (`statement`, `transactions`, `paystub`, `w2`, `1099-int`, `1099-div`, `1099-b`, `1099-r`, `1098`, `return`, `transcript`, `confirmation`, `appraisal`, `receipt`, `plaid-transactions`, `plaid-investments`, `plaid-holdings`, `plaid-liabilities`, `plaid-accounts`, ...) |
| `institution` | Issuing institution slug |
| `accounts` | Account slug(s) the document covers, if any |
| `owner` | `self`, `spouse`, or `joint` |
| `period-start`, `period-end` | Period covered, or `document-date` for point-in-time documents |
| `retrieved` | Date the household obtained the file |
| `registered` | Date and time of registration |
| `retrieval` | How it was obtained: portal download, export, email attachment, scan of paper, IRS online account, and so on, with enough detail to obtain it again |
| `description` | Human-readable explanation of what the document is |
| `supersedes` | Document identifier(s) this one replaces (a corrected W-2, a restated statement, a fuller re-download of an overlapping period) |
| `status` | `active`, `superseded`, or `lost` |
| `history` | Dated log of every change to the record after registration |

After registration only `status`, `supersedes`, `description`, `path`, and `history` may change, and every change appends an entry to `history` with the date and reason. The file itself never changes. A document whose raw file cannot be recovered is marked `lost`, never deleted.

### 6.5 Raw file naming

Within `raw/`, finalized files are stored at `<institution>/<account-slug>/<YYYY>/<YYYY-MM-DD>_<doc-type>[_<qualifier>]_<doc-id>.<ext>`. Documents not tied to a single account use a descriptive slug such as `household` or `irs` in place of the account slug. Until a record is finalized (§6.2) its file sits at `raw/_inbox/<doc-id>.<ext>`, which is why the staging directory is inside `raw/` and shares its exclusion from version control. The canonical name is a convenience for humans browsing backups; the registry's `path` field is what the system relies on.

---

## 7. Tier 0: Raw

T0 holds every source document as received: bank and credit card CSV or OFX/QFX exports, PDF statements, brokerage statements and trade confirmations, retirement plan statements, pay stubs, W-2s, 1099s, 1098s, and other information returns, filed federal and state returns (including amended returns and 1040-X forms), IRS account and wage-and-income transcripts, appraisals and assessments, and receipts.

Every file in `raw/` is registered, and every registered file not marked `lost` is present in `raw/` with a matching hash. Raw files are never modified or deleted. Corrections from institutions arrive as new documents that supersede earlier ones; overlapping downloads that differ in content are both kept.

**Aggregator responses are documents too.** Data obtained from an aggregation API (currently Plaid) enters `raw/` as the JSON payload exactly as the API returned it, serialized to a file, with one document **per fetch** rather than one per account. An aggregator delivers changes as cursor-based deltas — transactions appear in `added`, are rewritten in `modified`, and disappear in `removed` — and a mutable "current state" file would violate the immutability rule above and make the ledger's provenance point at something that no longer exists. So each fetch is a distinct, hash-addressed document; the reconciled current state is a *derived* view assembled from the sequence of fetches, never a hand-maintained file. The cursor returned by a fetch is recorded on the registry record so that the next fetch can be shown to continue from it, and a fetch that supersedes an earlier one for the same account is linked with `supersedes` (§6.4).

Because an aggregator's payload is a *transmission* rather than a printed statement, it carries no **period-end** balance for the range it covers. Some aggregator responses do include a *current* balance as of the fetch — an investment holdings response, for example, reports the total asset value at the moment it was retrieved, sometimes cached from an earlier refresh. A current balance is not a period-end balance: it verifies the ledger only up to the instant of the fetch, and it cannot be re-derived later. Accounts whose only balance source is a current figure are therefore handled by the waiver in §9.7, and a household that wants true period-end assertions needs the printed statement.

### 7.1 Source hierarchy

A given data type can usually be obtained several ways. They are not equivalent,
and the choice is deliberate rather than a matter of convenience. In order of
preference:

1. **An API the institution or an authorized aggregator provides.** Structured,
   versioned by the provider, refreshable on a schedule, and drivable by code.
   The cost is a dependency: a third party stands between the household and its
   own data, and the payload is a *re-serialization* rather than a document the
   institution would recognize.
2. **A native bulk export the institution itself produces** — CSV, OFX/QFX, QIF,
   JSON. Preferred over an API when it carries more: greater historical depth,
   stable institution-scoped transaction identifiers, fields an aggregator drops,
   or a taxonomy the aggregator does not model. Frequently worse on automation,
   since these are often behind a download button in an authenticated web
   session rather than an endpoint.
3. **An official document: a statement, confirmation, or tax form.** Human-
   auditable, dated, and the only source for some data. Needs parsing, and the
   parse must be verified rather than trusted.
4. **A scraped rendering of a web page.** Last resort. The HTML an authenticated
   session returns is an implementation detail of a site, changes without notice,
   and is not something the institution stands behind.

**Only institution-served originals enter `raw/`.** A file that some program —
including an agent's own script — assembled, reformatted, paginated-and-
concatenated, or summarized is a *derived* artifact, and it is not migrated into
this system even when it is the only copy available. The reasons are the same
ones behind every other tier rule:

- A derived file's provenance points at the program that made it, not at the
  institution, so the chain in §3 terminates in code nobody specified.
- Errors in a derived artifact are invisible. A hand-assembled export can be
  internally consistent and still wrong, and there is no document to check it
  against.
- If the source can be reached again, the derived copy is redundant; if it cannot,
  the copy is unverifiable. Either way it does not belong in the tier whose entire
  purpose is being the thing you can go back to.

The correct response to "we only have a derived copy" is to **re-acquire the
original** — download the native export, request the statement again, ask the
institution for the document — not to import the derivative. Where re-acquisition
is genuinely impossible, the gap is recorded in configuration as a gap (§9.11),
which is ugly and honest, rather than filled with a file that looks like a source.

**"No structured source exists" is a normal state, not a failure.** Tax lots,
information returns, and period-end balances typically have no machine-readable
form at all at many institutions. Tier 3 of the hierarchy is where the
authoritative record for those lives, permanently. Extraction from a document is
then a parsing problem, and §8's rule that an extraction must satisfy its
document's own internal totals is what makes a parser trustworthy — a parse that
cannot be checked against arithmetic is a parse that should not be ingested.

**Which source is used for which data type is private configuration.** The
selection of institutions is itself relationship-revealing and so is excluded
from this repository by Rule 1. What lives here is the *policy*; the per-
institution, per-data-type decisions and their evidence live in the private
repository alongside the credentials and account mappings.

---

## 8. Tier 1: Extracted

### Purpose

T1 is a faithful transcription of each registered document into structured data. It exists so that ingestion can be verified against the institution's own numbers before any accounting judgment is applied. Extraction does not categorize, choose ledger accounts, or reconcile anything. It records what the document says, in the document's own terms, minus full account numbers and SSNs (§5.6).

### Structure

Each registered document has exactly one extraction file, `data/extracted/<YYYY>/<doc-id>.json`. The file contains a header and a list of typed records.

The header records the document identifier and SHA-256 hash (which must match the registry), the extractor's name and version, and the extraction timestamp.

Record types include transaction rows (transaction date, posted date, amount, raw description, the institution's own transaction identifier if present, running balance if present); statement summaries (opening and closing balance, total credits and debits, period dates); holdings (security, quantity, price, market value, cost basis if reported, as of a date); trades and lots; pay stub line items (label exactly as printed, current amount, year-to-date amount, and section such as earnings, taxes, pre-tax deductions, post-tax deductions, employer contributions); and tax form fields (see §10). Raw descriptions and labels are preserved verbatim; normalized forms are stored alongside the original, never in place of it.

### Record identity

Every extracted transaction record has a stable `record-id`. When the institution provides a unique identifier (such as an OFX FITID), the record-id is `<account-slug>:<institution-id>`. Otherwise it is derived from a hash of the account slug, posted date, amount, and raw description, plus an occurrence index to distinguish legitimately identical transactions on the same day. The same real-world transaction appearing in several overlapping documents yields the same record-id, which is how overlapping downloads are deduplicated. Each record also carries the document identifier it was extracted from.

### Verification

Each extraction is checked against the document's own internal totals: transaction amounts in a statement must sum to the difference between its opening and closing balances, holdings values must equal quantity times price within rounding, and pay stub current amounts must sum to net pay. An extraction that fails its own document's totals is not ingested further.

### 8.1 When a source provides no identifier, and when it provides no total

Two absences recur across real institutional formats, and each changes what the
tier above can promise.

**No institution-supplied record identifier.** Some exports — a spreadsheet
transaction download, most commonly — carry no field that uniquely names a
transaction. §8's fallback then applies: the record-id is a hash of the fields
that describe the event, so re-acquiring the same file yields the same
identifiers. But the guarantee is only as good as the inputs. A re-export whose
description formatting changed, or whose amount column gained a sign, produces
different identifiers for the same real transactions, and the ledger then holds
each one twice — balanced, plausible, and wrong by the duplicated amount.

Where an identifier exists, take it, even when acquiring it costs more: a stable
institution-scoped id is worth preferring one source over another for. Where none
exists, the synthesized seed is recorded in the extraction header, so a later
reader can see which fields a duplicate would turn on.

**No period-end total to check against.** A transaction list and a positions
list are different documents, and neither is a statement. A transaction export
with no balance column cannot satisfy `opening + Σ = closing` from that file
alone, and the absence is not a failure — §8's gate treats "the document made no
claim" as different from "the document's claim did not hold," and records which
occurred. The consequence is worth stating plainly: an account fed only by
identifier-less, balance-less exports has transactions that can be transcribed
faithfully and *cannot be verified as complete*. That is the §9.7 waiver, and it
is a property of the source, not a defect in the pipeline.

Pairing two documents to manufacture a total the institution never published is
estimation, and §2 forbids it silently. If a period-end balance is wanted, the
printed statement is the source.

---

## 9. Tier 2-L: The ledger

### 9.1 Format

The ledger is in Beancount (version 3) plain-text double-entry format. The operating currency is USD. Every transaction's postings sum to zero per currency, account balances at any date are computed by summing postings, and statement balances are recorded as balance assertions that Beancount verifies.

The ledger must validate whether or not raw files are present on the machine. It therefore refers to source documents by document identifier only, never by file path.

### 9.2 Generated versus manual entries

`ledger/generated/` is produced entirely by ingestion from T1, the registry, and configuration. It is never hand-edited; any correction (a recategorization, a fix to a mismatched transfer, an ignored duplicate) is expressed as a rule or override in `config/` so that regeneration reproduces it.

`ledger/accounts.beancount` is **generated**, not curated, even though it sits outside `ledger/generated/`. `config/accounts.yaml` is the single source of truth for the account tree: every `open` directive, its `owner` metadata, its opening date, and its commodity declarations are derived from that file, and the copy in `ledger/` exists only so that Beancount can read the ledger without loading configuration. Hand-editing it is a defect; regeneration overwrites the edit. It lives beside `main.beancount` rather than under `generated/` purely because it is stable enough to read comfortably.

`ledger/manual/` holds entries that have no automatable source: opening balances at the start of each account's coverage, physical asset purchases and valuations, and rare one-off adjustments. Every manual entry carries `fidelity: "manual"` and, where a supporting document exists, a `source-doc` reference.

### 9.3 Account tree

Account names follow this hierarchy. Postings go only to leaf accounts.

```
Assets:Bank:<Institution>:<Account>
Assets:Invest:<Institution>:<Account>              taxable brokerage
Assets:Retirement:<Institution>:<Account>          401(k), IRA, Roth IRA, HSA
Assets:Property:<Asset>:Basis                      a physical asset held as a commodity
Assets:Property:<Asset>:Improvements               capital improvements, in USD
Assets:Clearing:Transfers                          see §9.6
Assets:Clearing:Payroll:<Employer>                 see §9.6
Assets:Receivable:Tax:<Jurisdiction>               refunds owed but not yet received
Liabilities:Credit:<Issuer>:<Card>
Liabilities:Loan:<Lender>:<Loan>                   mortgages, auto loans
Income:Salary:<Employer>
Income:Bonus:<Employer>
Income:Imputed:<Employer>                          non-cash taxable compensation
Income:Benefits:<Employer>:<Benefit>               employer 401(k) match, HSA contributions
Income:Invest:Dividends:Qualified | Ordinary
Income:Invest:Interest:Taxable | Exempt
Income:Invest:Gains                                realized gains (tax character from 1099-B)
Income:TaxRefund:<Jurisdiction>
Expenses:Taxes:Federal:Withholding | Estimated | Payment
Expenses:Taxes:FICA:SocialSecurity | Medicare
Expenses:Taxes:State:<State>:Withholding | Estimated | Payment
Expenses:Taxes:Local:<Locality>
Expenses:Payroll:PreTax:<Deduction>                health premiums, FSA, etc.
Expenses:Payroll:PostTax:<Deduction>
Expenses:Payroll:Unitemized:<Employer>             residual for un-stubbed payroll, see §9.6
Expenses:<Category>:<Subcategory>                  ordinary spending
Expenses:Uncategorized                             awaiting a rule
Equity:Opening-Balances
```

Which person holds an account is recorded as metadata, not encoded in account names (see §9.9). Institution and account components use the same slugs as `config/accounts.yaml`, in the capitalized form Beancount requires.

### 9.4 Dates

A transaction's ledger date is the institution's **posted** date, because statement balances are computed on posted dates and balance assertions must agree with them. The original transaction date, when different, is recorded in the `txn-date` metadata key. Pending transactions are never ingested.

### 9.5 Metadata, tags, links, and document references

Three Beancount mechanisms annotate entries, each with a distinct purpose.

**Metadata** (key-value pairs on transactions, postings, and directives) records provenance and facts. Keys come from the controlled vocabulary in `reference/vocabularies/`; new keys are added there and to this document before use.

| Key | On | Meaning |
|---|---|---|
| `import-id` | transaction | T1 record-id(s) this entry was generated from. Required on all generated transactions. |
| `source-doc` | transaction, directive | Document identifier(s) of the registered document(s) the entry is based on. |
| `fidelity` | transaction | `itemized`, `net-only`, `synthetic`, `estimated`, or `manual` (see below). |
| `txn-date` | transaction | Original transaction date when it differs from the posted date. |
| `tax-doc` | transaction | Tax record identifier of a related tax document or filing (see §10). |
| `derived-from` | transaction | For synthetic entries, the identifier(s) of the data used to construct them. |
| `owner` | transaction | `self`, `spouse`, or `joint`, when it differs from the account's owner. |
| `ytd-<item>` | transaction | Year-to-date figures from a pay stub, e.g. `ytd-gross`, `ytd-fed-withholding`. |
| `price-source` | price | Where a valuation came from: `statement`, `market`, `appraisal`, `assessment`, `estimate`. |
| `note` | any | Free-text human explanation. |

Fidelity levels describe how completely an entry reflects reality:

| Fidelity | Meaning |
|---|---|
| `itemized` | Built from a document showing full detail (a pay stub, an itemized statement). |
| `net-only` | Built from a document showing only a net amount; components are unknown. |
| `synthetic` | Constructed by rule from other data (e.g. an annual payroll true-up from a W-2). |
| `estimated` | A deliberate approximation, with a `note` explaining the basis. |
| `manual` | Entered by hand from a source not processed by an importer. |

**Tags** (`#tag`) mark cross-cutting classifications that apply regardless of category, drawn from the controlled vocabulary. Typical uses are tax-relevant flags (`#deductible-charitable`, `#deductible-medical`), reimbursement tracking (`#reimbursable`, `#reimbursed`), and marking entries within a known data gap (`#gap`).

**Links** (`^link`) group transactions that are parts of one real-world event across different importers.

| Link | Groups |
|---|---|
| `^pay-<employer>-<YYYY-MM-DD>` | A paycheck, its deposit(s), and its retirement contributions |
| `^xfer-<id>` | Both sides of a transfer between household accounts |
| `^tax-<year>-<jurisdiction>-<seq>` | Payments and refunds associated with a specific filing |
| `^trade-<id>` | A trade and its related cash movement, if imported separately |

#### Document references

Source documents connect to the ledger at two levels, both through document identifiers.

At the **transaction level**, every generated transaction carries `import-id` (the exact extracted records it came from) and `source-doc` (the registered documents those records were extracted from). Following `source-doc` into the registry gives the document's description, provenance, and file location.

At the **account level**, every registered statement covering an account is represented by a generated entry in `ledger/generated/documents/`, dated at the statement period end, so each account lists its supporting statements chronologically:

```beancount
2026-03-31 custom "statement" Assets:Bank:Ally:Checking "d-3fa29c0be1d84a77"
```

Native Beancount `document` directives, which point at file paths, are not used in the versioned ledger, because the ledger must validate on machines without raw files. Tooling may generate them into a local, unversioned include when raw files are present, for viewers that display attached documents.

The full chain from any ledger entry to its source is therefore: ledger entry → `source-doc` → registry record → `path` → raw file.

### 9.6 Clearing accounts

Each importer posts only to the account its document describes. The other side of each transaction is either an ordinary income or expense account (chosen by categorization rules) or a clearing account. Clearing accounts hold money "in flight" between two independently imported documents. A clearing account's balance should return to zero once both sides are ingested; any residual balance is a visible signal of missing or mismatched data.

#### Transfers between household accounts

A movement between two household accounts (checking to savings, checking to a credit card payment, checking to brokerage) appears in both institutions' data. Each side is imported independently against `Assets:Clearing:Transfers`. A matching step pairs the two sides (by amount, date proximity, and matching rules) and gives both the same `^xfer-<id>` link. Unlinked postings to `Assets:Clearing:Transfers` are unmatched transfers awaiting their other side. Payments to people outside the household (including peer-to-peer payments to friends) are not transfers and go to income or expense accounts.

#### Payroll

Each employer has its own clearing account, `Assets:Clearing:Payroll:<Employer>`. Whether pay stubs are available for an employer, and for what date ranges, is recorded in `config/employers.yaml`.

**Employers with pay stubs** (`fidelity: "itemized"`). Each pay stub produces one transaction: gross earnings credited to `Income:Salary:<Employer>` (and `Income:Bonus`, `Income:Imputed` as itemized), each tax withholding debited to its tax expense account, each deduction debited to its payroll expense account, and the net deposit(s) and employee retirement deferrals debited to the employer's clearing account. Stub line labels are mapped to ledger accounts through the per-employer label map in `config/employers.yaml`. The stub's year-to-date figures are recorded as `ytd-*` metadata.

The bank deposit, imported from the bank's own data, moves the net pay out of clearing into the bank account. The retirement contribution, imported from the retirement plan's data, moves the deferral out of clearing into the retirement account. Employer matches appear in the plan's data and are credited to `Income:Benefits:<Employer>:401k-Match`. All of these share the paycheck's `^pay-` link. For a stubbed employer, the clearing account returns to zero within days of each pay date.

**Employers without pay stubs** (currently, all of `spouse`'s employers). Bank deposits and retirement contributions are still imported from their own sources and still move money out of the employer's clearing account, so during the year that clearing account carries a growing negative balance representing net pay received but not yet characterized. These entries are `fidelity: "net-only"`.

Once the year's W-2 for that employer exists in the tax record, a **synthetic true-up transaction** is generated, dated December 31 of that year, with `fidelity: "synthetic"` and `derived-from` and `tax-doc` metadata citing the W-2. It credits `Income:Salary:<Employer>` with the W-2's Medicare wages (box 5), debits each tax account from the corresponding W-2 boxes (federal withholding box 2, Social Security box 4, Medicare box 6, state box 17, local box 19), debits the clearing account by the amount needed to return it to zero for that year, and posts any remaining difference to `Expenses:Payroll:Unitemized:<Employer>`. If a corrected W-2 (W-2c) exists, the latest version is used.

This construction has known limits that every consumer of the data must respect. Recorded salary for un-stubbed employers equals Medicare wages rather than true gross pay, so pre-tax cafeteria-plan deductions (such as health premiums) are invisible on both the income and expense sides. The unitemized residual approximates post-tax deductions plus any non-cash imputed income. A large or negative residual indicates missing or misattributed deposits rather than a real expense and is reported as a data quality issue. During a year whose W-2 has not yet arrived, un-stubbed income should be described as "net pay received to date", taken from the clearing account balance, rather than as salary.

If no W-2 is ever obtained for an un-stubbed employer-year, no true-up is generated, the clearing balance remains, and the gap is recorded in configuration.

### 9.7 Balance assertions

Every statement closing balance in T1 produces a generated `balance` assertion for the account (and, for investment accounts, one per held commodity), carrying the statement's `source-doc`. Beancount checks balance assertions at the **start** of the given day, so a statement closing balance as of date D is asserted on date D+1.

Balance assertions on a parent account include its subaccounts, so a single statement total can verify an account that is split into leaves.

**Waiver.** Some accounts have no source document that states a closing balance — typically an account fed only by an aggregator (§7), whose payloads transmit transactions but never a printed period-end total. Such an account is recorded in `config/accounts.yaml` with `balance-assertions: waived` and a **required** `reason` explaining why no balance source exists. The waiver is per account, never global, so that the set of unverifiable accounts stays a deliberate, enumerable list rather than an accident of provenance.

A waiver is a statement about verification, not about the data's usefulness: transactions on a waived account are still imported, still carry provenance, and still net against clearing accounts. What is lost is the independent check that the transaction stream is *complete*, which is precisely what a balance assertion catches. The derived data-quality table (§12) must therefore report every waived account alongside accounts whose assertions pass or fail, and no output may describe a waived account as reconciled. If a statement later becomes available for a waived account, the waiver is removed in configuration and the assertion is generated like any other.

### 9.8 Investments

Securities are declared as Beancount commodities with metadata for name, security type, and asset class. Purchases are recorded as lots with cost basis and acquisition date. Each account's booking method (how lots are relieved on sale) is configured to match the method the institution actually uses, so ledger cost basis agrees with institution-reported basis. Reinvested dividends are recorded as income plus a purchase. Realized gains post to `Income:Invest:Gains`; their short-term and long-term character, and wash-sale adjustments, are taken from the 1099-B in the tax record, which is authoritative for tax purposes.

Security prices are generated as `price` directives from statement holdings (`price-source: "statement"`) and optionally from market data (`price-source: "market"`), stored under `ledger/generated/prices/`.

### 9.9 Ownership

Every account belongs to one of the household's people, or to them jointly, and that fact is recorded as metadata rather than encoded in the account name: an account's ownership can change over time, and renaming it would rewrite history.

Every account's `open` directive carries `owner` (`self`, `spouse`, or `joint`), mirroring `config/accounts.yaml`. A transaction may carry its own `owner` when it differs from the account's — a payment made from a joint account by one person, for example.

The system records **who holds an account**, which is an observable fact, and does not classify property as marital or separate, trace the character of contributions, or allocate appreciation between portions of an account. Those are legal determinations that depend on jurisdiction and judgment; a household that needs them must decide them outside this system, from the dated facts the ledger does record.

### 9.10 Physical assets and purchases

A physical asset of tracked value (a house, a vehicle) is declared as its own commodity and held as one unit in `Assets:Property:<Asset>:Basis` at its purchase cost, with capital improvements recorded in USD in `Assets:Property:<Asset>:Improvements` so that total cost basis is the sum of the two. Its valuation history is a series of `price` directives with `price-source` indicating appraisal, assessment, or estimate, each citing its `source-doc` where one exists. Any associated loan is a liability, and each loan payment is split into principal (reducing the liability), interest (an expense), and escrow components.

Ordinary purchases remain expenses. Items worth remembering individually carry metadata such as `warranty`, `serial`, and a `source-doc` reference to the registered receipt. An item is promoted to an asset account only if its value is to be tracked over time.

### 9.11 Coverage and opening balances

Each account has a coverage start date (the earliest date for which registered documents exist) recorded in its configuration entry. An opening balance is recorded at that date against `Equity:Opening-Balances`, taken from the first available statement; for investment accounts this includes the lots held at that date with their reported cost basis. Periods within an account's lifetime for which no documents are available are recorded as gaps in configuration, and any entries constructed to bridge a gap are tagged `#gap` and carry an appropriate fidelity.

**Amended 2026-10-17 — the queue must be answerable.** §9.11 described recording
coverage gaps but gave no mechanism for any other finding class, so every non-gap
finding would be re-derived forever and the queue's real failure mode became the one
genuinely new item arriving into a list nobody reads any more. `config/review.yaml`
generalizes the gap record to all findings: each entry names `account`, `check`,
`key` (a stable identity for the finding — an interval, a date pair, a record id) and
a `reason`. An entry with a reason suppresses that finding; an entry whose reason is
`unexplained` does not, so generating the answer sheet cannot silence the questions.
`pf review` prints open findings grouped by check with the remedy each one needs;
`pf review --template` appends unanswered ones without touching existing answers.
Suppression is applied by `audit`, and the count of acknowledged findings is reported
so that "quiet" can never be mistaken for "nothing has been looked at yet".

### 9.12 Categorization

The counterparty account for ordinary income and spending is chosen by rules in `config/rules/`, matched against T1 fields (raw description, amount, account). Transactions no rule matches go to `Expenses:Uncategorized` or the corresponding uncategorized income account. Corrections to individual transactions are expressed as overrides keyed by `import-id` in `config/overrides/`. An agent may propose categories, but a proposal only takes effect once recorded as a rule or override, so that regeneration reproduces it.

**The rule file format.** The section originally named rules without defining them, which left the first implementation free to invent a convention; the format is now specified here and implemented in `src/personal_finance/rules.py`.

`config/rules/rules.yaml` holds two ordered lists. `rules:` choose a counterparty account; `transfers:` mark a movement to another household account, which posts against `Assets:Clearing:Transfers` per §9.6.

```yaml
version: 1
rules:
  - id: groceries                # required: names the rule in reports and logs
    match:                       # at least one condition; all must hold
      account: example-checking  # account slug
      description-contains: CORNER GROCERY
    into: "Expenses:Food:Groceries"
    tags: [reimbursable]         # optional, from the tag vocabulary
transfers:
  - id: to-savings
    match: {account: example-checking, description-contains: TRANSFER TO SAVINGS}
    transfer: example-savings    # the other household account's slug
```

Matchable fields: `account`, `institution`, `doc-type`, `description-regex`,
`description-contains`, `merchant-contains`, `website-contains`,
`category-level-1`, `category-level-2`, `direction` (`inflow`/`outflow`),
`amount-is`, `amount-between`, `amount-under`, `amount-over`, `currency`,
`payment-channel`, `trade-kind`, `liability-type`. The amount conditions compare
**magnitude**, not sign: `direction` is the condition for sign, and a rule reading
"between 10 and 20" means size. Making every amount test carry a sign would mean
a rule for spending and a rule for refunds that neither author expects.

Three rules govern how they are read:

- **First match wins, in file order.** Precedence by specificity is more elegant and worse in practice: it makes a rule's effect depend on the entire set of other rules, so adding one can silently change what another matches. Order is visible in the file.
- **An unknown match field is a hard error.** A condition the implementation does not recognize would be silently ignored, making the rule match far more than its author intended.
- **An unmatched transaction is not an error.** It goes to the uncategorized account and is reported. Refusing to generate would mean a household could not see their ledger until every merchant in existence had a rule.

`config/overrides/overrides.yaml` holds per-record corrections keyed by
`import-id`, and takes precedence over every rule. An override may redirect a
record (`into:`) or suppress it entirely (`ignore: true` with a `reason:`) —
suppression is how a household says "this row is real but has no ledger
consequence" without editing generated output.

```yaml
version: 1
overrides:
  - import-id: "example-checking:txn-odd"
    into: "Expenses:Gifts:Charitable"
    reason: one-off donation the merchant name does not reveal
```

Every generated entry records how its counterparty was chosen, in
`classified-by`, so a reader can tell a decision from a default without
re-running the matcher.

---

## 10. Tier 2-T: The tax record

### 10.1 Three views of tax truth

The ledger records what happened. The tax record holds two further views that are kept distinct from it and from each other: **reported** (what each filed return, original or amended, said), and **on record** (what IRS transcripts show the IRS received, from the household and from third parties). Questions about taxes should state which view they are answered from.

### 10.2 Structure

The tax record is stored as YAML under `data/tax/<YYYY>/`, one directory per tax year. Every element of the tax record cites the registered document(s) it was transcribed from by document identifier.

`year.yaml` records the filing status and any notes for the year.

`income-docs/` holds one file per information return received from a third party: W-2, W-2c, 1099-INT, 1099-DIV, 1099-B, 1099-R, 1099-NEC, 1099-G, 1098, 1098-E, 1095, and others. Each records the issuer, the recipient (`self` or `spouse`), the date received, its `source-doc`, any income document it supersedes (for corrected forms), and its field values.

`filings/<jurisdiction>-<seq>/` holds one directory per filed return, where jurisdiction is `federal` or a state or locality slug and seq is `0` for the original and `1`, `2`, ... for successive amendments. Each filing directory contains a `filing.yaml` and one YAML file per form or schedule in that return. `filing.yaml` records the kind (`original` or `amended`), the sequence number, the filing it supersedes, the filed date, the acceptance date and status (`accepted`, `rejected`, `pending`), the refund or balance due, the reason for any amendment, the `source-doc` of the filed return, and the list of income-doc identifiers that the filing incorporated.

`transcripts/` holds structured transcriptions of IRS account transcripts and wage-and-income transcripts, each citing its `source-doc`.

### 10.3 Amendments

Each amended return is stored as a **complete snapshot** of the return as corrected, not as a patch to the original. The 1040-X itself is also stored as a form within the amended filing, preserving its original, net change, and corrected columns. The original filing is never altered. The **current** filing for a year and jurisdiction is the accepted filing with the highest sequence number.

Because each filing lists the income documents it incorporated, the record directly shows which documents were missing from an original return and were added by amendment.

### 10.4 Fields and cross-year concepts

Form fields are stored with a canonical field code (`box1`, `box12.D`, `line11`, `line1a`), the label as printed on that year's form, the form revision year, and the value. Line numbers and labels change from year to year, so questions that span years go through `reference/tax-concepts.yaml` (tracked by the public repository), which maps stable concept names (such as `agi`, `total-wages`, `total-tax`, `taxable-interest`, `capital-loss-carryover`, `roth-basis`, `nondeductible-ira-basis`) to the specific form and field code for each tax year. That map describes forms, not the household, so it is public.

### 10.5 Identifiers

Tax record identifiers take the form `<year>:<doc-type>:<issuer-slug>:<recipient>[:<n>]` for income documents (for example, `2024:w2:acme:spouse`) and `<year>:filing:<jurisdiction>:<seq>` for filings (for example, `2023:filing:federal:1`). These identifiers are what the ledger's `tax-doc` and `derived-from` metadata cite. They are distinct from document identifiers: a tax record identifier names a logical tax document, while its `source-doc` names the registered file it was transcribed from.

### 10.6 Connection to the ledger

Tax payments, estimated payments, and refunds are ledger transactions linked to their filing with `^tax-<year>-<jurisdiction>-<seq>` and `tax-doc` metadata. A refund that is expected but not yet received may be recorded as a receivable in `Assets:Receivable:Tax:<Jurisdiction>` and cleared when it arrives. Synthetic payroll true-ups cite their W-2 (§9.6). Beyond these references, the tax record and ledger do not copy data from each other; reconciliation between them happens in the derived tier.

---

## 11. Configuration

Personal configuration, in `data/config/`, is where all human judgment about the household's data lives. It is versioned in the private repository, and commit messages for configuration changes should explain the decision. Non-personal reference material (vocabularies, the tax concept map, account naming conventions) lives in `reference/`, tracked by the public repository.

`household.yaml` records the two people (`self`, `spouse`), filing status by year, and any other household facts that affect interpretation.

`accounts.yaml` is the account registry. Each entry records the account's slug, ledger account name, institution, type, last four digits, owner (`self`, `spouse`, or `joint`), tax treatment (`taxable`, `pretax`, `roth`, `hsa`, `none`), opened and closed dates, coverage start date, known gaps, the booking method for investment accounts, and whether balance assertions are `asserted` or `waived` with the reason for a waiver (§9.7).

`plaid.yaml` maps aggregator identifiers to this household's account slugs: each item (one linked institution) records its item identifier and institution, and each of its accounts records the aggregator's own account identifier alongside the local `accounts.yaml` slug it corresponds to. Aggregator identifiers are relationship-revealing and so are private configuration like everything else here, but they are **not** credentials: API keys, secrets, and access tokens live outside both repositories and are never stored in `data/config/`, because the private repository's history is meant to be readable and diffable, and a token in git history is a token to rotate. The tooling reads credentials from the environment or from a file outside the repository tree, and nothing in this system writes them into a versioned file.

`employers.yaml` records each employer's slug, which person it employs, the date ranges for which pay stubs are available, and the per-employer mapping from printed pay stub labels to ledger accounts. Payroll providers rename line items over time, so the label map accumulates every label variant seen.

`rules/` holds categorization rules and transfer matching rules; `overrides/` holds per-record corrections keyed by `import-id`, including instructions to ignore a record (with a reason). Both formats are specified in §9.12.

---

## 12. Tier 3: Derived data

### Nature

Derived data is computed entirely from the registry, T2, configuration, and reference material. It is never edited, is not versioned in either repository, and can be deleted and rebuilt at any time. Each build records a manifest stating the private data repository commit and public repository commit it was built from, the build time, and the tool versions used, so that any figure in a derived table can be tied to the exact state of the authoritative data and code. Derived data is stored in an embedded analytical database and/or columnar files suitable for modeling and visualization tools; the specific engine is an implementation choice.

### Tables

The derived tier is expected to provide at least the following. Additional tables may be added freely as long as they follow the nature described above.

**Documents.** The registry as a table, one row per document, including whether its raw file is present and verified on the current machine, with join keys to every ledger entry and tax record element that cites it. This is the table through which analysis moves from a ledger entry to its source file.

**Balances and valuation.** Daily balances for every account and commodity in units and at cost; daily market valuations using the most recent price on or before each date, with the age of the price used; and a net worth series broken down by owner, asset class, tax treatment, and institution.

**Holdings.** Current and historical lot-level holdings with acquisition date, cost, label, and unrealized gain.

**Flows.** Monthly cash flow by category; per-account investment flows separating contributions, withdrawals, income, realized gains, and market change.

**Payroll.** Annual payroll per employer and person: gross (or Medicare wages, for synthetic years), each tax, each deduction category, net, and the fidelity of the year's data.

**Tax.** Flattened form fields for every filing version; concept values per year per filing version (via the tax concept map), with a view of current filings; and the IRS transcript figures in the same shape.

**Reconciliation.** Ledger payroll versus W-2 per employer-year; ledger interest, dividends, and gains versus 1099-INT, 1099-DIV, and 1099-B per payer-year; ledger tax payments and refunds versus filings; filed figures versus IRS transcript figures; and income documents absent from each year's original filing.

**Data quality.** Balance assertion results; unmatched transfer clearing items; non-zero payroll clearing balances for stubbed employers, and residuals for synthetic true-ups; coverage gaps by account; the proportion of entries at each fidelity level by year; uncategorized transactions; stale prices; and registered documents that are missing, altered, or lost.

---

## 13. Invariants

The data is considered healthy when all of the following hold. Ingestion should not finish successfully while any is violated, unless the violation is explicitly acknowledged in configuration.

Every file in `raw/` has a registry record, and every registry record not marked `lost` has its file present at its recorded path with a matching hash. Every registered document has exactly one extraction whose recorded hash matches the registry, and every extraction satisfies its document's internal totals. Every `source-doc` value anywhere in the ledger or tax record resolves to a registry record. Every T1 transaction record maps to exactly one ledger transaction via `import-id`, or is explicitly ignored by an override, and no `import-id` appears twice. Beancount's own checks pass, including every balance assertion, on a machine with no raw files present, except for assertions on accounts whose balance source is explicitly waived in configuration (§9.7). Every posting to `Assets:Clearing:Transfers` is linked to its other side or is reported as unmatched. Every stubbed employer's payroll clearing account returns to zero after each pay period, and every stub's year-to-date figures agree with the ledger's running totals for that employer and year. Regenerating `ledger/generated/` from unchanged inputs produces no diff. No full account number or SSN appears outside `raw/`. The public repository tracks no personal data (§5.2).

---

## 14. Guidance for agents

### Agents that ingest data

Never modify, rename, or delete anything in `raw/`. Bring new files in only through registration from `inbox/`, and write complete registry records, including a clear `description` and enough `retrieval` detail to obtain the document again. Keep extraction faithful and free of judgment. Express every judgment (a category, a match, an ownership classification, an ignored record) in configuration rather than in generated output, and regenerate rather than hand-edit. When data is unavailable, record the gap and mark affected entries with the correct fidelity rather than estimating silently. Commit each ingestion run to the private repository with a descriptive message. When a situation is not covered by this document, stop and ask, or propose an update to this document, rather than inventing a convention.

### Agents that change code

Code changes, which are committed to the public repository, never touch `data/`. Do not copy real values from the data into code, comments, tests, commit messages, or issues; build tests on synthetic fixtures. Format-specific parsing logic belongs in code; anything that identifies the household's specific accounts, employers, or payees belongs in private configuration.

### Agents that analyze data

Use derived tables for figures and trends, the ledger for transaction-level detail, the tax record for reported values, and the registry to explain or locate the source of any figure. Check that the derived build corresponds to the current commits before relying on it.

State which view of the truth an answer comes from: what happened (ledger), what was reported (filings, and which filing version), or what the IRS has on record (transcripts). When answering about a year with amended returns, say whether the original or current filing is used.

Surface fidelity caveats whenever they affect an answer. In particular, `spouse`'s income is recorded from deposits and W-2s rather than pay stubs, so it reflects Medicare wages rather than true gross pay, its deductions are not itemized, and in years whose W-2 has not arrived it exists only as net pay received.

Do not copy sensitive identifiers into chat output, notes, or derived data.

---

## 15. Glossary

**Clearing account:** an asset account holding money in transit between two independently imported documents; it should net to zero when both are ingested.
**Document identifier:** `d-` plus the first 16 hex characters of a raw file's SHA-256 hash; the only way the system refers to a source document.
**Document registry:** the versioned catalog of every raw file, recording identity, provenance, location, and history.
**Fidelity:** how completely a ledger entry reflects the underlying reality (§9.5).
**Import-id:** the T1 record identifier(s) a ledger entry was generated from.
**Registration:** bringing a file from the inbox into `raw/` and creating its registry record.
**Synthetic entry:** a ledger entry constructed by rule from other data rather than transcribed from a document.
**Tax record identifier:** the identifier of a logical tax document or filing, distinct from the document identifier of the file it was transcribed from.
**True-up:** the annual synthetic payroll entry for an un-stubbed employer, derived from its W-2.

---

## 16. Amendments

This document is the contract, and implementations are not supposed to invent conventions (§14). Recording what changed here, and why, is what keeps that rule enforceable rather than aspirational.

### 2026-10-15 — tooling bootstrap

Made at the same time as the first implementation scaffold (`src/`, `schemas/`, `reference/`), which surfaced three gaps the original text left open.

- **§4, §9.2 — `ledger/accounts.beancount` is generated.** The layout listed it outside `generated/` while §9.3 made `config/accounts.yaml` the source of account names, leaving it ambiguous which was authoritative. Resolved in favor of configuration: the file is derived output that happens to live beside `main.beancount` for readability.
- **§6.4, §7, §11 — aggregator responses as raw documents.** The original text enumerated downloaded files (CSV, OFX/QFX, PDF) and had no model for a source that delivers cursor-based deltas rather than documents. Added: one immutable raw document per fetch, the cursor recorded on the registry record, and `plaid-*` document types in the vocabulary. Also added `config/plaid.yaml` for aggregator-to-account mapping, and stated explicitly that credentials never enter either repository.
- **§9.7, §13 — per-account balance-assertion waiver.** Aggregator payloads carry no period-end balance, so an account fed only that way cannot produce the assertion §13 demanded of every account. Added an explicit, per-account waiver with a required reason, scoped the invariant to it, and required the data-quality table to report waived accounts so the loss of verification stays visible.

Deliberately **not** changed: the operating currency remains USD (§9.1), and the household remains two people, `self` and `spouse` (§1). Reusing this repository for a different currency or household shape means amending those sections first.

### 2026-10-15 — marital property removed from scope

The original specification named marital-versus-separate tracing as one of two cross-cutting requirements, and built three mechanisms for it: a balance assertion anchored on the marriage date (§9.7), `"premarital"` lot labels (§9.8), and a `character` marker on inflows with a default that inferred it from the date (§9.9). All three are removed, along with the `ownership` classification, the §12 tracing table, and the household's marriage date.

The reason is that the ledger's job is to record what happened, and the character of a contribution is a legal conclusion rather than an observation. The §9.9 default in particular — an unmarked post-marriage inflow is presumed marital — put a presumption into generated output, which is the same failure §2 forbids for amounts: nothing may be inferred silently. Removing the layer means the ledger is purely financial, and reasoning about a period of life becomes a dated query against facts that are all still recorded.

What is preserved: acquisition dates on lots, dated balance assertions on every account, and `owner` on accounts and transactions. The two-person household remains, because tax documents, payroll routing, and per-person attributes such as HSA limits are individual — that is identity, not marital status.

What a household that needs tracing would have to restore: §9.9's classification and its §11 configuration fields, the marriage-date assertion in §9.7, the lot label in §9.8, and an allocation method for the §12 table. The dated facts are in the ledger either way, so the restoration is additive and does not require re-ingesting anything, provided the raw statements that bracket the date were kept.

### 2026-10-15 — registration split into two phases

§6.2 described registration as a single act that moved a file into `raw/` "under its canonical name" while also requiring a complete record including description, institution, and accounts. Those cannot both happen at once: the canonical path is built from judgment, and a hash supplies none of it.

Rewritten as identification followed by finalization. Phase one moves the file to `raw/_inbox/<doc-id>.<ext>` — a name derived only from content — and writes a record whose judgment fields are explicit markers. Phase two, which refuses to run while any marker remains, computes the §6.5 name, moves the file, and logs the move in `history` under the allowance §6.4 already grants to `path`. §6.5 now names the staging location.

The practical reason is the same one behind every other "gaps are explicit" rule in this document: an unattended pass over a few hundred downloaded statements should be safe, and it is only safe if the files it cannot yet classify stay visibly unclassified rather than being filed under a confident-looking guess.

### 2026-10-15 — the rule and override file format is specified

§9.12 said categorization came from rules in `config/rules/` and corrections
came from overrides in `config/overrides/`, and then stopped. That is not a
specification: it names a mechanism with no syntax, so the first implementation
to need one would have to invent it and the document would immediately disagree
with the code.

The format is now written into §9.12 and implemented in
`src/personal_finance/rules.py`, with schemas at `schemas/config-rules.schema.json`
and `schemas/config-overrides.schema.json`.

Two choices are worth recording because they are not the obvious ones. First
match wins in file order rather than most specific match: specificity precedence
reads better and makes every rule's behavior depend on the whole set, so adding
a rule can silently change what an unrelated one matches. And an unknown match
field is a hard error rather than ignored, because an ignored condition widens a
rule quietly — the transactions it then swallows look categorized and are not.

Generation also now opens accounts that a rule names but `config/accounts.yaml`
does not declare, into `ledger/generated/openings/`. The name still comes from
configuration, so nothing is invented, but the alternative was refusing to
generate a ledger until a household had transcribed every expense account by
hand. The report says which accounts were auto-opened so the tree stays
something one can decide to make explicit.

### 2026-10-15 — source hierarchy added (§7.1)

The specification described what `raw/` holds but never said which source to
prefer when the same data is available several ways, or whether a program-made
file counts as a source document. Both gaps became load-bearing at once: a
migration of a few hundred historical files was proposed, and the corpus turned
out to be roughly half institution-served originals and half files an agent had
assembled by paginating web reports and extracting text from rendered pages.

Added §7.1: API > native export > official document > scrape, and the rule that
**only institution-served originals enter `raw/`**. Derived artifacts are
re-acquired from the source or recorded as gaps, never imported — because a
derived file's provenance terminates in unspecified code, and its errors are
internally consistent and therefore invisible.

Also corrected §7's claim that aggregator payloads carry no balance. Some do
carry a *current* balance; what they do not carry is a *period-end* balance,
which is the thing §9.7's assertion needs. The waiver rationale survives; the
sentence did not.

The per-institution decisions and their evidence are deliberately not in this
document: naming which institutions a household banks with is a Rule 1
disclosure, and it is disclosure by *selection* rather than by content, which no
pattern-matching guard catches.

### 2026-10-15 — §8.1: sources with no identifier and sources with no total

Prompted by reading two institutions' actual export formats rather than assuming
them. One common spreadsheet export carries neither a per-row identifier nor any
balance column, which means the two guarantees §8 and §9.7 lean on — stable
identity across re-acquisition, and a total to check against — silently do not
hold for that source.

Written down because the failure is invisible: a re-export that reformats a
description yields new identifiers for old transactions, the ledger books each
twice, and everything still balances. And because "no total to check" must not be
recorded as a failed check, which is why §8's gate distinguishes a claim that did
not hold from a claim that was never made.

Also states the limit explicitly: pairing two documents to invent a period-end
balance the institution never published is estimation, and the printed statement
is the source if that number is wanted.

### 2026-10-16 — the unattended pipeline: triage, audit, and secrets

Building the cron entrypoint surfaced three things the specification described but did not connect.

- **§6.2 — registration's two phases needed an automatic middle.** The specification requires judgment fields be filled before a document is usable, and forbids guessing them. It did not say how a document whose answers are *derivable* — type from the format that parsed it, period end from what is printed, account from its own reference mapped through configured last-four — gets those answers without a person. Added `pf triage`: it fills what the document or configuration already answers, finalizes what becomes complete, and leaves genuinely undecided fields marked and reported. Deriving a period start from a *different* document remains forbidden; §8.1's rule applies, and the registry schema no longer requires `period-start` on statements.
- **§7.1 — quarantine became the acknowledgement mechanism.** §13 permits a violated invariant when the violation is explicitly recorded, and quarantine is that record. Three consequences were not stated and now are: a quarantined document is excluded from the balance chain as well as from generation, because a check that can never go green is a check that gets ignored; a document no format can classify is quarantined rather than left failing every run; and a record's *well-formedness* is independent of its data's trustworthiness, so triage repairs quarantined records' fields.
- **§9.11 — a recorded coverage gap stops being a finding.** The section asked for gaps to be written down rather than worked around, without saying what writing one down should accomplish. Added `config/gaps.yaml`: `pf audit --record-gaps` writes detected holes with `reason: unexplained`, and an explained gap is not re-reported. Suppression is per gap, never per account.
- **§5.7 — secrets.** Added the section. Credentials live in `data/secrets/env`, mode `0600`, ignored by the private repository; configuration names the variable and never holds the value; a missing secret is a loud state, not a skipped tier. The file is not encrypted, and §5.7 states why: the repository already holds plaintext SSNs on the same disk, and an unattended job can only open encrypted material with the key stored beside it.
- **§13 — contradiction resolution needs evidence, not order.** Two documents disagreeing about one date must quarantine at least one, and choosing by sort order makes the surviving number arbitrary and permanent. The rule is now: prefer the document that verified its own figures, then the later retrieval (§6.4), and if neither separates them hold out **all** of them — a visible gap beats a silent guess.
