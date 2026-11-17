# Data sources plan (plaid-beangulp)

The plan for growing this app from "two checking accounts via Plaid" into a
single re-runnable pipeline covering credit cards, retirement accounts, and
net worth. This document records the **decisions**; implementation details
belong in the code and may change. Specific institution names are
deliberately absent (Rule 1) — sources are referred to by role.

## Invariants (unchanged from the recompute pipeline)

- The raw layer is append-only and immutable; every derived artifact is a
  pure function of (raw log, config).
- No wall-clock values in derived content; recompute over unchanged inputs
  is byte-identical (no-op detection).
- Amounts are exact decimals. Sign convention is Plaid-style:
  **positive = outflow**.
- **Format flexibility**: each source keeps its native format in the
  verbatim payload; importers normalize to the canonical record *at the raw
  boundary*. A future institution format change is therefore a raw-boundary
  change only — nothing downstream moves.

## Source coverage

Verified 2026-11-09 against the live Plaid production API (read-only
`/institutions/search` via the app's own client):

| Role | Plaid products | Status |
|---|---|---|
| Checking/savings (2 institutions) | transactions | live, full history backfilled |
| Credit card (1 issuer) | transactions, liabilities | supported; purchase-vs-payment semantics to validate on live data |
| Retirement: 401k/HSA (1 broker) | investments | supported; 401k-platform depth unverified until connected |
| Retirement: IRA (1 broker) | investments | supported |

Re-verify coverage any time with the same read-only API call. The free
trial tier allows 10 production items; 5 are planned.

**When Plaid can't (or stops being able to):** a manual CSV export from the
institution is a *first-class source type in the same raw layer*, not a
special case. CSVs are also the route to full historical depth beyond
Plaid's window, and the escape hatch if a source is ever dropped.

## Provenance strategy

- Raw batch: `out/raw/<env>/<source_id>/<batch>.jsonl`, append-only,
  where `source_id` = `plaid:<item_id>` or `csv:<source>:<label>`.
- Envelope: `source`, `fetched_at`, `records`, plus the **verbatim payload**
  — provenance is "what the institution actually said."
- Canonical record, produced at the raw boundary: `record_id`, `date`,
  `amount` (signed decimal, outflow-positive), `description`, `account`
  (source-native id), `kind` (cash transaction | investment trade | balance
  snapshot).
- **Stable identity**: the source's own id when it has one (e.g. Plaid
  `transaction_id`); otherwise a deterministic
  `source + hash(date, amount, normalized description)`. Every derived row
  carries `(source_id, record_id)` — that is the whole provenance chain.
- **Cross-source dedup**: the same real event arriving from two sources
  matches on the dedup key (date, amount, normalized description);
  **Plaid wins over CSV**, always. Conflicts are flagged in the report,
  never silently merged. The precedence policy is per-source and
  configurable.
- Deliberately *not* adopted: the document registry and tax machinery from
  the predecessor pipeline. Identity + verbatim envelope + report flags is
  the entire system.

## Account tree

```
Assets:Bank:<Institution>:<Account>      (existing)
Assets:Investments:<Broker>:<Account>    (positions + cash per account)
Liabilities:CreditCard:<Issuer>          (card balance accrues)
```

## Phases

1. **Credit card — done.** Connected, backfilled, purchase-vs-payment
   semantics validated on live data (a purchase books the expense against
   the card liability; a payment is a transfer, never an expense), ledger
   reconciled against the institution-reported balance via the
   opening-balance policy.
2. **Investments — one broker done, second pending.** First broker
   connected, synced from 2015-onward history, kinds map
   (`reference/plaid-investment-kinds.yaml`) validated against live data
   (DRIPs, sweeps, conversions, effective-price cost basis — see decisions
   log), trades booked to positions + cash per account. Second broker's
   Link has been flaking; its path is the CSV fallback (phase 4).
3. **Cash flow + net worth — prerequisite done, views pending.** Balance
   snapshots are recorded into the raw log on every sync, so net-worth
   history accumulates from day one. The two derived views (cash flow by
   month/category; net worth over time) are not built yet.
4. **CSV fallback importer — in progress.** Same raw layer, same
   canonical records, same replay/recompute; a synthetic item per source
   file set, row-hash identity (CSV rows have no stable id).

## Explicitly deferred

- Tax data (statements, returns) — re-evaluate later.
- Merging with the `src/personal_finance` document pipeline. If this app
  proves itself, the integration question is "app ledger becomes an
  ingestion source for the larger pipeline" — decided later, on evidence.

## Decisions log

- 2026-11-09: sign convention = Plaid-style outflow-positive across all
  sources; per-source normalization at the raw boundary (flexible to
  whatever format any institution uses).
- 2026-11-09: account tree as above.
- 2026-11-09: cross-source dedup precedence Plaid > CSV, policy
  per-source and configurable.
- 2026-11-09: tax data and the src-pipeline merge deferred.
- 2026-11-09: **opening-balance policy.** Every finite history window
  starts mid-life, so each mapped account's ledger total differs from the
  institution-reported balance by exactly the pre-window history. That
  delta is *derived, never entered*: each sync appends the reported
  balances to the raw log as balance-snapshot records (stable
  `snapshot_id`, latest per account wins), and recompute posts one
  opening transaction per account —
  `opening = reported − net window activity` (negated for liabilities,
  whose beancount algebraic balance is the negative of the amount owed) —
  against `Equity:Opening-Balance`, dated at the window start, carrying
  the snapshot id and both component values as metadata. A backfill that
  extends the window re-derives a smaller opening automatically; the
  ledger reconciles to the latest snapshot by construction. An opening
  larger than 10x the window's total activity raises a data-quality
  warning in the report (typical for quiet savings accounts — by design
  loud, never silently absorbed).
- 2026-11-09: unmatched outflow on a liability account (a card purchase
  with no rule) is a *review* row against `Expenses:Uncategorized` — not
  a transfer, and not `Expenses:Interest`. Real interest/fee rows get
  their own rule, assigned once from the review queue. (Fixes a bundled
  fallback that had been routing every unmatched card purchase to
  `Expenses:Interest`.)
- 2026-11-09: **investments sync design.** The investments product has
  no cursor sync on the current API, so sync is date-windowed: full
  history on first run, then last-synced max date minus a 7-day overlap
  to today. Raw investment records are verbatim /investments/transactions/get
  objects carrying their own identity namespace (investment_transaction_id,
  de-duplicated in the fold, which makes overlapping windows safe). The
  2026 payload uses `amount` (already outflow-positive — live-verified),
  `security_id` (opaque; no inline ticker), and `iso_currency_code`.
- 2026-11-09: **securities reference is raw data.** Investment
  transactions reference securities by opaque `security_id`; the only
  name resolution is the /investments/holdings/get `securities` list
  (some institutions provide symbols, the test one provides only fund
  names). Each sync appends that list to the raw log (verbatim, latest
  wins per security_id) so the derived layer stays a pure function of
  the raw log. Position accounts key on the sanitized fund name
  (hyphens for the account path segment); the units line serializes the
  same symbol as an all-uppercase underscore token, because beancount 3
  unquoted unit symbols reject mixed case and hyphens.
- 2026-11-09: **position cost = effective price.** Custodians round
  share counts (3 decimals), so quantity x reported price does not equal
  the cash. Purchases/sales/reinvested dividends book the position at
  cash/shares (4 decimals) so every transaction balances exactly and
  the price records the true average cost.
- 2026-11-09: **live-verified Vanguard quirks** (added to the reference
  kinds map, institution_quirks group): DRIPs arrive as buy/buy named
  "Reinvestment" (remapped to a reinvested dividend — no cash leg);
  "Sweep in/out" are cash/withdrawal and cash/deposit (remapped to
  sweep-in/out, booked as internal cash<->money-market-position
  transfers netting to zero); "Conversion (incoming/outgoing)" are
  cash/deposit and cash/withdrawal (real transfers between the
  household's own investment accounts, routed through the clearing
  account, which nets to zero). A reinvestment whose share quantity is
  missing from the payload is skipped with a report reason, not
  guessed.
- 2026-11-09: **adding a product to an existing item = Link update
  mode.** The current Items API has no server-side route to add
  products (only /item/get, /item/remove, /item/webhook/update,
  /item/public_token/exchange, /item/access_token/invalidate). The only
  path is a /link/token/create update-mode session (the item's
  access_token + additional_consented_products, no products array);
  the user completes it in Hosted Link, the exchange returns a
  refreshed token for the same item id, and the upsert stores it. The
  access token is resolved server-side and never crosses the wire.
- 2026-11-09: **trial history depth is finite** (a few months, not
  2015). The opening-balance policy absorbs the gap exactly as
  designed: the derived opening carries the pre-history balance, and a
  deeper backfill (later Plaid history, CSV import, or a new link)
  shrinks it automatically on recompute. The sanity warning on
  investment accounts is expected until the window deepens.
- 2026-11-09: **CSV import design (phase 4).** A CSV export enters the
  pipeline the same way Plaid data does: canonical records appended to
  the append-only raw log under a synthetic item (source "csv", no Plaid
  token; the engine's sync loops skip tokenless items). CSV rows have no
  stable id, so identity is derived — the row hash (source-scoped sha256
  of the normalized row) is the transaction id, which makes re-importing
  the same file idempotent (the fold de-duplicates). The column/type
  mapping is private config (institution vocabulary embeds
  relationships, so it stays in the gitignored config directory); unknown
  transaction types are a hard error, same fail-loud policy as the
  investment kinds map. Amount sign is normalized at the raw boundary
  per the mapping's declared institution convention. Investment rows
  reference a security by a deterministic slug and the batch carries a
  securities reference (name = description) — the same raw mechanism
  Plaid sync uses, so position booking is unchanged. An optional
  reported balance is written as a balance-snapshot record, so the
  opening-balance policy applies to CSV windows exactly as to Plaid
  windows.
- 2026-11-09: **cash flow + net worth views (phase 3).** Both are pure
  functions of derived data: cash flow aggregates categorized rows by
  month (expenses by top category on Expenses: paths, income on
  Income: paths; transfers, review, and pending rows excluded); net
  worth walks the raw balance snapshots in replay order, carrying each
  account's latest balance forward, summing mapped accounts with
  liability paths subtracting. The net-worth series accumulates from
  the first sync of each source — no backfill needed, no wall clock in
  the derived bytes.
- 2026-11-10: **Truthifi as a data source (Fidelity).** Plaid's Fidelity
  route is down on Fidelity's side (repeated connection failures), so a
  second source was added: Truthifi, which fronts multiple aggregators
  (Plaid, Yodlee, ByAllAccounts) behind a read-only MCP server. The user
  connects via the dashboard's Connect button (OAuth 2.0 + PKCE through
  this app's public URL; tokens in the gitignored config). The sync
  (`truthifi-sync`) is self-driving: get_accounts registers the synthetic
  item's accounts (Investing/Retirement/Education book investment-shaped
  records, the rest depository), transactions are pulled newest-first in
  date chunks (the free plan returns 20 rows per call with no
  continuation cursor, so each chunk ends the day before the previous
  page's oldest date), identity is a row hash (the API exposes no stable
  transaction id), and a daily-quota stop is a clean resumable state.
  Truthifi types map to the shared kinds vocabulary in a code table;
  unknown types fail loud, same policy as CSV import. No balances are
  available on the free plan, so these accounts book activity without an
  opening-balance reconciliation.  The sync is resumable across the free plan's daily credit limit: the
  synthetic item's cursor holds the floor (oldest date loaded so far),
  a quota-stopped run is continued by the next run *below* the floor
  (no re-reading loaded pages), and once the floor reaches the bottom
  of the available history the sync switches to a 45-day recent window
  so steady-state runs cost one page of credits.
- 2026-11-10: **Spending views (ECharts).** The dashboard's top
  categories became a pie chart linking to a new Spending tab: a
  treemap of all spending by category (click a cell for the complete
  transaction history in a dialog) and a dense multi-line chart of
  every category over the last 12 months (data-driven window). ECharts
  is vendored in `web/static/` (served at `/static/`, no CDN
  dependency) — the charting foundation for the graphs to come. The
  include-investments toggle adds investment outflows (fund purchases
  + fees, bucketed per security) so 401k/IRA buying is visible;
  contributions are savings, not spending. Views bucket expenses by
  TOP-LEVEL category (`Expenses:Shopping:Amazon` -> `Shopping`, full
  path kept in the row detail) so future sub-category sources —
  paystub withholdings (401k/HSA/pre-tax splits) and Amazon
  order-level breakdowns — slot in as deeper rule targets without view
  changes. `categorized.json` rows now carry `inv_kind` + `security`
  for investment rows (pure function of raw + config; ledger bytes
  unchanged).
- 2026-11-16: **credit card status view.** The aggregators do not supply
  a reliable due date or payoff figure for a card, so the dashboard says
  what the data CAN say rather than inventing one.
  `views.credit_card_status` is a pure function of (raw log, config)
  like every other view: for each mapped account whose Plaid `type` is
  `credit` (the same bucketing the hero composition uses), the current
  balance is the latest raw balance-snapshot record, dated by that
  record's `fetched_at` day. The trend compares it against the latest
  snapshot on a STRICTLY earlier day — several same-day syncs collapse to
  the day's last one, so an intra-day re-sync never masquerades as a
  trend — reported as an exact signed Decimal plus both dates and a
  computed reading (`paying_down` / `growing` / `unchanged`: a direction,
  not a verdict). A **payment** is a posted (non-pending) negative
  transfer leg on a `Liabilities:` path — the pipeline's own
  classification, so a rule-matched refund is excluded by construction
  rather than by a payee-name filter. Days since the last payment are
  measured from the snapshot day, never from a wall clock, so the card
  does not silently change between syncs. Empty states are stated, not
  skipped: fewer than two distinct snapshot days yields no prior
  comparison, no qualifying payment row yields no payment line, and a
  credit account with no snapshot at all — or only snapshot records that
  carry no balance — is still listed with a null balance so the UI can
  say "no balance snapshot yet" rather than show a zero the institution
  never reported. Served as `credit_cards` on the existing
  `/dashboard` payload (the handler already reads every snapshot for net
  worth — one raw-log read now feeds both views) and rendered as a slim
  card under the hero.
- 2026-11-17: **spend pace view (budget-lite).** The app could answer
  "what did I spend" but not "am I spending too much", because the only
  comparisons were raw month-over-month numbers. Deliberately **no budget
  input**: nobody is asked for a figure, so the baseline is the household's
  own history and the signal works from the first sync.
  `views.spend_pace` is a pure function of the rows like every other view
  — no wall clock (the "current" month is the newest month in the data),
  exact `Decimal`, byte-stable. It composes `partial_month` and
  `cashflow_by_month` rather than re-deriving either, so there is one
  source of truth for what "spent so far this month" means.
  The **projection** is `spent * days_in_month / day`, with
  `days_in_month` from stdlib `calendar.monthrange` (leap-year correct);
  it is labelled a projection wherever it is shown, because a month that
  front-loads its rent genuinely projects high and the view does not
  pretend otherwise. Two baselines: the same calendar month last year, and
  the mean of the three calendar months before the current one. The **gap
  rule** is the load-bearing decision: a month with no rows is a hole in
  the data, not a $0 month, so it is excluded from the average and
  reported (`months` vs `months_used`) rather than averaged as zero —
  averaged as zero the gap drags the baseline down and inflates every
  later "over pace" claim out of nothing but missing data. A month that has rows totalling $0 of expenses
  IS a real zero and does count. `delta_pct` is `None` when the baseline
  is zero (no percentage of zero exists); `direction` is `above` /
  `below` / `in_line` with a ±10% band, because three months of personal
  spending swings by more than that on its own and calling it a trend
  would be noise dressed as insight. Served as `pace` on the existing
  `/dashboard` payload and appended to the Spent KPI caption — one place,
  not two, so the number cannot disagree with itself.
- 2026-11-17: **completeness view (gamified data coverage).** The live
  feeds (Plaid, Truthifi) deliver data in realtime but only as far back
  as each link reaches; bank-statement CSVs carry the history the feeds
  never will. The two sources attest each other, so at any moment the
  household's coverage is partial in known ways — and "where are the
  gaps, and what do I do next" became a first-class view: the
  **Completeness** tab (`GET /completeness`). Decisions:

  - **Month-level coverage semantics.** `rawlog.source_coverage(env)`
    folds the raw log (deterministic replay order) into
    account → item → set(YYYY-MM) of months each source's transaction
    stream touches; `removed` rows are excluded exactly as the replay
    fold excludes them, and balance snapshots are *not* transaction
    coverage (a balance on a day is not activity in a month). A month
    is **statement-backed** when the account's CSV date span covers it:
    a statement reaching March–September attests every month between,
    including a no-activity month. The live source gets no span-fill —
    a month the feed has no rows for is precisely a month it has not
    delivered.
  - **verified = live AND statement-backed.** The heatmap paints each
    account×month cell verified / live-only / statement-only / gap
    (neither, inside the account's own first..last data span) / current
    / no-data (outside the span). `verified_through` is the start of
    the contiguous verified run that reaches the month before the
    newest data month — how far back the double-attested record goes
    without holes, per account and household-wide (the household claim
    is decided only by accounts that have data at all).
  - **The newest data month is `current` and out of scope** for goals
    and progress counts: the statement for a month still in progress
    cannot exist yet, so counting it would be a goal nobody can
    complete. "Current" is the newest month present in the data, never
    a wall clock — the view stays a pure function of (raw log, state)
    like every other view, byte-stable over unchanged data.
  - **Goal kinds.** live-only months drain as `statements-needed`
    (download that statement; consecutive months collapse to one
    range); gap months are `no-data` (no source reaches there yet).
    Progress is exact-Decimal: verified ÷ in-scope cells at two
    decimals, never float noise.
  - **Import stays CLI.** The page shows a generic `csv-import` command
    hint (placeholders only — Rule 1); it does not upload files or
    drive the import from the browser. The view is computed at request
    time from the raw log + state — no new derived files, no state
    writes, no API calls.
  - **Cross-source row-level dedup remains the documented, not-yet-
    implemented policy** (Plaid wins over CSV, per the 2026-11-09
    entry). This view measures *coverage* per source, not row identity:
    a month attested by both sources is verified regardless of whether
    the individual rows were ever deduped.
