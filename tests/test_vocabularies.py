"""The vocabularies in reference/ and the enums in schemas/ must agree.

The vocabularies are the human-readable source of truth; the schemas are what
the tooling enforces. Duplicating a list across the two is the classic way for
a contract to rot silently — someone adds a doc type to the YAML, nothing
complains, and the registry then refuses a legitimate record. These tests make
the drift loud instead.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

REAL_REPO = Path(__file__).resolve().parents[1]


def schema(name: str) -> dict:
    with (REAL_REPO / "schemas" / f"{name}.schema.json").open(encoding="utf-8") as handle:
        return json.load(handle)


def vocab(name: str) -> dict:
    with (REAL_REPO / "reference" / "vocabularies" / f"{name}.yaml").open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def enum(values: list[dict]) -> list[str]:
    return [v["id"] for v in values]


def test_every_vocabulary_has_unique_ids():
    for name in ("doc-types", "fidelity-levels", "metadata-keys", "tags", "account-types"):
        ids = enum(vocab(name)["values"])
        assert len(ids) == len(set(ids)), f"duplicate id in {name}"


def test_registry_doc_type_enum_matches_the_vocabulary():
    schema_enum = schema("registry-record")["properties"]["doc-type"]["enum"]
    assert schema_enum == enum(vocab("doc-types")["values"])


def test_account_type_enum_matches_the_vocabulary():
    schema_enum = [
        v for v in schema("config-accounts")["$defs"]["account"]["properties"]["type"]["enum"]
    ]
    assert schema_enum == enum(vocab("account-types")["values"])


def test_account_types_all_have_a_ledger_prefix_except_other():
    values = vocab("account-types")["values"]
    missing = [v["id"] for v in values if not v.get("ledger_prefix") and v["id"] != "other"]
    assert not missing, f"types with no ledger prefix: {missing}"


@pytest.mark.parametrize(
    "field,vocab_name",
    [
        ("ownership", "ownership"),
        ("tax-treatment", "tax-treatment"),
        ("balance-assertions", "balance-assertions"),
        ("booking-method", "booking-methods"),
    ],
)
def test_account_enums_match_the_grouped_vocabulary(field, vocab_name):
    values = vocab("enums")["vocabularies"][vocab_name]["values"]
    schema_enum = schema("config-accounts")["$defs"]["account"]["properties"][field]["enum"]
    expected = [v["id"] for v in values]
    # The schema additionally admits null for fields where "unknown" is legal.
    if None in schema_enum:
        assert [s for s in schema_enum if s is not None] == expected
    else:
        assert schema_enum == expected


def test_owner_enum_matches():
    values = [v["id"] for v in vocab("enums")["vocabularies"]["owners"]["values"]]
    assert schema("registry-record")["properties"]["owner"]["enum"] == values
    assert schema("config-accounts")["$defs"]["account"]["properties"]["owner"]["enum"] == values


def test_fidelity_levels_cover_the_schema_subsets():
    """config-accounts allows a subset of fidelity levels for an anchored
    marriage balance: only levels that make sense for a single asserted
    figure. The subset must still be a subset."""
    all_levels = set(enum(vocab("fidelity-levels")["values"]))
    subset = set(
        schema("config-accounts")["$defs"]["account"]["properties"]["marriage-balance"][
            "properties"
        ]["fidelity"]["enum"]
    )
    assert subset <= all_levels, f"{subset - all_levels} is not a fidelity level"


def test_metadata_keys_document_the_keys_the_ledger_emits():
    """`pf check --ledger` writes owner/ownership/tax-treatment/slug/
    balance-assertions/waiver-reason onto open directives. Every key it can
    emit must be in the vocabulary, or the vocabulary has silently fallen
    behind the generator."""
    keys = {v["id"] for v in vocab("metadata-keys")["values"]}
    emitted = {
        "owner",
        "ownership",
        "tax-treatment",
        "slug",
        "last4",
        "balance-assertions",
        "waiver-reason",
    }
    assert emitted <= keys, f"emitted but undocumented: {emitted - keys}"


def test_vocabulary_files_declare_their_kind():
    for path in (REAL_REPO / "reference" / "vocabularies").glob("*.yaml"):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        assert data.get("kind"), f"{path.name} has no kind"
        assert data.get("version"), f"{path.name} has no version"
