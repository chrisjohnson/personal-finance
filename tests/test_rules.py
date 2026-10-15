"""Tests for the rules engine and the drift guards around it.

The schema and the matcher each carry a list of matchable fields. If they drift,
a rule validates and then silently does nothing — the worst failure a
configuration format can have, because the author has no way to notice. These
tests make that drift impossible.
"""

from __future__ import annotations

import json

import pytest

from personal_finance import rules as R
from personal_finance.paths import find_repo_root, resolve_roots
from personal_finance.validate import validate_instance


def make_rule(match=None, **extra):
    """`match` is a dict rather than kwargs: the field names contain hyphens,
    which Python identifiers cannot."""
    return {"id": "test-rule", "match": match or {}, "into": "Expenses:Test", **extra}


def record(fields=None, **extra):
    """Dict first, kwargs second: hyphenated T1 field names are not Python
    identifiers."""
    base = {"type": "transaction-row", "record-id": "acct:1", "date": "2024-03-01",
            "amount": "10.00", "amount-accounting": "-10.00", "raw-description": ""}
    base.update(fields or {})
    # T1 field names are hyphenated and cannot be Python identifiers, so kwargs
    # are translated rather than the tests being written in string literals.
    base.update({k.replace("_", "-"): v for k, v in extra.items()})
    return base


# --- the drift guards ----------------------------------------------------------


def test_schema_and_matcher_agree_on_matchable_fields():
    schema = json.loads(
        (find_repo_root() / "schemas/config-rules.schema.json").read_text(encoding="utf-8"))
    declared = set(schema["$defs"]["match"]["properties"])
    assert declared == R.MATCH_FIELDS, (
        f"schema knows {sorted(declared - R.MATCH_FIELDS)}, the matcher knows "
        f"{sorted(R.MATCH_FIELDS - declared)}"
    )


def test_the_example_in_the_specification_validates():
    """§9.12 shows a rule file. If the example is wrong the document is lying,
    and the first person to copy it will conclude the spec is decorative."""
    example = {
        "version": 1,
        "rules": [{
            "id": "groceries",
            "match": {"account": "example-checking",
                      "description-contains": "CORNER GROCERY"},
            "into": "Expenses:Food:Groceries",
            "tags": ["reimbursable"],
        }],
        "transfers": [{
            "id": "to-savings",
            "match": {"account": "example-checking",
                      "description-contains": "TRANSFER TO SAVINGS"},
            "transfer": "example-savings",
        }],
    }
    roots = resolve_roots(find_repo_root())
    assert not validate_instance(roots, "config-rules", example, "spec example")


# --- matching -------------------------------------------------------------------


def test_account_and_description_conditions_must_both_hold():
    rule = R._validate_rule(make_rule({"account": "checking", "description-contains": "GROCERY"}), "t")
    assert rule.applies_to(record(raw_description="CORNER GROCERY"), "checking", None)
    assert not rule.applies_to(record(raw_description="CORNER GROCERY"), "savings", None)
    assert not rule.applies_to(record(raw_description="HARDWARE STORE"), "checking", None)


def test_direction_uses_the_accounting_sign_not_the_sources():
    """A source that signs the other way must not invert what "inflow" means."""
    rule = R._validate_rule(make_rule({"direction": "inflow"}), "t")
    assert rule.applies_to(record({"amount-accounting": "50.00"}, amount="-50.00"), "a", None)
    assert not rule.applies_to(record({"amount-accounting": "-50.00"}, amount="50.00"), "a", None)


def test_amount_conditions_are_decimal_exact():
    rule = R._validate_rule(make_rule({"amount-between": ["10.00", "20.00"]}), "t")
    assert rule.applies_to(record({"amount-accounting": "-15.00"}), "a", None)
    assert not rule.applies_to(record({"amount-accounting": "-20.01"}), "a", None)
    # magnitude, so a refund of the same size matches the same rule
    assert rule.applies_to(record({"amount-accounting": "15.00"}), "a", None)


def test_category_conditions_read_the_transcribed_category():
    rule = R._validate_rule(make_rule({"category-level-1": "FOOD_AND_DRINK"}), "t")
    assert rule.applies_to(
        record(category={"level-1": "FOOD_AND_DRINK", "level-2": "GROCERY"}), "a", None)
    assert not rule.applies_to(record(category={"level-1": "UTILITIES"}), "a", None)


def test_regex_is_search_not_match():
    rule = R._validate_rule(make_rule({"description-regex": r"GROCERY #\d+"}), "t")
    assert rule.applies_to(record(raw_description="SQ 44 CORNER GROCERY #12"), "a", None)


def test_bad_regex_is_reported_with_the_rule_id():
    rule = R._validate_rule(make_rule({"description-regex": "([unclosed"}), "t")
    with pytest.raises(R.RuleError, match="bad description-regex"):
        rule.applies_to(record(), "a", None)


# --- validation --------------------------------------------------------------------


def test_unknown_match_field_is_rejected():
    """The whole reason this exists: an ignored condition widens a rule quietly."""
    with pytest.raises(R.RuleError, match="unknown match field"):
        R._validate_rule({"id": "x", "match": {"ammount-under": 5},
                          "into": "Expenses:X"}, "t")


def test_empty_match_is_rejected():
    with pytest.raises(R.RuleError, match="empty match"):
        R._validate_rule({"id": "x", "match": {}, "into": "Expenses:X"}, "t")


def test_rule_id_is_required():
    with pytest.raises(R.RuleError, match="needs an id"):
        R._validate_rule({"match": {"account": "a"}, "into": "Expenses:X"}, "t")


def test_into_must_look_like_a_ledger_account():
    with pytest.raises(R.RuleError, match="not a ledger account name"):
        R._validate_rule({"id": "x", "match": {"account": "a"}, "into": "groceries"}, "t")


def test_a_rule_cannot_be_both_categorization_and_transfer():
    with pytest.raises(R.RuleError, match="not both"):
        R._validate_rule({"id": "x", "match": {"account": "a"},
                          "into": "Expenses:X", "transfer": "y"}, "t")


# --- precedence -----------------------------------------------------------------------


def test_first_match_wins_regardless_of_specificity():
    """Documented in §9.12 as a deliberate choice; this test is what keeps it a
    choice rather than an accident."""
    rules = R.Rules(categorization=[
        R._validate_rule(make_rule({"description-contains": "GROCERY"}), "t"),
        R._validate_rule({"id": "broader", "match": {"account": "a"},
                          "into": "Expenses:Broad"}, "t"),
    ])
    account, how, rule = R.categorize(rules, record(raw_description="GROCERY"),
                                      account_slug="a")
    assert how == "rule" and rule.id == "test-rule"


def test_override_beats_every_rule():
    rules = R.Rules(
        categorization=[R._validate_rule(make_rule({"description-contains": "GROCERY"}), "t")],
        overrides={"acct:1": {"import-id": "acct:1", "into": "Expenses:Override"}},
    )
    account, how, _ = R.categorize(rules, record(raw_description="GROCERY"), account_slug="a")
    assert how == "override" and account == "Expenses:Override"


def test_ignore_override_suppresses_the_entry():
    rules = R.Rules(overrides={"acct:1": {"import-id": "acct:1", "ignore": True,
                                          "reason": "internal transfer already booked"}})
    account, how, _ = R.categorize(rules, record(), account_slug="a")
    assert how == "ignored" and account == ""


def test_unmatched_falls_to_the_uncategorized_account_by_direction():
    rules = R.Rules()
    _, how, _ = R.categorize(rules, record({"amount-accounting": "-25.00"}), account_slug="a")
    assert how == "uncategorized"
    out, _, _ = R.categorize(rules, record({"amount-accounting": "25.00"}), account_slug="a")
    assert out == R.UNCATEGORIZED_INCOME


def test_transfer_rule_posts_to_clearing():
    rules = R.Rules(transfers=[R._validate_rule(
        {"id": "mv", "match": {"description-contains": "TRANSFER"}, "transfer": "savings"}, "t")])
    account, how, _ = R.categorize(rules, record(raw_description="TRANSFER OUT"), account_slug="a")
    assert how == "transfer" and account == "Assets:Clearing:Transfers"


# --- loading -----------------------------------------------------------------------------


def test_absent_rule_files_are_not_an_error(roots):
    """A household with no rules yet still has a ledger to generate."""
    loaded = R.load(roots)
    assert loaded.empty


def test_overrides_require_an_import_id(roots):
    (roots.config / "overrides").mkdir(parents=True, exist_ok=True)
    (roots.config / "overrides" / "overrides.yaml").write_text(
        "version: 1\noverrides:\n  - into: \"Expenses:X\"\n", encoding="utf-8")
    with pytest.raises(R.RuleError, match="needs an import-id"):
        R.load(roots)
