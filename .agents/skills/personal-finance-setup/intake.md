# Intake questions

The interview script for `personal-finance-setup`. Ask these in order, batched by
section. Write answers straight into `data/config/` as each section completes —
do not collect everything and write it at the end.

**Never ask for:** a full account number, an SSN or TIN, a routing number, a
password, or a Plaid access token. None of them have a home in configuration,
and once one is in a chat transcript it is there permanently.

**Reporting rule:** when you summarize progress back to the user or into a commit
message, name the field, not the value. "state is set" — not the value.

---

## A. Household → `household.yaml`

Ask together.

1. Is the two-person `self` / `spouse` shape right?
   *If not:* stop. That is a change to §1 of the specification, not a
   configuration edit. Say so and don't improvise.
2. State of residence now, and any states before that.
   *If the state has no income tax:* write `state: null`. That is an answer.
   Leaving the key out means "not answered yet" and `pf check` will keep asking.
3. Filing status by year, or a range if it has been constant.
4. Any locality with its own return or withholding.
5. Anything else that changes how the numbers should be read: dependents, a
   trust, a business entity, an account co-owned with someone outside the
   household.

Confirm: operating currency USD. If it is not USD, stop — §9.1 fixes it and the
amendment has to come first.

## B. Institutions → feeds `accounts.yaml` and `plaid.yaml`

One line each, `slug | kind`. Ask for the full set including institutions they
expect to add later, because slugs are load-bearing and renaming one later means
rewriting every reference to it.

Kinds: `bank`, `credit`, `brokerage`, `retirement`, `hsa`, `loan`, `payroll`,
`tax-authority`.

Slugs are lowercase-hyphen: `first-example-bank`, not `First Example Bank`.

## C. Accounts → `accounts.yaml`

The long one. Offer two formats and let them pick: a table they fill in, or
talking through it account by account while you write.

For each account:

```
slug | institution | type | last4 | owner | tax-treatment |
opened | coverage-start | balance-source
```

Then the conditional ones:

- **Investment accounts:** booking method — `NONE`, `STRICT`, `FIFO`, `LIFO`,
  `HIFO`, `AVERAGE`. It must match what the institution actually does, or ledger
  cost basis will disagree with the 1099-B. Mutual funds are usually `AVERAGE`.
- **Investment accounts:** which securities are held, if they know off-hand.
  This can be filled in later from statements; do not block on it.
Two fields people conflate — say the distinction out loud:

| Field | Question it answers |
|---|---|
| `owner` | Whose name is the account in? `self`, `spouse`, `joint` |
| `tax-treatment` | How is it taxed? `taxable`, `pretax`, `roth`, `hsa`, `none` |

`owner` is identity and nothing more. The system does not classify property as
marital or separate (§9.9), so there is no second ownership axis here. A joint
account is `owner: joint`: a statement about titling, not about anything legal
beyond it.

For `balance-source`:

- **`asserted`** — a statement or document exists that states a period-end
  balance.
- **`waived`** — no such source exists, typically an aggregator-only account.
  Requires `waiver-reason` saying why. Be explicit with the user about what this
  costs them: transactions still import and still carry provenance, but nothing
  independently verifies the transaction stream is *complete*. That is what a
  balance assertion catches.

For anything they cannot answer: leave the key out, or record a gap in `gaps:`
with a reason and, if it applies, `unrecoverable: true`. An unrecorded gap turns
into a wrong answer later; a recorded one is just a known limit.

## D. Employers → `employers.yaml`

One line each: `slug | person | stub coverage | payroll provider`.

Then, per employer:

- **Which date ranges do you have pay stubs for?** Not "yes/no" — ranges. Most
  households have stubs for some years and not others, and the boundary decides
  which years are `itemized` and which get a synthetic true-up.
- **If no stubs:** explain what that means before recording it. Income for that
  employer will be recorded as Medicare wages from the W-2, not true gross pay;
  pre-tax deductions like health premiums will be invisible on both sides; and
  during a year whose W-2 has not arrived, the honest description of that income
  is "net pay received to date", not salary. The user should hear this before
  the config is written, not after the first report looks odd.
- **Pay-stub labels**, if they have a stub in front of them: the printed label
  for gross, each tax, and each deduction, mapped to a ledger account. Providers
  rename line items over time, so the map accumulates variants rather than
  replacing them.
- **Which account(s) does net pay land in?**

## E. Aggregator (Plaid) → `plaid.yaml`

Only if they use or plan to use one.

1. Which accounts from section C will be aggregator-fed, and which come from
   statements or exports?
2. Do they have Plaid credentials at all yet, or is this prospective?
3. If they have item identifiers: `item-id` per institution, and the aggregator's
   `account_id` per account mapped to the local slug.

**Do not collect access tokens, client secrets, or API keys.** They have no place
in configuration at all — §11 puts credentials outside both repositories. If the
user offers one, decline and explain that the private repo's history is meant to
be readable.

Note for them: Plaid's transaction history reaches back at most 730 days, so an
aggregator is a forward-looking feed, not a way to recover history. Older data
comes from institution downloads.

## F. Tax record

Just the inventory — the tax record itself is filled when documents are
registered, which is separate work.

1. Which tax years do you have documents for?
2. Federal, which state, which localities?
3. Any amended returns? Which years, and roughly why.
   *Why it matters:* an amended return is stored as a complete snapshot, not a
   patch, and the pair of them shows which income documents were missing from
   the original (§10.3).

## G. Known gaps

Ask this last, when they have the whole picture in front of them.

> What do you already know is missing and probably cannot be recovered?

Purged statements from an institution that only keeps two years, a 1099 that was
never received, an account you can no longer log into, a closed card whose
history went with it. Recording these now means they show up as documented gaps
in the data-quality view instead of being rediscovered as a wrong number years
later.

---

## Closing the interview

Run:

```bash
scripts/pf check --config
scripts/pf check --ledger
```

`check --config` lists exactly which fields are still unanswered. Read that list
back to the user as *fields*, and ask whether they want to answer any of them now
or consciously defer them. A deferred field is fine; an unnoticed one is not.

Then commit `data/` with a message that explains the decisions — which accounts
which employers have no stubs, which accounts cannot be
balance-verified. This history is the audit trail for the record, so "add config" is not an
acceptable message.
