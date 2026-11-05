# beangulp-plaid — a minimal Plaid → Beancount fetcher

**Standalone experiment.** This lives outside the main pipeline on purpose: the
question being tested is how much of the ingestion pipeline a small
beangulp-style cron script can replace. It is a single stdlib-only Python file —
no packages, no venv required to *run* it (a venv is optional, for
`bean-check`ing the output).

It connects to Plaid, proves it can see your accounts, pulls transaction
history, and writes `.bean` files — the same shape `beangulp` would produce —
into `out/`.

## Files

| file | what it is | committed? |
|---|---|---|
| `plaid_beangulp.py` | the whole thing | yes |
| `test_render.py` | offline renderer tests (synthetic data) | yes |
| `accounts.example.json` | example account mapping | yes |
| `.env` | `PLAID_CLIENT_ID` + secrets | **no** |
| `accounts.json` | your Plaid account-id → beancount path map | **no** |
| `state/<env>.json` | access token, item id, account cache, sync cursor (0600) | **no** |
| `out/*.bean` | generated Beancount | **no** |

## Quickstart (sandbox)

```bash
cd experiments/beangulp-plaid
# put your keys in .env (template is there; gitignored)

python3 plaid_beangulp.py setup \
    --username user_transactions_dynamic --password anything
# -> creates a sandbox item at First Platypus Bank (ins_109508),
#    saves the access token, lists the accounts

python3 plaid_beangulp.py accounts --init-map
# -> writes a draft accounts.json; edit the beancount paths to taste

python3 plaid_beangulp.py transactions          # last 90 days
# -> prints the rows, writes out/transactions-<start>..<end>.bean

# optional: validate the output with real beancount
python3 -m venv .venv && .venv/bin/pip install beancount
.venv/bin/bean-check out/transactions-*.bean
```

Notes on sandbox:

- `setup` uses the current sandbox flow: `/sandbox/public_token/create`
  → `/item/public_token/exchange` (the old `/sandbox/item/create` is gone).
- The classic `ins_1` ("First Bank") is no longer supported; the default is
  `ins_109508` (First Platypus Bank), the institution Plaid's docs name for
  this flow. `user_transactions_dynamic` / any password gives realistic
  transaction history across checking, credit card, and loans.
- `user_good`/`pass_good` works at most institutions too (less transaction data).

## Commands

| command | what it does |
|---|---|
| `setup` | (sandbox) create a test item, save its access token, list accounts |
| `accounts` | list the item's accounts; `--init-map` drafts `accounts.json` |
| `transactions` | fetch a date range (`--start`/`--end`/`--days`, default 90) → `.bean` |
| `fetch` | cron-friendly `/transactions/sync` from the stored cursor → `out/sync-*.bean` |
| `link` | (production) attach a real account via Plaid Link |

Global: `--env sandbox|production` (default `$PLAID_ENV` or `sandbox`).
Process environment beats `.env`, so one-off overrides work:
`PLAID_SANDBOX_SECRET=… python3 plaid_beangulp.py accounts`.

## Swapping to production

1. Add `PLAID_PRODUCTION_SECRET=…` to `.env` (same client id works).
2. `python3 plaid_beangulp.py --env production link`
   - prints a Plaid Link URL (valid ~5 minutes); open it, log in to your bank.
   - Plaid redirects with `?public_token=…` — paste it back (or pass
     `--public-token` to skip the prompt).
   - the script exchanges it for an access token and saves it to
     `state/production.json` (0600).
3. `python3 plaid_beangulp.py --env production accounts --init-map`
   - edit `accounts.json` so each real account maps to your ledger path.
   - (sandbox and production keep separate state files, so switching
     environments does not clobber the other)
4. `python3 plaid_beangulp.py --env production transactions --days 90`

## Running it from cron

`fetch` is the unattended command: it reads the cursor from state, pulls only
new/changed rows, writes one `.bean` per non-empty run, advances the cursor,
and exits 0 even when nothing changed. First run after a fresh token is a
full-history backfill; later runs are deltas.

```cron
15 6 * * * cd /path/to/repo/experiments/beangulp-plaid && /usr/bin/python3 plaid_beangulp.py fetch --env production >> out/cron.log 2>&1
```

The generated files are append-only in `out/`; how they join your ledger is a
deliberate open question of this experiment (concatenate + `bean-check`, or a
tiny beangulp recipe over them, are both on the table).

## What the output looks like

```bean
; source: plaid transactions/get item=… env=production
; range: 2026-08-07..2026-11-05  fetched: 2026-11-05T06:36:50Z
; request-id: …
; sign-convention: plaid: positive=outflow -> primary posting = -plaid_amount; …

2026-08-07 open Assets:Bank:Checking
…

2026-11-05 * "CASH APP TRANSFER"
  plaid-txn-id: "vxx9kVEr…"
  ^plaid-vxx9kVEr…
  Assets:Bank:Checking  -20.00 USD
  Expenses:Uncategorized
```

Sign and payee rules (Plaid reports *positive = outflow from your pocket*):

- primary posting (asset **or** liability) = `-plaid_amount`
- `Assets:*` → offset `Income:Uncategorized` (inflow) / `Expenses:Uncategorized` (outflow)
- `Liabilities:*` → payment (debt down) offsets `Assets:Clearing:Plaid`;
  accrual (debt up, e.g. interest) offsets `Expenses:Interest`

The clearing account is an honest placeholder: a loan payment's cash side is
unknown to the script. Assign it (a beangulp rule, a mapping, or by hand)
before the numbers are worth trusting.

Provenance: every transaction carries its Plaid id in a `plaid-txn-id:` key
(always) and a `^plaid-…` link (when the id is link-safe — beancount link
tokens cannot contain colons). Pending rows are counted and excluded; they do
not post.

## Deliberately not in this MVP

- categorization beyond the two stubs (that is beangulp's recipe job, if the
  experiment proves out)
- investments, liabilities endpoints, balances-as-assertions, dedupe against an
  existing ledger, webhooks
- the production `link` flow has not been exercised here (sandbox only, so far)

## Security

- `.env`, `state/`, `out/`, `accounts.json` are gitignored by
  `experiments/beangulp-plaid/.gitignore`; the state file is 0600.
- Access tokens are tied to one linked institution; treat `state/` like a
  password file. If this box is ever shared, rotate the token via the Plaid
  dashboard.
- Nothing in the committed files is household-specific: the example mapping is
  synthetic, and the committed tests use synthetic data only.
