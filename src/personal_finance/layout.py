"""The data/ tree, as data.

DATA_ARCHITECTURE.md §4 draws the tree; this encodes it so that `pf bootstrap`
can create it, `pf status` can report on it, and a test can assert that the
three agree. Keeping the layout in one place is what stops the bootstrap and the
specification from drifting apart.

Each entry is either a directory name (ending in "/") or a file. File contents
are templates: they are written only when absent, so a re-run never clobbers a
human's edits.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Entry:
    path: str  # relative to the data root; trailing "/" means a directory
    description: str = ""
    content: str | None = None
    #: Directories that the private repository must NOT track (§5.1).
    gitignored: bool = False


@dataclass(frozen=True)
class Layout:
    entries: tuple[Entry, ...] = field(default_factory=tuple)

    @property
    def directories(self) -> tuple[str, ...]:
        return tuple(e.path for e in self.entries if e.path.endswith("/"))

    @property
    def files(self) -> tuple[str, ...]:
        return tuple(e.path for e in self.entries if not e.path.endswith("/"))

    def ignored_dirs(self) -> tuple[str, ...]:
        return tuple(e.path for e in self.entries if e.gitignored)


# The .gitignore for the *private* repository. §5.1: raw files, the inbox, and
# derived output are backed up but never versioned; everything else under data/
# is authoritative text and must be versioned.
DATA_GITIGNORE = """\
# Private data repository — ignore rules.
#
# Raw files are binary, large, immutable, and the most sensitive content in the
# system: git adds nothing for them and their protection is the backup required
# by DATA_ARCHITECTURE.md §5.4, not version control. The same reasoning covers
# the inbox drop zone and derived build output.
#
# Everything else under data/ — documents/, extracted/, config/, ledger/,
# tax/ — is authoritative text and IS versioned. Do not add exceptions here
# without reading §5.1 first.

inbox/
raw/
derived/

# Credentials live in `data/secrets/env` and are ignored here (§5.7). They are
# never committed to either repository: the public one ignores `data/` entirely,
# and this rule is what keeps the private one from tracking them. `pf secrets
# check` asks git whether anything under secrets/ is actually tracked, because an
# ignore rule is not proof that nothing was committed before it existed.
secrets/
logs/
*.pem
*.key
*access_token*
*plaid_token*
.env

# Editor and OS noise
.DS_Store
*.swp
*~
"""

README_DATA = """\
# Household financial data — private repository

This directory is a **private** git repository nested inside the public
`personal-finance` working tree, which ignores it entirely. It holds the
household's authoritative financial record.

Read `../DATA_ARCHITECTURE.md` before touching anything here. The rules that
bite hardest:

- **Never modify, rename, or delete anything in `raw/`.** New files enter only
  through registration from `inbox/`.
- **Generated output is regenerated, never hand-edited.** Corrections are
  configuration changes.
- **No full account numbers or SSNs outside `raw/`.** Accounts are named by
  slug and last four; people are `self` and `spouse`.
- **This repository gets no third-party remote.** If it has one at all it is a
  bare repository on the household NAS (§5.3).

## Layout

| Path | Tier | Versioned |
|---|---|---|
| `inbox/` | — | no |
| `raw/` | T0 | no, backed up only |
| `documents/` | R | yes |
| `extracted/` | T1 | yes |
| `config/` | C | yes |
| `ledger/` | T2-L | yes |
| `tax/` | T2-T | yes |
| `derived/` | T3 | no |

## Committing here

Every ingestion run, configuration change, or manual ledger edit is its own
commit, with a message that explains the *decision*, not just the diff.
"""

CONFIG_README = """\
# Configuration (tier C)

All human judgment about this household's data lives here: which account a
transaction belongs to, whether an employer has stubs, what a pay-stub label
means, which records to ignore.

Because judgment lives here and nowhere else, regenerating the ledger from
these files plus the extractions reproduces it exactly (§2). A correction made
by hand in `ledger/generated/` is a defect — it will be erased on the next run.

| File | Holds | Spec |
|---|---|---|
| `household.yaml` | the two people, filing status, currency, jurisdictions | §11 |
| `accounts.yaml` | the account registry, and the ledger account tree | §11, §9 |
| `employers.yaml` | employers, stub coverage, pay-stub label maps | §9.6, §11 |
| `plaid.yaml` | aggregator item and account identifiers | §11 |
| `rules/` | categorization and transfer-matching rules | §9.12 |
| `overrides/` | per-record corrections keyed by import-id | §9.12 |

Anything identifying an institution, employer, or payee is personal data and
must not leave this directory.
"""

LEDGER_README = """\
# Ledger (tier T2-L)

Beancount version 3, operating currency USD (§9.1).

- `main.beancount` — options and includes. Hand-written, stable.
- `accounts.beancount` — **generated** from `config/accounts.yaml` (§9.2).
  Editing it here is pointless; the next regeneration overwrites it.
- `generated/` — produced entirely by ingestion. Never hand-edited.
- `manual/` — entries with no automatable source: opening balances, physical
  assets, one-off adjustments. Each carries `fidelity: "manual"`.

The ledger must validate with no raw files present, so documents are referenced
by document identifier only, never by path (§9.1).

Validate with:

    scripts/pf check --ledger
"""

INBOX_README = """\
# Inbox

Drop zone for new documents. Nothing here is registered, trusted, or backed up.

Registration (`scripts/pf register`) computes each file's SHA-256, leaves
duplicates in place and reports them, moves the file to `raw/_inbox/` under a
name derived from its content hash, and writes a registry record whose judgment
fields — doc-type, institution, accounts, owner, retrieval, description — are
explicit `<UNKNOWN: ...>` markers. Fill those in, then run
`scripts/pf register --finalize` to move the file to its canonical path (§6.5).

`README.md` and `notes.md` in this directory are treated as instructions, not
documents, and are skipped by registration.

Files here are personal data. Do not commit them anywhere, and do not copy their
contents into chat output, notes, or the public repository.
"""

RAW_README = """\
# Raw (tier T0)

Every source document exactly as received. Immutable and append-only (§7).

- Never edit, rename, or delete a file here.
- Files enter only through registration from `../inbox/`.
- Naming is `<institution>/<account-slug>/<YYYY>/<YYYY-MM-DD>_<doc-type>[_qualifier]_<doc-id>.<ext>`
  (§6.5), but the registry's `path` field is what the system relies on; the
  name exists for humans browsing backups.
- This directory is **not** in git. Its protection is the backup required by
  §5.4, which must include at least one copy outside the NAS.
"""

DERIVED_README = """\
# Derived (tier T3)

Computed tables for analysis and visualization. Disposable: delete it and
rebuild at any time (§12).

Every build writes a manifest naming the private and public repository commits
it was built from, so any figure can be tied back to an exact state of the
authoritative data.
"""

DOCUMENTS_README = """\
# Document registry (tier R)

One YAML record per registered raw file, at `<YYYY>/<doc-id>.yaml` where the
year is the document's own date (§6.4).

The registry is what lets the system detect missing files, verify restored
ones, and remember documents that were lost — because it is versioned here
while the files themselves are not (§5.5).

After registration only `status`, `supersedes`, `description`, `path`, and
`history` may change, and every change appends a dated entry to `history`. A
document whose file cannot be recovered is marked `lost`, never deleted.
"""

EXTRACTED_README = """\
# Extracted (tier T1)

One JSON file per registered document, at `<YYYY>/<doc-id>.json` (§8).

Extraction is transcription, not interpretation: what the document says, in the
document's own terms, minus full account numbers and SSNs. No categorizing, no
account selection, no reconciling here. Raw descriptions and labels are kept
verbatim; normalized forms are stored alongside, never in place.

Each extraction is checked against the document's own internal totals and is
not ingested further if it fails.
"""

TAX_README = """\
# Tax record (tier T2-T)

What was *reported* (filings, with amendment chains) and what the IRS has *on
record* (transcripts). Both are kept distinct from the ledger and from each
other, and never merged (§10.1).

    <YYYY>/
      year.yaml
      income-docs/     one file per information return
      filings/         <jurisdiction>-<seq>/ per filed return
      transcripts/     IRS account and wage-and-income transcripts

An amended return is a complete snapshot, not a patch; the original is never
altered (§10.3).
"""

RULES_README = """\
# Categorization and matching rules

Rules choose the counterparty account for ordinary income and spending, matched
against T1 fields (§9.12), and pair both sides of a household transfer (§9.6).

An agent may propose categories, but a proposal takes effect only once recorded
here or in `../overrides/`, so that regeneration reproduces it.
"""

OVERRIDES_README = """\
# Overrides

Per-record corrections keyed by `import-id` (§9.12), including instructions to
ignore a record — always with a reason, because an unexplained ignore is
indistinguishable from data loss.
"""

#: Comment-only file that keeps an include glob resolvable on an empty ledger.
#: Beancount treats a glob matching no file as an error, not as an empty set.
LEDGER_PLACEHOLDER = """\
; Placeholder so that main.beancount's include glob for this directory matches
; at least one file. Beancount errors on a glob that matches nothing, and the
; ledger has to validate on a fresh bootstrap, before there is anything here.
;
; Real files may be added freely beside this one. Delete this placeholder only
; once the directory has permanent content, and only together with a run of
; `scripts/pf check --ledger` to confirm the ledger still loads.
"""

LAYOUT = Layout(
    entries=(
        Entry("inbox/", "drop zone for new documents", INBOX_README, gitignored=True),
        Entry("raw/", "T0 raw files, immutable", RAW_README, gitignored=True),
        Entry("derived/", "T3 build output", DERIVED_README, gitignored=True),
        Entry("documents/", "R document registry", DOCUMENTS_README),
        Entry("extracted/", "T1 extractions", EXTRACTED_README),
        Entry("config/", "C configuration", CONFIG_README),
        Entry("config/rules/", "categorization and matching rules", RULES_README),
        Entry("config/overrides/", "per-record corrections", OVERRIDES_README),
        Entry("ledger/", "T2-L Beancount ledger", LEDGER_README),
        Entry("ledger/generated/", "regenerated by ingestion, never hand-edited"),
        Entry("ledger/generated/openings/", "accounts named by rules, not by config"),
        Entry("ledger/generated/transactions/"),
        Entry("ledger/generated/balances/"),
        Entry("ledger/generated/documents/"),
        Entry("ledger/generated/prices/"),
        Entry("ledger/generated/synthetic/"),
        Entry("ledger/manual/", "entries with no automatable source"),
        Entry("tax/", "T2-T tax record", TAX_README),
        Entry(".gitignore", "private repository ignore rules", DATA_GITIGNORE),
        Entry("README.md", "what this repository is and its hard rules", README_DATA),
    )
    + tuple(
        # Beancount errors on an include glob that matches no file, so every
        # globbed directory needs at least one parseable file to exist before
        # there is anything real in it.
        Entry(
            f"ledger/{directory}/_placeholder.beancount",
            "keeps the include glob resolvable on an empty ledger",
            LEDGER_PLACEHOLDER,
        )
        for directory in (
            "manual",
            "generated/openings",
            "generated/transactions",
            "generated/balances",
            "generated/documents",
            "generated/prices",
            "generated/synthetic",
        )
    )
)
