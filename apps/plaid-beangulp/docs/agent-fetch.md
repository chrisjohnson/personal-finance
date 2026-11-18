# The agent fetch contract (fetch-only)

The rule: **an agent's only job is to bring back bytes.** It logs into a
web property with a real browser session, downloads raw artifacts
(HTML/JSON/PDF), and hands the files to the app. It parses nothing,
judges nothing, categorizes nothing, and writes no data store — not even
"temporarily". Everything after the bytes arrive is standard, tested code
in this repository:

```
agent (fetch only)
   │  raw files: HTML / JSON / PDF
   ▼
POST /fetch/artifact   (or:  python3 -m beangulp_plaid fetch-artifact)
   │
   ├─ 1. store verbatim   out/raw/<env>/<item>/artifacts/<ts>-<sha16>.<ext>
   │      append-only; a re-fetched identical file lands on the same
   │      hash-named path and is NOT rewritten
   ├─ 2. provenance       one raw-log batch references every artifact:
   │      {artifact_id, name, sha256, size, path} + fetched_at
   ├─ 3. extract          the format-specific extractor (one per kind,
   │      public code) turns bytes into canonical detail records —
   │      fail-loud per record: unparseable records are skipped WITH a
   │      report reason, never guessed
   └─ 4. recompute        the derived layer is rebuilt from the raw log
```

That is the whole system. The chain is always:
detail record → batch envelope (fetched_at, sha256, path) → artifact file.

## Artifact kinds

| Kind | File(s) | Extracts |
|---|---|---|
| `amazon-order-list` | order-history list page HTML (one file per page) | order-level records: order id, date, total |
| `amazon-order-detail` | one order-detail page HTML per order (filename may carry the order id) | the order with its line items (title, ASIN, quantity, price) |
| `kroger-receipts` | the atlas JSON responses: `purchase-history-search` and/or `purchase-history/v2/details` (one file each) | receipts: receiptKey, date, store, total, items (upc, name, qty, price) |
| `raw` | anything (e.g. an invoice PDF) | nothing — stored verbatim for the record |

A list stub and a details record for the same order/receipt merge by their
stable id inside the batch (first occurrence fixes identity, later ones
fill in items/totals). Re-fetched pages supersede earlier extractions in
the fold, exactly as a bank correction supersedes a row.

## Delivery

Web (the Import tab's second drop zone, or curl):

```
POST /fetch/artifact            multipart/form-data
  env=production
  source=<source id from config/sources.json>
  kind=<artifact kind>
  files=<file>                  (repeatable)
```

CLI (what the agent runs):

```
python3 -m beangulp_plaid --env production fetch-artifact \
    --source <id> --kind <kind> file1 file2 …
```

Both return the batch summary: artifacts stored, records extracted,
skip reasons, and the recompute result.

## What detail records are (and are not)

Orders and receipts are **item-level enrichments** of payments the bank
feed already carries (the card charge for the Amazon order, the card
charge for the grocery run). They are therefore **not booked to the
ledger** — booking them would double-count. They live in the raw log,
replay to `replay_orders` / `replay_receipts`, and are shown in the
Import tab's "Latest details". The follow-up work — matching a detail
record to its payment row and re-categorizing the payment at item level —
is a derived-layer feature on top of this raw mechanism.

## Session mechanics (the agent side, for the record)

- **One human login, then automation.** Both targets block automated
  sign-in (Amazon's "confirm your action" step, Kroger's Akamai bot
  protection at the login page). The agent maintains a persistent
  real-browser profile; a human completes the login once per session
  lifetime (days, not months).
- **Pacing and interruption are part of the design.** 1–3 s between
  Amazon pages, 3–8 s between Kroger detail calls; a CAPTCHA or a 429
  ends the run with the files fetched so far delivered — a partial fetch
  is a valid batch, and the next run picks up where the log leaves off.
- **Kroger details need the browser context.** The list endpoint accepts
  plain requests with the session cookies; the details endpoint is
  protected beyond cookies. The agent fetches both from inside the real
  browser session (in-page fetch), not from a bare HTTP client.
- **Low volume, personal use.** Both ToS frown on automation; the volume
  here is a household's own purchases, a few dozen pages a month.
- **Nothing sensitive is logged.** The agent delivers files; the
  server-side log records the fetch (source, kind, counts) — never the
  artifact content.

## Invariants (same as every other source)

- The raw layer is append-only; artifacts are created, never rewritten
  (identical content → identical path, no second copy).
- No wall-clock values in derived content; a recompute over unchanged
  inputs is byte-identical.
- Amounts are exact decimals (the extractors emit decimal strings;
  "USD 16.98" → "16.98").
- Identity is the retailer's own id (order id / receiptKey) — no
  hash-of-everything needed because the source provides one.
