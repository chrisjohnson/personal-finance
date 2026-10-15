"""Configuration templates written by `pf bootstrap`, and the rule for telling
an unanswered field from an answered one.

The rule, stated once because everything else follows from it:

> **A key that is absent has not been answered. A key that is present with the
> value `null` has been answered, and the answer is "none".**

This is the same distinction the specification draws elsewhere — a recorded gap
is not an unrecorded one (§2) — and it is what lets `pf check` report precisely
which fields a household still has to answer instead of grepping for a magic
string. A magic marker would also be wrong on its face: `marriage-date:
"<UNKNOWN>"` is not a date, so a template carrying one could never validate
against its own schema.

So the templates below leave required-but-unanswered keys *out*, with a comment
showing the field name and what belongs there. `REQUIRED` is the checklist
`pf check --config` compares against.
"""

from __future__ import annotations

from typing import Any

#: config file -> dotted paths that must be present before the configuration
#: counts as answered. Absence is a finding; `null` is not.
REQUIRED: dict[str, list[str]] = {
    "household.yaml": [
        "marriage-date",
        "tax-jurisdictions.state",
    ],
    "accounts.yaml": ["accounts"],
    "employers.yaml": [],
    "plaid.yaml": [],
}

#: Paths whose value must be non-empty, not merely present.
NONEMPTY: dict[str, list[str]] = {
    "accounts.yaml": ["accounts"],
}

HOUSEHOLD = """\
# Household facts (DATA_ARCHITECTURE.md §11).
#
# A key left out has not been answered; a key present with `null` has been
# answered and the answer is "none". `pf check --config` reports which fields
# are still missing. Fill them in, then re-run it.

version: 1

# Exactly two people, identified as self and spouse. Never by name (§5.6).
people:
  - id: self
    tax-role: primary
  - id: spouse
    tax-role: secondary

# --- not yet answered ------------------------------------------------------
#
# marriage-date: YYYY-MM-DD
#   The pivot for every marital-versus-separate question (§9.7, §9.9). Accounts
#   opened before it are candidates for `mixed` ownership and get `premarital`
#   lot labels.
#
# tax-jurisdictions:
#   state: <slug>
#     The state slug used in Expenses:Taxes:State:<State> (§9.3). Write
#     `state: null` if the state levies no income tax — that is an answer, and
#     a different one from leaving the key out.

# §9.1 fixes the operating currency at USD. Changing it means amending §9.1
# first: the specification and the configuration must not disagree.
currency: USD

tax-jurisdictions:
  federal: federal
  local: []

# Filing status by year: `year:` for one year, or `from:`/`to:` for a range.
# Statuses: single, married-filing-jointly, married-filing-separately,
# head-of-household, qualifying-surviving-spouse.
filing-status: []
  # - from: 2019
  #   to: 2026
  #   status: married-filing-jointly

# Where the household has lived, because state exposure follows it.
residence-history: []
  # - state: example
  #   from: 2019-01-01
  #   to: null

# Anything else that affects interpretation: a trust, a dependent, a business
# entity, an account co-owned with someone outside the household.
facts: []
"""

ACCOUNTS = """\
# Account registry (DATA_ARCHITECTURE.md §11).
#
# This file is authoritative for the ledger account tree: `pf check --ledger`
# regenerates ledger/accounts.beancount from it (§9.2). Postings go only to
# leaf accounts; the prefix comes from the `type` field, mapped in
# reference/vocabularies/account-types.yaml.
#
# An empty list here means no accounts have been recorded yet, which `pf check`
# reports as unanswered. Copy the example, fill it in, and delete what you do
# not use. `last4` is the most specific account identifier allowed outside raw/.

version: 1

accounts: []

# --- field reference -------------------------------------------------------
#
# slug                  lowercase-hyphen, stable forever (reference/account-tree.md)
# institution           institution slug
# type                  bank | brokerage | retirement | hsa | property |
#                       credit | loan | receivable | other
# last4                 2-4 digits, or null when unknown
# owner                 self | spouse | joint
# ownership             separate | marital | mixed
# tax-treatment         taxable | pretax | roth | hsa | none
# opened / closed       ISO dates or null
# coverage-start        earliest date with registered documents (§9.11)
# balance-assertions    asserted | waived (§9.7)
# waiver-reason         REQUIRED when waived: why no balance source exists
# booking-method        investment accounts only, and only Beancount v3's own
#                       strings: NONE | STRICT | FIFO | LIFO | HIFO | AVERAGE.
#                       Must match what the institution actually does (§9.8).
# existed-at-marriage   true triggers the §9.7 marriage-date assertion
# marriage-balance-docs document ids bracketing the marriage date
# marriage-balance      {date, amount, fidelity} once established
# gaps                  [{from, to, reason, unrecoverable}] (§9.11)
# opening-balance       {date, amount, source-doc}
# commodities           [{ticker, name, security-type, asset-class}]
#
# --- example ---------------------------------------------------------------
#
# - slug: example-checking
#   institution: example-bank
#   type: bank
#   last4: "0000"
#   owner: self
#   ownership: marital
#   tax-treatment: none
#   opened: 2015-04-01
#   closed: null
#   coverage-start: 2019-01-01
#   balance-assertions: asserted
#   existed-at-marriage: true
#   marriage-balance-docs:
#     - d-0000000000000000
#   gaps: []
#
# --- example: an aggregator-fed account, which cannot be balance-verified ----
#
# - slug: example-credit-card
#   institution: example-card
#   type: credit
#   last4: "0000"
#   owner: self
#   ownership: marital
#   tax-treatment: none
#   coverage-start: 2024-01-01
#   balance-assertions: waived
#   waiver-reason: >
#     Fed only by the aggregator, whose payloads carry no period-end balance
#     (§7). Transactions are complete as far as the aggregator knows; nothing
#     independently verifies that they are all of them.
"""

EMPLOYERS = """\
# Employers and pay-stub label maps (DATA_ARCHITECTURE.md §9.6, §11).
#
# Whether stubs exist for an employer, and for which date ranges, decides how
# that employer's income is recorded: itemized from stubs, or `net-only`
# deposits plus a synthetic true-up from the W-2. Employer names and label
# maps are personal data and must never appear in the public repository.
#
# An empty list is a legitimate answer for a household with no wage income, so
# unlike accounts.yaml this file is never reported as unanswered.

version: 1

employers: []

# --- field reference -------------------------------------------------------
#
# slug              used in Income:Salary:<Employer> and
#                   Assets:Clearing:Payroll:<Employer>
# person            self | spouse
# provider          payroll provider, when it differs from the employer
# stub-coverage     [{from, to, note}]; an empty list means no stubs at all
# deposit-accounts  account slugs net pay lands in
# label-map         [{label, section, ledger-account, seen-since, seen-until}]
#                   Every variant ever seen: providers rename line items and
#                   an old stub must still regenerate identically.
# known-gaps        [{year, reason}] employer-years with neither stubs nor a
#                   W-2, where no true-up can be generated (§9.6)
#
# --- example ---------------------------------------------------------------
#
# - slug: example-employer
#   person: self
#   provider: example-payroll
#   stub-coverage:
#     - from: 2019-01-01
#       to: null
#   deposit-accounts:
#     - example-checking
#   label-map:
#     - label: "Gross Pay"
#       section: earnings
#       ledger-account: "Income:Salary:ExampleEmployer"
#     - label: "Fed Withholding"
#       section: taxes
#       ledger-account: "Expenses:Taxes:Federal:Withholding"
#     - label: "Health Premium"
#       section: pre-tax-deductions
#       ledger-account: "Expenses:Payroll:PreTax:Health"
"""

PLAID = """\
# Aggregator identifiers (DATA_ARCHITECTURE.md §11).
#
# Maps aggregator item and account identifiers to local account slugs. These
# identifiers reveal the household's relationships, so they are private — but
# they are NOT credentials. No client_id, no secret, no access_token appears in
# this file or anywhere else under data/: the private repository's history is
# meant to be readable, and a token in git history is a token to rotate.
# Credentials come from the environment or from a file outside both
# repositories.
#
# An empty list is the correct state for a household that does not use an
# aggregator at all, so this file is never reported as unanswered.

version: 1

items: []

# --- field reference -------------------------------------------------------
#
# slug              local name for this linked institution connection
# institution       institution slug, matching config/accounts.yaml
# item-id           the aggregator's item identifier
# environment       production | development | sandbox — recorded because a
#                   sandbox item must never be mistaken for real data
# products          [transactions, investments, liabilities, auth, assets]
# cursor            last sync cursor for the item; each fetch's registry record
#                   also stores it (§7)
# accounts[]        plaid-account-id, account-slug (must exist in
#                   accounts.yaml), mask, name, official-name, type, subtype
#
# --- example ---------------------------------------------------------------
#
# - slug: example-bank-item
#   institution: example-bank
#   item-id: item-sandbox-abc123
#   environment: sandbox
#   products: [transactions]
#   cursor: null
#   accounts:
#     - plaid-account-id: account-sandbox-xyz789
#       account-slug: example-checking
#       mask: "0000"
#       type: depository
#       subtype: checking
"""

#: Written file name -> template text.
CONFIG_FILES = {
    "household.yaml": HOUSEHOLD,
    "accounts.yaml": ACCOUNTS,
    "employers.yaml": EMPLOYERS,
    "plaid.yaml": PLAID,
}


def _lookup(data: Any, dotted: str):
    """Resolve `a.b.c` against nested dicts. Returns (found, value)."""
    current = data
    for part in dotted.split("."):
        if not isinstance(current, dict) or part not in current:
            return False, None
        current = current[part]
    return True, current


def unfilled(parsed: dict, filename: str) -> list[str]:
    """Dotted paths in `filename` that have not been answered yet.

    Absent keys and empty required lists are findings. Explicit `null` is not:
    it means the question was answered with "none".
    """
    findings: list[str] = []
    for dotted in REQUIRED.get(filename, []):
        found, _ = _lookup(parsed, dotted)
        if not found:
            findings.append(dotted)
    for dotted in NONEMPTY.get(filename, []):
        found, value = _lookup(parsed, dotted)
        if found and not value:
            findings.append(f"{dotted} (empty)")
    return findings
