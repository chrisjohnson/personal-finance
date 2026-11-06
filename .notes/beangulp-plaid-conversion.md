# Conversion plan — beangulp + Plaid front end

Throwaway working note. Not committed. Decision made: beangulp + Plaid is the
front end. This is just *what needs doing to convert*.

Pipeline today: `inbox → register → triage → extract → audit → generate → check → commit`
(`scripts/run-pipeline.sh`), `pf` verbs `register / extract / check / status`.

beangulp + Plaid replaces **stages 1–4 + manual document collection** for
Plaid-covered accounts. The back half (`audit → generate → check → commit`) and
everything downstream of T1 stays.

---

## The one decision that shapes the work

Where Plaid entries enter the ledger. Two paths; the work list below is mostly
shared, divergence marked [A]/[B].

- **Path A — beangulp → .bean → ledger.** The fetcher renders `.bean` (what's in
  `experiments/beangulp-plaid/`). The ledger consumes `.bean` directly. T1
  transcription is retired for Plaid entries. This is the literal "beangulp
  cron." Cost: Plaid entries bypass the T1 layer, so provenance + invariants
  must be applied to `.bean` rather than to T1 records.
- **Path B — fetch → T1 (reuse `plaid_extractors.py`) → `generate` → `check`.**
  The fetcher saves the payload as a raw doc; the *existing* Plaid extractors
  transcribe to T1; `generate`/`check` run unchanged. Reuses almost the entire
  back end; beangulp is not the renderer (the extractors are).

Note for decision-making only, not a recommendation: Path B reuses more of what
already exists and keeps provenance/invariants where they already live. Path A
is the simpler cron you described.

---

## Phase 0 — Plaid-side prerequisites (you, in the dashboard, Production)

1. **Transactions** — requested, pending.
2. Request **Investments** (brokerage) and **Liabilities** (credit/loans)
   products for the institutions you'll link.
3. (Optional) Webhooks for `ITEM_UPDATE` / login-expiry so a dead item is
   found, not discovered.

## Phase 1 — Fetch (largely done)

Done: `experiments/beangulp-plaid/plaid_beangulp.py` (sandbox + prod, accounts,
transactions, cursor `fetch`, `link_server.py`).

TODO:
- Promote out of `experiments/` into `src/` — or keep it standalone. Your call.
- Add **Investments** + **Liabilities** products (currently transactions only).
- Save **each fetch as one immutable raw document** (payload exactly as
  returned) with the cursor recorded — the spec's §7 model for Plaid.
- Register fetch docs. `pf register` already knows `plaid-*` doc types; either
  route fetches through `inbox/` or have the fetcher write `raw/` + registry
  directly.

## Phase 2 — Rules

- [A] Move payee → account mapping out of `config/rules` into **beangulp
  recipes** (one per account type).
- [B] Keep `rules.py` as-is.
- Keep the household judgment (fidelity markers, no-silent-estimates) wherever
  the entries are born.

## Phase 3 — Ledger plumbing (back end, mostly unchanged)

- **Provenance:** stamp every Plaid entry with `import-id` + `source-doc` (the
  fetch doc id). beangulp doesn't emit this — extend the recipe [A] or it's
  already done by `generate.py` from T1 [B].
- **Transfer matching:** two-sided Plaid transactions route through clearing
  accounts and get matched. Keep the existing clearing logic; feed it Plaid
  entries.
- **Positions:** investment transactions → position booking. Reuse
  `plaid_kinds.py` normalization + `securities.py`; map Plaid investment kinds
  to the position logic.
- **Balance assertions:** generate from Plaid `balance_history` / account
  balance at fetch time.
- **Invariants:** `pf check` (§13) runs unchanged over whatever the ledger now
  holds.

## Phase 4 — Retire the front end (Plaid-covered accounts only)

- Stop the monthly PDF/CSV download for covered accounts.
- Reduce `pdfstat.py` + `csvextract.py` to **backfill only** (pre-link history,
  non-Plaid institutions).
- `triage.py`: no longer needed for Plaid fetches (no doc-derived judgment
  fields). Keep it for real documents.
- `run-pipeline.sh`: add a `fetch` stage for covered accounts; keep `register`
  for the documents that still arrive.

## Phase 5 — No work (stays as-is)

- Tax record tier (T2-T): returns, transcripts, amendments, three-views.
- Securities **tax lots / cost basis** (1099-B only source).
- **Payroll:** keep collecting pay stubs — Plaid shows a net deposit, never
  gross pay / deductions / YTD.
- Invariants, registry (for non-Plaid docs), audit, config, account tree.

## Phase 6 — Backfill + cutover

- Pull pre-link history from statements via the existing parsers.
- Pick a **cutover date per account**: statements before, Plaid after.
  Reconcile the balance *at* the cutover (assert it) — that's where the two
  sources meet.
- After backfill, archive the statement parsers for covered institutions.

---

## Deduped TODO list (the actual work)

1. Plaid dashboard: enable **Investments** + **Liabilities** (Transactions
   pending).
2. Link institutions (`link_server.py`); fill `config/plaid.yaml` mapping
   (schema already exists).
3. Fetcher: add Investments + Liabilities products.
4. Fetcher: emit one immutable raw doc per fetch + register it (cursor in
   registry record).
5. Provenance glue: `source-doc` / `import-id` on every Plaid entry.
6. [A] beangulp recipes for payee → account.  [B] keep `rules.py`.
7. Investment transactions → position booking (reuse `plaid_kinds` +
   `securities.py`).
8. Balance assertions from `balance_history`.
9. Transfer matching over two-sided Plaid rows (keep clearing logic).
10. Cron: `fetch` stage in `run-pipeline.sh`; item-health runbook (re-link on
    expiry).
11. Backfill: pre-link history from statements; per-account cutover + cutover
    balance assertion.
12. Decommission: retire front-end stages for covered accounts; archive parsers
    after backfill.

## Open decisions (yours)

1. Path A (beangulp → .bean) vs Path B (fetch → T1 → generate). Determines how
   much of `generate.py` / T1 survives for Plaid entries.
2. Fetcher location: promote to `src/` or keep standalone.
3. Cutover date per account.
4. Plaid production cost: how many institutions you'll actually link
   (per-item billing).
5. Item health: webhooks vs polling; the re-link runbook.
6. Keep `pdfstat`/`csvextract` in-tree (backfill) or split into a separate
   backfill tool.
