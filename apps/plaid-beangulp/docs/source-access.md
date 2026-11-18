# Source access research (2026-11)

What access each source role has, what the manual export path is, and what
the agent-fetch path is. Researched 2026-11-17 from public sources
(institution sites, Plaid/Truthifi/ByAllAccounts docs, the working
scraping ecosystem).

Institution names are deliberately absent here (Rule 1) — the household's
name-to-role mapping lives in the private `config/sources.json`. When you
confirm a finding, the confirmation belongs in the decisions log of
`DATA_SOURCES.md`, not in this file.

## Summary

| Role | Automatic | Manual export (what a human downloads) | Deep history (statements) | Agent fetch | Confidence |
|---|---|---|---|---|---|
| National bank (checking/savings) | Plaid (OTP MFA at connect) | PDF statements only — no CSV/OFX documented | PDF, depth unpublished (multi-year confirmed) | — | H / H / M |
| Online bank (checking/savings) | Plaid (full deposits) | **CSV** or QFX from Transaction History, ~18-mo depth | PDF, **7 years** | — | H / H / H |
| Credit union | Plaid: *unverified* (likely) | File download from the web app (CSV expected; OFX not guaranteed) | PDF archive | fallback | M |
| Community bank | Plaid: *unverified* (likely) | **Documented** transaction-file download (OFX/CSV) with date range | PDF archive | fallback | H |
| Card issuer (credit card) | Plaid (transactions + liabilities) | PDF statements only — no CSV | PDF, ~2 years + older-on-request | — | H / H / H |
| Broker (IRA + taxable) | Plaid Investments (connect in the evening; the broker blocks 3rd-party logins ~8am–5pm ET) | **CSV** per account (~18-mo window) + PDF archive | PDF, **6+ years** | — | H / H / H |
| Retirement plan provider (401k/HSA) | Truthifi via ByAllAccounts (360-day reconsent; connect with username + MFA) | Quarterly **PDF** statements; no CSV in NetBenefits (CSV only for self-directed accounts, 90-day chunks) | quarterly PDFs | — | H / H / H |
| Retailer (online orders) | none (no buyer API exists) | "Request your data" export: email → ZIP of CSVs (semi-manual, 6h–48h) | **HTML pages** (list + per-order detail) | H |
| Grocer (receipts) | none (no consumer receipts API) | none (the web app renders receipts, no download) | **JSON** from the site's own atlas API, in a real browser session | M-H |

**The plan, in one line:** the five financial institutions with an
automatic rail stay on it (Plaid ×4, Truthifi ×1); the two smaller
institutions get the guided CSV import (with a Plaid coverage check as a
possible upgrade); the two retailers get the fetch-only agent contract.

## The two smaller institutions

Both are **file-export institutions, not API institutions**: no consumer
API, and no aggregator gives a *confirmed* public per-institution answer
without credentials.

- **Credit union** — online banking runs on the Alkami platform. Their own
  digital-banking page advertises file download "to popular financial
  management software (Quicken, QuickBooks, Mint)", so a transaction-file
  export almost certainly exists in the web app; the exact menu and
  whether OFX is enabled are deployment-specific (a 2-minute in-app check
  settles it). eStatements (PDF) are the documented fallback. Not on the
  Allpoint network; ATM surcharge-free via MoneyPass/CULIANCE/Alliance One.
- **Community bank** — personal online banking is Infor EBC ("Kingston
  Connect"). The bank's own online-services page documents **both** the
  direct Quicken/QuickBooks feed **and** a manual path: account →
  transaction list → **Download → choose date range and file format →
  Download Transactions** (Infor EBC typically offers OFX and CSV).
  eStatements (PDF) as fallback.

**Verification (the PoC to run when you're back):** with the real
institution names in `config/sources.json`,

```
python3 -m beangulp_plaid --env production sources-check
```

is a read-only `/institutions/search` per source — it prints which
institutions Plaid knows and which products they carry. If Plaid covers
either institution, upgrading that source from `access: "csv"` to
`access: "plaid"` (Accounts tab → Start Plaid Link) makes the CSV import
for it optional.

## The retailers

### Retailer (online orders)

- **No buyer API exists.** SP-API is seller-only; the 1099-K/tax pages are
  for sellers. The only official bulk channel is the "Request your data"
  privacy export (desktop web only): select "Your Orders" → confirmation
  email → ZIP containing `Retail.OrderHistory.1.csv` (real-world 6h–48h).
  Good for a one-shot backfill/checksum, too slow and too manual to be a
  feed.
- **The working ecosystem pattern** (several actively maintained 2025–2026
  projects) is exactly the fetch-only contract: a persistent real-browser
  session (one manual login; sign-in can route through a
  "confirm your action" step), then authenticated HTML fetches of
  - the order-history list page
    (`/your-orders/orders?timeFilter=year-YYYY&startIndex=N`, 10 orders/page),
  - the per-order detail page (direct URL by order id
    `123-1234567-1234567`; carries line items: title, ASIN, quantity,
    price, seller, and an invoice PDF link).
- Anti-automation: CAPTCHAs on detected automation (especially datacenter
  IPs / headless fingerprints); the mitigation in every working tool is a
  persistent real profile + modest pacing + pause-and-alert on CAPTCHA.
- **Raw artifacts:** list-page HTML + detail-page HTML per order. Identity:
  the order id. Order-level data (date, total) is the reconciliation anchor
  against the card charge the bank feed already carries; item-level data is
  the enrichment (future sub-categorization).

### Grocer (receipts)

- `api.kroger.com/v1/connect/receipts` **does not exist** (probed
  2026-11-17: HTTP 404). The official developer API (public + partner
  tiers) has **no receipts/purchase-history endpoint in any tier**.
- The real endpoint is the **atlas API the web app itself calls** on
  `www.kroger.com`:
  - list: `GET /atlas/v1/post-order/v1/purchase-history-search?pageNo=1&pageSize=100`
    → `data.postOrderSearch.data[]` with `createdDateTime`, `total`
    ("USD 16.98"), `purchaseType`, and the **`receiptKey`**
    (`division~store~date~terminal~transaction` — the stable identity);
  - items: `POST /atlas/v1/purchase-history/v2/details` with the receiptKey
    components → `items[].purchasedData` (upc, description, size,
    totalPricePaid, quantity);
  - required headers: `x-kroger-channel: WEB`, `x-modality-type: PICKUP`
    (varies for delivery).
- **Auth is a `.kroger.com` cookie jar** (days, not months). Akamai Bot
  Manager protects the site: automated *login* is blocked (a human logs in
  once in a real browser), the list endpoint works from plain requests
  with the session, and the **details endpoint is protected beyond cookies
  — it needs the real browser context** (in-page fetch, or a browser's own
  network stack). Expect 3–8 s pacing and occasional human
  "re-flag as human" interruptions.
- **Raw artifacts:** the two JSON responses, verbatim.

## Deep history: statement PDFs (2026-11-18)

The live feeds have short windows (Plaid: months to a couple of years;
the CSV exports: ~18 months at most). For the years before that, the
institutions' own statement pages are the source — and the depth varies a
lot:

| Role | Statement depth | Shape (what the parser needs) |
|---|---|---|
| National bank | PDF only; depth **unpublished** — multi-year list confirmed in the statements area, ~7 years reported anecdotally | running-balance table; credits/debits sectioned |
| Online bank | **7 years** (official) | running-balance table: Date / Description / Credits / Debits / Balance, with Beginning/Ending balance markers |
| Card issuer | **~2 years** online; older via a "request older statements" flow (desktop, limited-time download window, depth undocumented) | sectioned table, signed amounts (payments positive, purchases negative), **no** running balance |
| Broker (IRA + taxable) | **6+ years** (2020–2026 confirmed), monthly PDFs | account-value anchor + activity block; per-transaction detail rows |
| Retirement plan provider | quarterly PDFs | consolidated per-account summary pages |

Two side findings worth keeping:

- The **national bank's web transaction page** has an Export (CSV)
  control with "load more" pagination — a possibly-deeper *CSV* route
  than the PDFs. Unverified how far back the pagination reaches; if it
  does, the standard CSV import covers it with no parser at all.
- The **broker** also publishes an xlsx transaction report through a
  community route; the PDF is the documented path and is what the parser
  targets.

### How the app takes them in

`beangulp_plaid/statements.py` — the institution's own document enters
the raw layer with the standing of any other source: stored verbatim
(artifact + sha256), parsed, appended, recomputed. Two shapes:

- **Bank table** (depository): parsed with a per-(source, account)
  *layout config* — the institution's column vocabulary is private, so
  it lives in `config/statements/<source>-<account>.json`, not in code.
  Where the statement prints a running balance, the balance column is
  the source of truth: each row's amount is the balance delta and every
  row is checked against its own arithmetic (a column shift is caught
  row by row, not as a plausible wrong total). Sectioned layouts fall
  out without special cases.
- **Investment summary** (self-identifying formats, no config): the
  printed period-end account value, verified against the document's own
  arithmetic where it prints one.

Statement balances land in their **own fold namespace** keyed by
(account, period-end date) — they are history, not the current reported
balance, so importing a 2019 statement can never clobber the live
snapshot the opening-balance derivation reads.

**Cross-source dedup** makes the overlap safe: a backfilled statement
covering months the live feed already has is one event, not two. The
derived layer groups rows by (account, date, amount) and keeps the
highest-precedence copy (default plaid > csv > stmt, configurable in
`config/dedup.json`), with multiset semantics so two genuine $5.00
purchases on one day survive. Every drop is reported in
`categorized.json` (`dedup_dropped`, `dedup_drops`).

Entry points: the Import tab (drop the PDF; the first bank statement for
an account confirms the table layout once, with a draft generated from
the document's own header) and the CLI:

```
python3 -m beangulp_plaid --env production statement-import \
    stmt-2023-03.pdf --source <id> --account <slug>
```

Statement parsing is the one app path that needs `pdfplumber`
(`pip install pdfplumber`); the rest of the app and its test suite run
on stdlib + PyYAML, and the statement tests skip where it is absent.

## What this means for the app

- **Guided manual import (the Import tab)** covers the CSV-capable
  sources: the online bank, the broker, and — if the in-app check
  confirms it — the credit union and the community bank. First import for
  an account confirms the column mapping once (the "what to enter" step);
  after that it is drop-and-go. A reported balance, entered at import
  time, is the only value the flow asks for.
- **Statement PDFs (deep history)** are imported by the same Import tab
  and the `statement-import` CLI — see the section above for depth and
  mechanics.
- **Agent fetch (the fetch-only contract)** covers the two retailers —
  see `agent-fetch.md` for the contract.

## Open items to confirm on your first pass

1. `sources-check` output for the credit union and the community bank
   (Plaid coverage, and which products).
2. In-app check at the credit union's web app: does the transaction
   download exist, and is it CSV and/or OFX?
3. In-app check at the community bank: which formats does the Download
   menu offer (OFX preferred, CSV fine)?
4. A real Amazon order-history + detail fetch (one month) to validate the
   item-level extractors against the live DOM.
5. A real Kroger atlas fetch (list + a few details) to validate the
   receipt extractors and the browser-context requirement for details.
6. How far back the national bank's statement archive actually goes (the
   depth is unpublished) — and whether its web transaction page's CSV
   export paginates deeper than the PDF archive (if so, the plain CSV
   import covers the deep history with no layout config at all).
7. One real statement PDF per depository source through
   `statement-import` to write the first layout configs (the Import tab
   drafts them from the document's own header).
