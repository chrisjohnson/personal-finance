# Synthetic fixtures only

Everything in this directory is **invented**. AGENTS.md Rule 1 and
`DATA_ARCHITECTURE.md` §5.2 forbid the one shortcut that would be tempting
here: taking a real document and redacting it.

> Test fixtures are synthetic. They may imitate real formats. They must never
> be produced by redacting real documents — redaction is error-prone, and a
> missed field is permanent history in a public repo.

A redaction pass misses things: a name in a PDF header, an account number in an
unlabeled column, a date that only looks like a statement date but is actually
the marriage date. Once committed, the miss is forever, and the repository is
public.

## What belongs here

- Institution file formats imitated from scratch: same headers, same column
  order, same quirks, fabricated values.
- Expected outputs: the registry records and extractions the tooling should
  produce from those inputs.
- Deliberately awkward cases: a duplicate transaction on one day, a pending
  row that must be excluded, a statement whose totals do not add, an
  aggregator payload with a `modified` and a `removed` entry.

## Conventions

- Amounts are round and obviously fake: `10.00`, `25.00`, `100.00`.
- Account identifiers use `0000`, `0001`, `0002` in sequence.
- Dates use the sandbox range the fixtures were written for, never a date that
  could be a real household event.
- Names use `Example …` forms.
- Any digit run of 9 or more must also be listed in `../../leakcheck.allow`
  with a comment saying what it is, so the pre-commit check stays green and the
  list of fake numbers stays auditable.

## What is here

One synthetic household, described in `scenario.yaml`, so a fixture cannot
quietly invent an account id no other fixture recognizes.

| Path | Imitates | Exercises |
|---|---|---|
| `plaid/transactions-sync.json` | `/transactions/sync` | added, modified, removed, a cursor, a pending row, a transaction appearing in two delta categories |
| `plaid/holdings.json` | `/investments/holdings/get` | securities, positions, tax lots, and a holding with none |
| `plaid/investment-transactions.json` | `/investments/transactions/get` | buy, sell, reinvested dividend, contribution, and a money-market sweep arriving under two different type/subtype pairs |
| `plaid/liabilities.json` | `/liabilities/get` | credit, mortgage, student; includes `account_number` fields the extractor must withhold |
| `pdf/example-statement.pdf` | a bank statement with a text layer | the register-only path: hashed, recorded, and extracted as `raw-payload` |
| `csv/example-checking-2024-03.csv` | a bank CSV export | registration of a format with no extractor yet |

`test_fixtures.py` loads all of them through the real pipeline — inbox, register,
finalize, extract — and validates every output against the published schemas.

## Status

The Plaid extractors and the registration path are covered by this corpus plus
inline payloads in `test_registry.py`, `test_extraction.py`,
`test_plaid_transactions.py`, `test_plaid_investments.py`, and
`test_plaid_liabilities.py`. Not yet covered: OFX, pay stubs, and tax forms,
which have no extractors.
