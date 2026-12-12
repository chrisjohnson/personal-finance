# plaid-beangulp

The ingestion front end for this repository: **Plaid → beancount ledger**,
with a small, re-runnable transformation pipeline in between. Connect a bank
once (Plaid Link); every sync appends the bank's raw answer to an
append-only log; everything else — categories, transfer pairs, the ledger —
is **recomputed from that log plus your configuration**, any time, with no
API calls.

Written in plain terms because accounting is not a prerequisite:

- **Ledger file (`.bean`)** — a plain-text list of transactions in the
  beancount format. Every dollar in every transaction appears exactly twice
  (money out of one account, into another), so the file always balances.
- **Plaid** — the service that connects to your bank and hands over the
  transaction history. Sandbox = test banks and fake data; production = your
  real bank.
- **Cursor sync** — Plaid remembers "where we last got to" and only sends
  new rows (plus any corrections to old rows). Safe to run on a schedule.

## The pipeline in one paragraph

1. **Ingest** (`fetch` / `backfill`): every Plaid response is appended,
   verbatim, to an **append-only raw log**
   (`out/raw/<env>/<item_id>/sync-<timestamp>.jsonl`). Nothing in the log is
   ever modified, rewritten, or deleted.
2. **Replay**: the log is folded into the current set of rows — `added`
   inserts, `modified` replaces, `removed` deletes. The fold is
   deterministic: batches replay in (timestamp, sequence) order, so the same
   log always yields the same rows.
3. **Recompute** (`recompute`): rules are applied, transfers are paired, and
   the derived layer is rewritten from scratch —
   `out/derived/<env>/categorized.json` (the dashboard's data source) and
   `out/derived/<env>/ledger.bean`. No API calls.
4. **No-op detection**: if the new ledger is byte-identical to the last
   one, nothing is rewritten and the run reports `no change`.

The consequence you get from this: **change a rule, a category, or an
account mapping, and the entire history re-categorizes itself** on the next
recompute. The raw data is never touched, so the recompute is always
available — that is the whole point.

## What you need

- Python 3.10+ (3.14 tested) and `PyYAML` (`pip install -r requirements.txt`).
- A Plaid account with sandbox and production keys (the trial account is
  fine).
- For validating output: `bean-check` from beancount 3.x (the repository-root
  `.venv` already has one; this app does not need beancount to run).
- Optional, for statement-PDF import (the deep-history path) only:
  `pdfplumber` (`pip install pdfplumber`). Everything else — including the
  whole test suite — runs without it.

## Setup (sandbox first)

1. Put your keys in `apps/plaid-beangulp/.env` (gitignored):

   ```
   PLAID_CLIENT_ID=...
   PLAID_SANDBOX_SECRET=...
   PLAID_PRODUCTION_SECRET=...
   ```

2. Connect a test bank — either in the web app (recommended) or from the
   command line:

   ```
   cd apps/plaid-beangulp
   python3 -m beangulp_plaid --env sandbox sandbox-item
   ```

   This creates a sandbox item at a Plaid test institution with a
   `user_transactions_dynamic` login, which has realistic history.

3. Import the full history into the raw log:

   ```
   python3 -m beangulp_plaid --env sandbox backfill
   ```

   `backfill` runs `/transactions/sync` from the first cursor for every
   connected item (this is how you get the bank's complete history — plain
   `/transactions/get` returns less for freshly linked items), appends each
   page as a raw batch, saves the ending cursor, and recomputes.

4. Map the accounts to beancount paths:

   ```
   python3 -m beangulp_plaid --env sandbox accounts --init-map
   ```

   Drafts `Assets:Bank:<bank>:<account>` paths into `config/accounts.json`
   (gitignored) from each account's own name — words verbatim, hyphen-joined
   (`Shared Spending (Old)` → `Assets:Bank:<Bank>:Shared-Spending-Old`).
   Adjust in the web app's Accounts tab if you like.

5. Check the derived ledger:

   ```
   python3 -m beangulp_plaid --env sandbox recompute
   ../../.venv/bin/bean-check out/derived/sandbox/ledger.bean
   ```

## The web app

```
python3 -m beangulp_plaid serve --port 8899
```

Binds `0.0.0.0` by default (the standing setup for this box; reach it over
the LAN, or pass `--bind 127.0.0.1`). Tabs:

- **Dashboard** — the overview card (spending, income, row counts, raw-log
  stats, last recompute hash), top categories, recent activity with category
  badges, the needs-review count, the transfer pair status, and your
  connections.
- **Completeness** — the data-coverage heatmap: per account and month,
  whether the live feed (Plaid/Truthifi) and the bank-statement CSVs both
  attest that month (verified), only one does, or neither does (gap). The
  newest data month is marked *current* — its statement cannot exist yet.
  Below the map: how far back the 100%-verified record goes, overall
  progress, and a draining goal list (statements to download, sources to
  connect) with the `csv-import` command to run.
- **Accounts** — your banks (connect, disconnect), and the Plaid account →
  beancount path mapping (edit per row, or draft paths for unmapped
  accounts).
- **Import** — the sources without an automatic sync: pick a source from
  the registry (`config/sources.json`, private config), follow its
  numbered steps, drop the downloaded file. The first import for an
  account walks you through confirming the column mapping; after that it
  is drop-and-go (an optional reported balance anchors the opening).
  Below that: the **agent fetch** drop zone (fetch-only contract — raw
  artifacts in, standard code does the rest; see `docs/agent-fetch.md`)
  and the latest order/receipt details.
- **Rules** — your rules (add/delete with optional **amount bounds**, e.g.
  "gas station ≤ $12 → Convenience, > $12 → Gas") above the bundled
  read-only defaults, plus a **live preview** that applies your in-progress
  draft rule to your real recent rows as you type, and a server-side test
  box.
- **Review** — the queue of rows nothing matched ("the edge cases"). Pick a
  category on any row and one click creates a rule for that payee and
  recomputes the whole dataset. Below it: the unpaired transfer legs.
- **Sync** — *Fetch new rows* (cursor sync, appends to the raw log),
  *Recompute (no API)*, *Import full history* (backfill), raw-log stats,
  and the cron line for this machine.
- **Ledger** — the derived `ledger.bean` (marked *current*) plus any older
  generated files; click to read.

Connect a new bank with **Start Plaid Link**: this starts a Plaid
**Hosted Link** session — you get a `secure.plaid.com/hl/…` URL, open it,
log in to your bank. This page auto-detects the finish and stores the access
token. A manual public-token paste is kept as a fallback. **Several
institutions can be added in one session** (Plaid offers "add another
account" after the first login); each becomes its own connection.
Disconnecting a bank clears its stored token, cursor, and account cache —
the raw log and derived files are kept.

Why Hosted Link: a home box behind NAT has no public HTTPS hostname, so
Plaid hosts the login page itself. No redirect to register, no JS SDK to
bundle, and the bank credentials never touch this app.

### Login (optional)

By default the web app has no login (the standing home-network setup). Set these environment variables to require one,
for an instance that is reachable by more than yourself (`web/auth.py` has the details):

```
BEANGULP_AUTH_USER=<the one user name for this instance>
BEANGULP_AUTH_PASSWORD=<its password>          # required when the user is set; the server refuses to start without it
BEANGULP_SESSION_SECRET=<optional signing key>  # default: derived from the password (changing it signs everyone out)
BEANGULP_SESSION_HOURS=12
```

Browsers get a login page and a signed, HttpOnly, `SameSite=Lax` cookie; scripts and agents can send the same credentials as
HTTP Basic. `/healthz` stays open. Failed attempts are slowed down and, after five in a row, refused for a minute. Cookie-
authenticated writes from another site are refused. Behind HTTPS (`X-Forwarded-Proto: https`) the cookie is also `Secure`.

### Running in a container

The repository-root `Dockerfile` builds the app with **code only**. The household's data lives on a volume mounted at `/data`
(`BEANGULP_DATA_DIR`: `config/`, `state/`, `out/` and an optional `.env` under it), and credentials come from the environment.
Runs as uid 1000 with a read-only root filesystem (give it a writable `/tmp`). CI publishes `ghcr.io/<repo>` on push to main.
`TRUTHIFI_REDIRECT_URI` must be this instance's public URL + `/truthifi/callback`.

### Several instances, several writers

Plaid's cursor is only a bookmark in `state/`; Plaid does not notice two fetchers. The app therefore protects itself:

- **One writer at a time.** Anything that writes (every CLI command except `status`, and every POST in the web app) holds an exclusive
  `flock` on `state/.lock` while it runs. A second writer does **not** wait: the CLI exits **3** ("busy"), the web app answers **409**.
  The kernel releases the lock if the process dies. It is a local-filesystem lock: two *machines* sharing one NFS directory are not protected.
- **Crash-safe writes.** `state/<env>.json` is replaced atomically (temp file, fsync, rename) and raw-log batches are created atomically
  and never overwritten, so a crash cannot leave a half-written file.
- **Which Plaid environments an instance may use**: `BEANGULP_ALLOWED_ENVS` (comma-separated, from `sandbox`, `production`). Unset in a
  source checkout means both; **the container image defaults to `sandbox`**, so a dev instance holding a copy of the real data, access tokens
  included, cannot call the real accounts. The production deployment sets `BEANGULP_ALLOWED_ENVS=production` explicitly (and so must its fetch job).
  The guard sits in front of every credential read, so it covers `fetch`, the web app, and `link`. It does not cover the Truthifi connection.

Two instances with *separate* copies of the data are each consistent: each advances its own cursor and keeps its own raw log (the log is
replayed by transaction id, so the same change fetched twice is harmless), but the logs differ.

## The rules engine

Rules are regexes tested case-insensitively against the full transaction
description. **First match wins**, and your rules (in
`config/rules.json`, gitignored) are tried before the bundled defaults
(`reference/default-categorization-rules.yaml`, part of the code,
read-only in the UI). A rule may carry amount bounds:

```yaml
- name: gas-or-convenience
  match: "(shell|chevron|exxon|bp |sunoco|amoco|citgo)"
  account: Expenses:Gas
  amount-gt: "12"          # only when the amount is > $12
```

The design goal: **the code self-categorizes almost everything out of the
box, and you only decide the edge cases** — the review queue is where those
few land. The one-click assign in that queue writes a normal user rule
(named `review:<payee-slug>`), so the decision is durable and re-computable
like any other.

Unmatched depository outflows book to `Expenses:Uncategorized` and appear in
the review queue; inflows to `Income:Uncategorized`.

## How it books a transaction

- **Sign convention**: Plaid positive = money out. The primary posting is
  `-plaid_amount`; the offset is its mirror. (The sign note is in every file
  header.) Verified for both assets and liabilities, both directions.
- **Credit cards** (when you connect one with the `liabilities` product): a
  card *purchase* books the expense (ruled or `Uncategorized`) against the
  card liability account; a card *payment* is a **transfer** out of the
  paying account into that liability — paying the card is never an expense.
- **Transfers**: two rows with the same exact amount within two days are
  treated as the two legs of one transfer and rendered as a single
  two-posting transaction (no clearing account, nets to zero). A transfer
  row whose partner never arrived (external account, not yet synced) posts
  to its known destination if a rule names one (e.g. a card payment, a
  student-loan payment); otherwise it sits in `Assets:InTransit:<reference>`
  and is listed in the review tab until the partner row shows up.
  Internal bank-to-bank transfers ("funds transfer", "internet transfer")
  are recognized by the default rules and pair automatically.
- **Account path grammar**: beancount 3.x account segments must start with
  an uppercase letter and contain only letters, digits, and hyphens — no
  underscores, dots, or lowercase leads. The path draftee, the
  `Assets:InTransit` builder, and the `Assets:Unmapped` fallback all enforce
  this, so generated paths are always parser-valid.
- **Investment accounts** are classified by the shared
  `reference/plaid-investment-kinds.yaml` map (6 kinds, 45 subtypes).
  Cash movements book to their income/expense/clearing account; buys and
  sells book position postings on `Assets:Investments:Positions:<SYMBOL>`.
  Realized gains are deliberately *not* computed here — lots and gains come
  from the 1099-B via the tax record. Kinds the map marks as "don't guess"
  (cancel, ambiguous, non-cash changes, basis reductions) are skipped and
  listed in the report instead.
- **Provenance**: every transaction carries its Plaid id as the
  `plaid-txn-id` key (and a `^plaid-<id>` link when the id allows). Fetch
  provenance (timestamps, cursors, request ids) lives in the state file and
  the raw-log batch envelopes — **never in the derived content**, which is
  why a recompute over unchanged data is byte-identical.

## CLI reference

```
python3 -m beangulp_plaid [--env sandbox|production] <command>

sandbox-item    (sandbox) create a test item and save its token
link            production (or sandbox) attach via Hosted Link; polls until done
accounts        list the item's accounts          [--init-map]
map <id> <path> set a beancount path for a Plaid account id
fetch           cursor sync → append raw log → recompute   (cron-friendly)
backfill        full history via first-cursor sync → append raw log → recompute
transactions    fetch a date range into the raw log → recompute  [--start] [--end]
recompute       rebuild the derived layer from raw log + config (no API calls)
status          show stored state (items, cursors, account mapping)
csv-import      import an institution CSV export (synthetic item, row-hash ids)
statement-import import a statement PDF (deep history; needs pdfplumber)
                 --source <id> --account <slug> <file.pdf>
sources-check   read-only Plaid coverage check for config/sources.json
fetch-artifact  ingest agent-fetched raw artifacts (store + extract + recompute)
serve           run the web app                   [--port 8899] [--bind 0.0.0.0]
```

Every command is idempotent and safe to re-run. `fetch` with nothing new
appends an empty batch, advances the cursor, and reports `no change`.

## On a schedule

Example cron (every day at 06:30):

```
30 6 * * * cd /path/to/repo/apps/plaid-beangulp && /usr/bin/python3 -m beangulp_plaid --env production fetch >> out/cron.log 2>&1
```

Exit codes: 0 ok, 1 error (Plaid or configuration), **3 busy** (another run or the web app holds the data lock; the next run catches up).

## Tests

`python3 -m unittest discover -s tests` — 433 tests, all passing. The
pipeline tests run against temporary `OUT`/`STATE`/`CONFIG` directories (a
test must never touch a real data store) and cover: replay semantics
(append/modify/remove, determinism, torn-write safety), recompute
determinism and no-op detection, rule priority and amount bounds, transfer
pairing (including the "unpairable debit must not block its amount group"
regression), credit-card purchase-vs-payment booking, the account path
grammar, CSV import (including the mapping wizard's preview path), the
multipart upload parser, the source registry, the fetch-only ingest
(artifact storage, Amazon/Kroger extractors, detail-record fold),
cross-source dedup (multiset semantics, precedence, the recompute
integration), and statement-PDF extraction + import (synthetic PDFs built
from scratch; these 17 skip where `pdfplumber` is not installed).

## What is private, what is public

This repository is held to the public standard (Rule 1): **no personal data
in any committed file**. The gitignored parts of this app:

| Path | Why it's private |
|---|---|
| `.env` | Plaid credentials |
| `config/accounts.json` | maps your real account ids to your chart of accounts |
| `config/rules.json` | payee rules embed payee names |
| `config/sources.json` | your institutions' names (relationship-revealing) + their accounts |
| `config/mappings/` | per-source CSV column/type maps (institution vocabulary) |
| `state/*.json` | access tokens per bank (0600) + sync cursors + recompute hash |
| `out/` | the raw log and derived files — your actual transactions |

`config.example.json` shows both config shapes with invented ids only. The
bundled default rules in `reference/` stay generic: they name national
retail chains and service categories, never your household's specific
employers, payees, or institutions.

## Status & known limits

- Both environments are exercised end-to-end: sandbox (connect, backfill,
  cursor sync) and production (real bank links via Hosted Link, full-history
  backfill, account mapping, review workflow, `bean-check` clean output).
- The investment path is unit-tested with synthetic data only; mark it
  "unverified against live data" until an investment item is connected.
- Balance assertions are off by default: the ledger is a *slice* of history,
  so the totals won't match the bank's current balance. The bank-stated
  balances are included as a comment for manual reconciliation.
- Single-user, home-network tool: no auth of its own, no TLS of its own.
  Keep it on your LAN.
