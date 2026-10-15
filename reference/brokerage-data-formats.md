# Brokerage and bank data formats

Format knowledge, not acquisition planning. This file describes the shapes of
machine-readable financial exports so that extractors can be written against
them. Which institutions a particular household uses, and how it obtains each
data type from them, is private configuration — the selection of institutions is
itself relationship-revealing, and no pattern-matching guard catches that
(§7.1, AGENTS.md Rule 1).

Confidence tags used below:

- **[S]** — the OFX/Open Financial specification defines it.
- **[P]** — observed in real-format files held by maintained third-party
  importers; the standard permits it, practice varies.
- **[U]** — reported but not verified here; treat as a hypothesis to confirm
  against a real file before depending on it.

---

## 1. OFX / QFX

OFX is a SGML-flavoured format (v1) or XML (v2.x); QFX is Intuit's OFX variant
with extra tags. A response is a series of named message sets, each containing
signed transactions, positions, balances, and a security list. Amounts are
**decimal text with an explicit sign** — no floating point anywhere, which is
what makes the format safe to parse under §2.

### 1.1 Investment transaction list — `INVTRANLIST`

The core transaction stream. Each entry is one of the typed transactions below,
all sharing these fields [S]:

| Tag | Meaning | Notes for extraction |
|---|---|---|
| `FITID` | Institution's unique transaction id | **This is the §8 record-id.** Stable across downloads, so overlapping fetches deduplicate for free. Prefer it over any hash of fields. |
| `TRNTYPE` | Transaction type | `BUYMSG`, `SELLMSG`, `INCOME`, `DIVIDEND`, `INTEREST`, `FEE`, `REINVEST`, `TRANSFER`, `401K`, … |
| `DTTRADE` | Trade date | `YYYYMMDD[HHMMSS[-UTC]]` |
| `DTSETTLE` | Settlement date | Often differs from `DTTRADE`. §9.4 makes the *posted/settled* date the ledger date; keep both. |
| `SECID` | Security reference | Join to `SECLISTMSGSRKRS` on `UNIQUEID` + `UNIQUEIDTYPE`. |
| `UNITS` | Quantity | Signed; negative for sells in some producers. |
| `UNITPRICE` | Price per unit | **Precision varies by producer** — some truncate to 2 decimals where the underlying data had 4. When it does, `price × quantity ≠ amount`, and inferring the price risks drifting cost basis away from the broker's own figure. Treat a mismatch as a data-quality finding, not something to paper over. |
| `TOTAL` | Cash total | Sign convention: positive = cash out of the account for buys. Verify per producer. |
| `FEES` | Commission/fees | Separate from `TOTAL` inconsistently across producers. |
| `MEMO` | Free text | Preserve verbatim as `raw-description` (§8). |

Typed payloads add: `BUYINFO`/`SELLINFO` (`BUYTYPE`/`SELLTYPE`, `UNITS`,
`TOTAL`, `POSTTYPE` long/short), `INCOMEINFO` (`INCOMETYPE` = CGLONG/CGSHORT/
DIV/INT, `AMOUNT`, `TAXEXEMPT`, `WITHHOLDINGDATE`), `REINVESTINFO`,
`SECLISTMSGSRKRS`.

**Notably absent in practice [P]:** `COSTBASIS` is defined in the spec but
frequently omitted by real producers. Do not plan on receiving per-lot basis
from a transaction feed; the tax form is usually the only complete record.

### 1.2 Positions — `INVPOSLIST`

A snapshot of holdings, one entry per security [S]:

| Tag | Meaning |
|---|---|
| `POSFITID` | Position id |
| `SECID` | Security reference |
| `UNITS` | Quantity held |
| `UNITPRICE` | Price per unit |
| `MKTVAL` | Market value |
| `DTPRICEASOF` | As-of date for that price |
| `POSTYPE` | `LONG` / `SHORT` |
| `REINVDIV`, `REINVCG` | Reinvested dividends / capital gains to date |
| `INV401KSOURCE` | Which contribution bucket this position belongs to |

`UNITS × UNITPRICE` should equal `MKTVAL` within a small tolerance — this is the
internal-totals check §8 requires, and it catches a mis-parsed field rather than
producing rounding noise, provided the tolerance is loose enough to absorb
per-lot rounding (a whole-dollar tolerance is usually right; a cent is not).

### 1.3 Retirement plan detail — `INV401K`, `INV401KBAL`

The most useful thing in the format for payroll reconciliation, and the thing
aggregators generally do **not** carry [S]:

| Tag | Meaning |
|---|---|
| `CONTRIBUTIONTYPE` | `PRETAX`, `AFTERTAX`, `MATCH`, `PROFITSHARING`, `ROLLOVER`, `OTHERVEST`, `OTHERNONVEST` |
| `CURRENTVESTEDPERCENT` | Vesting percentage |
| `INV401KBAL` | Per-bucket balance on a position |

This maps almost directly onto the clearing-account structure in §9.6: employee
deferrals, employer match, and vesting each become distinguishable without
inference. Where a plan's data arrives in this shape, prefer it to any
aggregator feed.

### 1.4 Balances — `LEDGERBAL` / `BANKACCTFROM`

| Tag | Meaning |
|---|---|
| `DTASOF` | Balance as-of date |
| `LEDGERBAL` | Ledger (period-end) balance |
| `AVAILBAL` | Available balance |

**Frequently absent in investment responses [P].** When it is missing there is no
period-end balance in the file, and §9.7's waiver applies unless a printed
statement supplies one. Do not substitute a computed total from positions for a
ledger balance: it is a different quantity (it excludes cash in flight, pending
settlements, and accrued items) and asserting against it will fail in ways that
look like data loss.

### 1.5 Known structural gaps

- **Unsettled or pending trades may be absent entirely** from the transaction
  feed [P]. If a household's data shows a trade on the statement but not in the
  export, that is a producer behaviour, not a parser bug — and it is exactly the
  class of gap §9.11 exists to record rather than paper over.
- **Money-market funds are often "cash" to the institution and a security to the
  format.** Sweeps may arrive as a transfer, a fee, an interest credit, or a
  deposit depending on producer and era. Any importer keyed only on transaction
  type will mis-book one of those. See `plaid-investment-kinds.yaml` for a worked
  example of encoding this as data rather than conditionals.
- **The `OFX` header block carries `PRIORSTATE`/`STATE` cursors.** Treat them as
  the delta cursor described in §7 and record them on the registry entry.

---

## 2. Spreadsheet exports (CSV)

Institutions commonly offer a "download to spreadsheet" option. Two patterns
recur, and neither is usually documented publicly by the provider, so the header
row is the specification.

### 2.1 Transaction history exports

Typical columns: date, action/type, symbol, description, quantity, price, fees,
commission, amount, settlement date, account.

Properties to expect:

- **No period-end balance.** A transaction list almost never carries the running
  or closing balance. This is the single most common reason a native export is
  insufficient on its own and a statement PDF is still needed (§9.7).
- **Price precision may be truncated** relative to the institution's internal
  figure, breaking `price × quantity = amount`. Record the raw values and let the
  totals check surface it rather than silently recomputing.
- **Column order is not stable.** Producers have reordered columns while keeping
  the header text, and vice versa. **Map by header name, never by position**, and
  fail loudly when an expected header is absent — a positional parser will
  silently swap two numeric columns and produce a ledger that balances and is
  wrong.
- **Retirement-plan rows often use different action vocabularies** than
  brokerage rows in the same file, and may omit the symbol entirely. Treat an
  employer-plan section as its own format with its own extractor rather than a
  special case inside the brokerage one.
- **Encoding**: watch for a UTF-8 BOM on the first header name. It will not match
  a literal `"Date"` comparison and the failure looks like a missing column.
- **Date ranges are often capped** on the UI, sometimes in fixed increments.
  Historical depth is a property of the export, not of the account.

### 2.2 Position / holdings exports

Typical columns: account, symbol, description, quantity, last price, day gain,
total gain, percent of account, cost basis total, average cost basis, type.

- **Aggregate basis, not per-lot.** `Average Cost Basis` is a summary, not the
  lot table. Tax lots generally require the tax form.
- **No balance column.** Same gap as transactions: a positions file is not a
  statement.
- **`Last price` may be stale** relative to the as-of date. Record both and let
  the value check decide.

---

## 3. What structured exports consistently fail to provide

Worth stating plainly, because it determines how much parsing effort belongs
where. Across the common institutional export formats, these are the recurring
absences:

| data | usually available as |
|---|---|
| transactions with stable ids | OFX/QFX, CSV |
| positions and market value | OFX/QFX, CSV |
| retirement contribution buckets | OFX/QFX (`INV401K*`) — rarely elsewhere |
| **period-end balance** | **statement PDF only**, in most cases |
| **tax lots / per-lot basis** | **tax form PDF only**, in most cases |
| **tax documents** | **PDF only** |
| official performance and fee reporting | **PDF only** |

The bolded rows are why tier 3 of the §7.1 hierarchy is not a fallback for
institutions with poor APIs — it is the authoritative record for a whole class of
data everywhere, and the extraction and verification machinery in §8 applies to it
just as it does to anything else.
