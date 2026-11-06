# plaid-beangulp

The ingestion front end for this repository's new direction: **Plaid →
beancount ledger**, with no middle pipeline. A bank connection is made once
(Plaid Link), transactions stream in on a cursor, and each run writes a
self-contained `.bean` file you can `bean-check` on its own.

Written in plain terms because accounting is not a prerequisite:

- **Ledger file (`.bean`)** — a plain-text list of transactions in the
  beancount format. Every dollar in every transaction appears exactly twice
  (money out of one account, into another), so the file always balances.
- **Plaid** — the service that connects to your bank and hands over the
  transaction history. Sandbox = test banks and fake data; production = your
  real bank.
- **Cursor sync** — Plaid remembers "where we last got to" and only sends
  new rows (plus any corrections to old rows). Safe to run on a schedule.

## What you need

- Python 3.10+ (3.14 tested) and `PyYAML` (`pip install -r requirements.txt`).
- A Plaid account with sandbox and production keys (the trial account is
  fine).
- For validating output: `bean-check` from beancount 3.x (the repository-root
  `.venv` already has one; this app does not need beancount to run).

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

   This creates a sandbox item at the test bank `ins_109508`
   ("First Platypus Bank", a public Plaid test institution) with the
   `user_transactions_dynamic` login, which has realistic history.

3. Map the accounts to beancount paths:

   ```
   python3 -m beangulp_plaid --env sandbox accounts --init-map
   ```

   Drafts `Assets:Bank:<bank>:<account>` paths into `config/accounts.json`
   (gitignored) — lowercased and hyphenated from each account's own name
   (e.g. `Assets:Bank:usaa:shared-spending`); edit them to taste.

4. Generate a ledger and check it:

   ```
   python3 -m beangulp_plaid --env sandbox transactions --days 90
   ../../.venv/bin/bean-check out/transactions-sandbox-*.bean
   ```

## The web app

```
python3 -m beangulp_plaid serve --port 8899
```

Binds `0.0.0.0` by default (the standing setup for this box; reach it over
the SSH tunnel, or pass `--bind 127.0.0.1`). The whole flow is driven from
this page — a banner at the top always says which step you're on:

- **1 · Connect** — starts a Plaid **Hosted Link** session: you get a
  `secure.plaid.com/hl/…` URL, open it, log in to your bank. This page
  auto-detects the finish and stores the access token. A manual
  public-token paste is kept as a fallback. **Several institutions can be
  added in one session** (Plaid offers "add another account" after the
  first login); each becomes its own connection, listed under *Your
  connections* with a per-bank **Disconnect** (clears that bank's token,
  cursor, and account cache; generated files are kept).
- **2 · Accounts** — the item's accounts with their current balances and
  the beancount path for each (edit and save per row, or draft all at once).
- **3 · Rules** — payee → account recipes, managed in the browser. After a
  run, the payees that landed in `Uncategorized` are listed as chips; click
  ＋ to draft a rule for one. A tester shows which rule a sample
  description would match before you commit it. Rules live in
  `config/rules.json` (gitignored); first match wins.
- **4 · Sync** — *Fetch new rows* runs the cursor sync across **all
  connected banks** and writes one merged file (first run after linking
  downloads each bank's full history; later runs pick up only new or
  corrected rows — a run with nothing new writes no file). *Re-fetch a
  date range* re-downloads a range and writes a fresh file with the
  **current** rules — that's how you apply new rules to older rows. The
  cron line for this machine is printed on the tab.
- **Ledger** — lists every generated `.bean` for the environment; click one
  to read it.

Why Hosted Link: a home box behind NAT has no public HTTPS hostname, so
Plaid hosts the login page itself. No redirect to register, no JS SDK to
bundle, and the bank credentials never touch this app.

## CLI reference

```
python3 -m beangulp_plaid [--env sandbox|production] <command>

sandbox-item    (sandbox) create a test item and save its token
link            production (or sandbox) attach via Hosted Link; polls until done
accounts        list the item's accounts          [--init-map]
map <id> <path> set a beancount path for a Plaid account id
transactions    fetch a date range → .bean        [--days 90] [--start] [--end] [--account]
fetch           cursor sync → out/sync-<env>-<stamp>.bean  (cron-friendly)
status          show stored state (item, cursor, account mapping)
serve           run the web app                   [--port 8899] [--bind 0.0.0.0]
```

Every command is idempotent and safe to re-run. `fetch` with nothing new
advances nothing and writes no file.

## On a schedule

Example cron (every day at 06:30):

```
30 6 * * * cd /path/to/repo/apps/plaid-beangulp && /usr/bin/python3 -m beangulp_plaid --env production fetch >> out/cron.log 2>&1
```

## How it books a transaction

- **Sign convention**: Plaid positive = money out. The primary posting is
  `-plaid_amount`; the offset is its mirror. (The sign note is in every file
  header.)
- **Depository accounts**: outflows default to `Expenses:Uncategorized`,
  inflows to `Income:Uncategorized`, until a payee rule says otherwise
  (managed in the web app's Rules tab; stored in `config/rules.json`,
  gitignored, first regex match wins).
  Card *payments* (debt going down) go to `Assets:Clearing:Plaid`, not
  income; card *charges* accrue to `Expenses:Interest` until ruled.
- **Transfers** (`TRANSFER` type) offset to `Assets:InTransit:<reference>`
  when both sides carry the same `payment_reference_number` — the pair nets
  to zero. A one-sided transfer is flagged in the run report.
- **Investment accounts** are classified by the shared
  `reference/plaid-investment-kinds.yaml` map (6 kinds, 45 subtypes).
  Cash movements book to their income/expense/clearing account; buys and
  sells book position postings on `Assets:Investments:Positions:<SYMBOL>`.
  Realized gains are deliberately *not* computed here — lots and gains come
  from the 1099-B via the tax record. Kinds the map marks as "don't guess"
  (cancel, ambiguous, non-cash changes, basis reductions) are skipped and
  listed in the report instead.
- **Provenance**: every transaction carries its Plaid id as the
  `plaid-txn-id` key (and a `^plaid-<id>` link when the id allows), and the
  file header records the endpoint, item, request id, and cursor movement.

## What is private, what is public

This repository is held to the public standard (Rule 1): **no personal data
in any committed file**. The gitignored parts of this app:

| Path | Why it's private |
|---|---|
| `.env` | Plaid credentials |
| `config/accounts.json` | maps your real account ids to your chart of accounts |
| `config/rules.json` | payee rules embed payee names |
| `state/*.json` | access tokens per bank (0600) + sync cursors + seen-row ids |
| `out/*.bean` | your actual transactions |

`config.example.json` shows both config shapes with invented ids only.

## Status & known limits

- Both environments are exercised end-to-end: sandbox (connect, accounts,
  90-day backfill, cursor sync) and production (real bank link via Hosted
  Link, account mapping, first cursor sync, `bean-check` clean output).
- The investment path is unit-tested with synthetic data only; mark it
  "unverified against live data" until an investment item is connected.
- Balance assertions are off by default: each file is a *slice* of history,
  so the totals won't match the bank's current balance. The bank-stated
  balances are included as a comment for manual reconciliation; pass
  `assert_balances` in the render meta to opt in for a full-history import.
- Single-user, home-network tool: no auth of its own, no TLS of its own.
  Reach it over the SSH tunnel.
