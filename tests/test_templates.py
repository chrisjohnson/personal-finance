"""The configuration templates must be valid instances of their own schemas.

A template that does not validate is worse than no template: a human copies it,
runs the check, and concludes the tooling is broken. This test is also the guard
that keeps the templates honest about the absent-vs-null rule — a required field
is left *out*, not filled with a placeholder string that would fail its own
type.
"""

from __future__ import annotations

import yaml
import pytest

from personal_finance.paths import find_repo_root, resolve_roots
from personal_finance.templates import CONFIG_FILES, REQUIRED, unfilled
from personal_finance.validate import validate_instance

PAIRS = [
    ("household.yaml", "config-household"),
    ("accounts.yaml", "config-accounts"),
    ("employers.yaml", "config-employers"),
    ("plaid.yaml", "config-plaid"),
]


@pytest.fixture(scope="module")
def roots():
    return resolve_roots(find_repo_root())


@pytest.mark.parametrize("filename,schema_name", PAIRS)
def test_template_parses_as_yaml(filename, schema_name):
    text = CONFIG_FILES[filename]
    data = yaml.safe_load(text)
    assert isinstance(data, dict), f"{filename} does not parse to a mapping"
    assert data.get("version") == 1


@pytest.mark.parametrize("filename,schema_name", PAIRS)
def test_template_validates_against_its_schema(roots, filename, schema_name):
    data = yaml.safe_load(CONFIG_FILES[filename])
    errors = validate_instance(roots, schema_name, data, filename)
    assert not errors, "\n".join(e.render() for e in errors)


@pytest.mark.parametrize("filename,schema_name", PAIRS)
def test_template_is_self_documenting(filename, schema_name):
    """Every required key that the template leaves out must be shown in a
    comment, so the file says what belongs there rather than being silently
    incomplete."""
    text = CONFIG_FILES[filename]
    for dotted in REQUIRED.get(filename, []):
        leaf = dotted.split(".")[-1]
        assert leaf in text, f"{filename} omits {dotted} without documenting it"


def test_fresh_templates_are_reported_unanswered():
    """The whole point of the absent-vs-null rule: a brand new bootstrap must
    be detectably incomplete, not ambiguously empty."""
    household = yaml.safe_load(CONFIG_FILES["household.yaml"])
    assert "marriage-date" in unfilled(household, "household.yaml")

    accounts = yaml.safe_load(CONFIG_FILES["accounts.yaml"])
    assert any(f.startswith("accounts") for f in unfilled(accounts, "accounts.yaml"))


def test_explicit_null_counts_as_answered():
    """`state: null` means "this state has no income tax". That is an answer,
    and conflating it with an unanswered field would make households in
    no-income-tax states chase a gap that does not exist."""
    household = {
        "version": 1,
        "people": [{"id": "self"}, {"id": "spouse"}],
        "currency": "USD",
        "marriage-date": "2018-06-16",
        "tax-jurisdictions": {"federal": "federal", "state": None},
    }
    assert unfilled(household, "household.yaml") == []


def test_no_template_contains_a_magic_marker():
    """The templates used to carry `<UNKNOWN>` strings. They cannot, because a
    placeholder in a date field fails the date's own schema."""
    for filename, text in CONFIG_FILES.items():
        assert "<UNKNOWN" not in text, f"{filename} still carries a marker"
