"""Ledger generation: correctness, determinism, and real Beancount validation.

`accounts.beancount` is generated output (§9.2), so the generator has to be
byte-deterministic — §13's "regeneration produces no diff" is checked here
rather than assumed — and it has to produce something Beancount itself accepts,
which is why these tests shell out to `bean-check` instead of only comparing
strings.
"""

from __future__ import annotations

from personal_finance.ledger import (
    bean_check,
    generate_accounts,
    ledger_account_for,
    write_ledger,
)
from personal_finance.vocab import slug_to_component

PREFIXES = {
    "bank": "Assets:Bank",
    "brokerage": "Assets:Invest",
    "retirement": "Assets:Retirement",
    "hsa": "Assets:Retirement",
    "property": "Assets:Property",
    "credit": "Liabilities:Credit",
    "loan": "Liabilities:Loan",
    "receivable": "Assets:Receivable",
}


# --- slug rules -------------------------------------------------------------


def test_slug_becomes_camel_case_component():
    assert slug_to_component("roth-ira") == "RothIra"
    assert slug_to_component("first-fidelity") == "FirstFidelity"
    assert slug_to_component("checking") == "Checking"


def test_slug_starting_with_a_digit_is_rejected():
    """Beancount components must start with a letter. Failing here produces a
    message about the slug instead of a parse error three layers away."""
    import pytest

    with pytest.raises(ValueError):
        slug_to_component("401k-retirement")


def test_ledger_name_is_derived_from_type_and_slugs():
    entry = {"slug": "total-market", "institution": "example-invest", "type": "brokerage"}
    assert ledger_account_for(entry, PREFIXES) == "Assets:Invest:ExampleInvest:TotalMarket"


def test_property_accounts_get_the_basis_leaf():
    """§9.10: an asset is held as one unit in :Basis, with improvements
    recorded separately, so the derived name must not be the generic form."""
    entry = {"slug": "primary-residence", "institution": "household", "type": "property"}
    assert ledger_account_for(entry, PREFIXES) == "Assets:Property:PrimaryResidence:Basis"


def test_explicit_ledger_account_wins():
    entry = {
        "slug": "odd",
        "institution": "x",
        "type": "bank",
        "ledger-account": "Assets:Bank:Example:Renamed",
    }
    assert ledger_account_for(entry, PREFIXES) == "Assets:Bank:Example:Renamed"


# --- generation -------------------------------------------------------------


def test_generation_is_deterministic(filled_roots):
    from personal_finance.config import load

    accounts = load(filled_roots).accounts
    assert generate_accounts(accounts) == generate_accounts(accounts)


def test_no_wall_clock_in_generated_output(filled_roots):
    """A timestamp in a generated file guarantees a diff on every run and makes
    §13's no-diff invariant unreachable."""
    from personal_finance.config import load

    text = generate_accounts(load(filled_roots).accounts)
    import re

    assert not re.search(r"\b\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", text)


def test_booking_method_is_a_quoted_string_on_the_open_line(filled_roots):
    """Beancount v3 grammar: `open ACCT currencies "METHOD"`. An unquoted
    method, or a separate `booking` directive, is a parse error — both were
    tried and rejected by the real parser."""
    from personal_finance.config import load

    text = generate_accounts(load(filled_roots).accounts)
    assert 'USD,VTI "FIFO"' in text


def test_waived_account_carries_its_reason(filled_roots):
    """§9.7: the waiver must be visible in the ledger itself, not only in
    configuration, so a reader of the ledger knows the account is unverified."""
    from personal_finance.config import load

    text = generate_accounts(load(filled_roots).accounts)
    assert 'balance-assertions: "waived"' in text
    assert "waiver-reason:" in text


def test_commodities_are_declared_before_first_use(filled_roots):
    from personal_finance.config import load

    text = generate_accounts(load(filled_roots).accounts)
    assert text.index("commodity VTI") < text.index("USD,VTI")


def test_regenerating_an_unchanged_ledger_writes_nothing(filled_roots):
    from personal_finance.config import load

    accounts = load(filled_roots).accounts
    write_ledger(filled_roots, accounts)
    assert write_ledger(filled_roots, accounts) == [], "second write changed files"


def test_account_without_any_date_is_a_hard_error():
    """Skipping it silently would hide a configuration gap, and §2 forbids
    silent gaps."""
    import pytest

    with pytest.raises(ValueError, match="coverage-start"):
        generate_accounts([
            {
                "slug": "undated",
                "institution": "x",
                "type": "bank",
                "owner": "self",
                "ownership": "marital",
                "tax-treatment": "none",
            }
        ])


def test_unknown_account_type_is_a_hard_error():
    import pytest

    with pytest.raises(ValueError, match="no ledger prefix"):
        generate_accounts([
            {
                "slug": "weird",
                "institution": "x",
                "type": "not-a-type",
                "opened": "2020-01-01",
                "owner": "self",
                "ownership": "marital",
                "tax-treatment": "none",
            }
        ])


# --- real validation --------------------------------------------------------


def test_bean_check_passes_on_the_generated_ledger(filled_roots):
    passed, output = bean_check(filled_roots)
    assert passed, output


def test_bean_check_catches_a_broken_ledger(filled_roots):
    """The check must be able to fail. A validator that only ever returns
    success is decoration."""
    (filled_roots.ledger / "accounts.beancount").write_text(
        "2020-01-01 open Assets:Bank:Example:Checking USD\n"
        "2020-02-01 balance Assets:Bank:Example:Checking 100.00 USD\n"
        "2020-03-01 balance Assets:Bank:Example:Checking 50.00 USD\n",
        encoding="utf-8",
    )
    passed, output = bean_check(filled_roots)
    assert not passed
    assert "Balance" in output or "balance" in output
