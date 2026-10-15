# Schemas

JSON Schema (draft 2020-12) for every authoritative text artifact the system
writes: registry records, extractions, configuration, and the tax record.

A schema here is the machine-readable statement of a rule the specification
already makes in prose. Where the two disagree, the specification wins and this
directory has a bug — the same precedence `AGENTS.md` sets for `README.md`.

## Layout

| File | Covers | Spec |
|---|---|---|
| `registry-record.schema.json` | one record per raw document | §6.4 |
| `extraction.schema.json` | one T1 file per document, and its record types | §8 |
| `config-household.schema.json` | `data/config/household.yaml` | §11 |
| `config-accounts.schema.json` | `data/config/accounts.yaml` | §11, §9.7 |
| `config-employers.schema.json` | `data/config/employers.yaml` | §9.6, §11 |
| `config-plaid.schema.json` | `data/config/plaid.yaml` | §11 |
| `tax-record.schema.json` | `year.yaml`, income docs, filings, transcripts | §10 |

## Conventions used here

- **`additionalProperties: false` on records that are written by tooling.**
  A typo in a field name should fail loudly rather than sit unread in a file
  that every later consumer trusts.
- **Enums are duplicated from `reference/vocabularies/`.** The vocabularies are
  the human-readable source of truth; `tests/test_vocabularies.py` asserts the
  two agree, so the duplication is checked rather than hoped for.
- **Amounts are `pattern`-constrained strings, never JSON numbers.** §2
  requires exact decimals, and a float in a schema invites a float in code.
- **Identifiers are pattern-constrained**: `d-` + 16 hex for documents (§6.3),
  `<year>:<doc-type>:<issuer>:<recipient>[:<n>]` for tax records (§10.5).
- **Dates are `format: date` strings.** `format` is only an assertion unless a
  validator checks it; `personal_finance.validate` does.

## Validating

`jsonschema` is the validator, installed by `scripts/setup-env.sh`:

```sh
scripts/pf check --schemas        # validate everything under data/ that has a schema
```

The library is used directly rather than through `$schema` keywords in files,
because YAML has no native `$schema` convention and the file kind is decided by
location, not by a self-declaration.
