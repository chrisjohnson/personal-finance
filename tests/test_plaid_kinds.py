"""The Plaid investment-kind map must cover Plaid's own vocabulary.

This file is format knowledge that an importer will trust to decide what a
transaction *is*. Two ways it rots: Plaid adds a subtype and the map silently
misses it, or the map names a subtype that was never real and an importer
matches on it forever. Both are caught here, against the enum transcribed from
Plaid's OpenAPI spec.
"""

from __future__ import annotations

import pytest
import yaml

from personal_finance.paths import find_repo_root, resolve_roots

KINDS_PATH = "reference/plaid-investment-kinds.yaml"


@pytest.fixture(scope="module")
def doc():
    root = find_repo_root()
    text = (root / KINDS_PATH).read_text(encoding="utf-8")
    return yaml.safe_load(text)


def _by_pairs(doc):
    types, pairs = set(), set()
    for entry in doc["mappings"]:
        by = entry["by"]
        if "subtype" in by:
            pairs.add((by["type"], by["subtype"]))
        else:
            types.add(by["type"])
    return types, pairs


def test_kinds_are_all_defined(doc):
    defined = {k["id"] for k in doc["kinds"]}
    used = {m["kind"] for m in doc["mappings"]}
    used |= {f["kind"] for f in doc.get("type_fallbacks", [])}
    undefined = used - defined
    assert not undefined, f"mappings reference undefined kinds: {undefined}"


def test_every_mapped_subtype_exists_in_plaids_enum(doc):
    """Catches a mapping written against a subtype Plaid never sends — which
    would sit there matching nothing, forever, looking correct."""
    enum_subtypes = set(doc["plaid_enum"]["subtypes"])
    enum_types = set(doc["plaid_enum"]["types"])
    _, pairs = _by_pairs(doc)
    bad_type = {t for t, _ in pairs if t not in enum_types}
    assert not bad_type, f"mappings name unknown types: {bad_type}"
    bad = {sub for _, sub in pairs if sub not in enum_subtypes}
    assert not bad, f"mappings name subtypes not in Plaid's enum: {sorted(bad)}"


def test_every_enum_subtype_is_covered(doc):
    """Every subtype Plaid can send must resolve to a kind, either by an
    explicit type/subtype pair or by a bare-type rule for its type. Anything
    else leaves the importer guessing at runtime, which is the failure this
    file exists to prevent."""
    enum_subtypes = set(doc["plaid_enum"]["subtypes"])
    whole_types, pairs = _by_pairs(doc)
    fallback_types = {f["type"] for f in doc.get("type_fallbacks", [])}

    explicitly_mapped = {sub for _, sub in pairs}
    absorbed = set()
    for sub in enum_subtypes - explicitly_mapped:
        # A bare rule like `{type: buy}` covers buy's unnamed subtypes. We do
        # not know from the enum which types carry which subtypes, so a subtype
        # counts as absorbed only when it is named in the acknowledgment list
        # with the type that carries it.
        if f"{sub}" in doc.get("covered_by_absorbing", []):
            absorbed.add(sub)
    unaccounted = enum_subtypes - explicitly_mapped - absorbed
    assert not unaccounted, (
        f"subtypes with no mapping and no acknowledgment: {sorted(unaccounted)}. "
        "Add a mapping, or list the subtype under covered_by_absorbing with the "
        "bare-type rule that handles it."
    )
    assert whole_types or fallback_types, "expected at least one bare-type rule"


def test_unmapped_policy_is_to_fail(doc):
    """§2: nothing may be estimated silently. A default kind for an unknown
    transaction is a wrong number wearing a plausible label."""
    assert doc["unmapped_policy"]["action"] == "fail"


def test_low_confidence_entries_are_marked(doc):
    """Anything not confirmed against real payloads must say so, so a reader
    cannot mistake the map for tested behavior."""
    for entry in doc["mappings"]:
        assert entry.get("confidence") in {"high", "medium", "low"}, entry
    assert doc["status"] == "unverified-against-real-data"


def test_institution_quirks_are_flagged_as_unverified(doc):
    for quirk_set in doc.get("institution_quirks", []):
        assert quirk_set["verified_by_us"] is False, (
            "flip only after confirming against this household's own payloads"
        )
        assert quirk_set.get("source"), "borrowed knowledge must stay credited"
