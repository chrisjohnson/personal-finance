# Account naming conventions

This is the human-readable companion to `DATA_ARCHITECTURE.md` §9.3. The
specification is authoritative; this file exists to answer the questions that
come up when actually naming an account, and to record the slug rules that
§9.3 assumes but does not spell out.

## The tree

```
Assets:Bank:<Institution>:<Account>
Assets:Invest:<Institution>:<Account>              taxable brokerage
Assets:Retirement:<Institution>:<Account>          401(k), IRA, Roth IRA, HSA
Assets:Property:<Asset>:Basis                      a physical asset held as a commodity
Assets:Property:<Asset>:Improvements               capital improvements, in USD
Assets:Clearing:Transfers                          §9.6
Assets:Clearing:Payroll:<Employer>                 §9.6
Assets:Receivable:Tax:<Jurisdiction>               refunds owed but not yet received
Liabilities:Credit:<Issuer>:<Card>
Liabilities:Loan:<Lender>:<Loan>                   mortgages, auto loans
Income:Salary:<Employer>
Income:Bonus:<Employer>
Income:Imputed:<Employer>                          non-cash taxable compensation
Income:Benefits:<Employer>:<Benefit>               employer match, HSA contributions
Income:Invest:Dividends:Qualified | Ordinary
Income:Invest:Interest:Taxable | Exempt
Income:Invest:Gains                                realized gains (character from 1099-B)
Income:TaxRefund:<Jurisdiction>
Expenses:Taxes:Federal:Withholding | Estimated | Payment
Expenses:Taxes:FICA:SocialSecurity | Medicare
Expenses:Taxes:State:<State>:Withholding | Estimated | Payment
Expenses:Taxes:Local:<Locality>
Expenses:Payroll:PreTax:<Deduction>                health premiums, FSA, etc.
Expenses:Payroll:PostTax:<Deduction>
Expenses:Payroll:Unitemized:<Employer>             residual for un-stubbed payroll
Expenses:<Category>:<Subcategory>                  ordinary spending
Expenses:Uncategorized                             awaiting a rule
Equity:Opening-Balances
```

Postings go only to leaf accounts. A parent such as `Assets:Bank` exists to
scope queries and to let a balance assertion on a parent cover its subaccounts
(§9.7); it never receives a posting.

## Slug rules

`config/accounts.yaml` holds the canonical slug for every account. The ledger
name is derived from it, so the rules are mechanical:

| Rule | Detail |
|---|---|
| Character set | lowercase letters, digits, and `-`. No spaces, no underscores. |
| Word separation | `-` in the slug becomes `CamelCase` in the ledger name: `roth-ira` → `RothIra`. |
| Institution component | the institution slug, capitalized the same way: `first-fidelity` → `FirstFidelity`. |
| Stability | a slug never changes once documents reference it. An account that is renamed by its institution keeps its original slug and gains a `note`. |
| Uniqueness | slugs are unique across the household, not merely within an institution, because `last4` alone is not unique and the registry keys on the slug. |

Beancount account components must start with a letter and contain only
alphanumerics and `-`, so a slug beginning with a digit is rejected at
validation time rather than producing a ledger that will not parse.

## What is deliberately *not* in a name

Which person holds an account. §9.9 records it as metadata on the `open`
directive (`owner`) because ownership can change over time and renaming an
account would rewrite history — and history is the one thing this system is
trying to preserve. The system goes no further than that: it does not classify
property as marital or separate.

## Clearing accounts

Two families exist only to make independently-imported documents matchable:

- `Assets:Clearing:Transfers` — both sides of a movement between two household
  accounts post here and are paired with a `^xfer-<id>` link. A residual
  balance is a visible signal of missing or mismatched data (§9.6).
- `Assets:Clearing:Payroll:<Employer>` — one per employer, created from
  `config/employers.yaml`, never declared in `accounts.yaml`.

Neither is user-registerable. The tooling creates them and refuses a
configuration entry that tries to.

## Adding an account

1. Add the entry to `config/accounts.yaml` with its type from
   `vocabularies/account-types.yaml`, which supplies the ledger prefix.
2. Regenerate `ledger/accounts.beancount`. It is generated output (§9.2);
   hand-editing it is a defect and the next regeneration will erase the edit.
3. Record the coverage start date, and any known gaps, in the same commit.
4. Set `owner` to `self`, `spouse`, or `joint`. Nothing in the tree encodes
   whose it is, so an account that is genuinely one person's still has to say
   so here.
