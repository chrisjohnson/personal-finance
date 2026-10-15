"""Resolve a Plaid investment `type`/`subtype` pair to a semantic kind.

The map itself lives in `reference/plaid-investment-kinds.yaml` — it is format
knowledge, so it belongs in the public repository where a reader can argue with
it, and `tests/test_plaid_kinds.py` holds it against Plaid's own enum.

`classify` fails loudly on an unmapped pair, because the file's
`unmapped_policy` says so and because the alternative is worse: a transaction
defaulted to a plausible kind produces a ledger that balances and is wrong.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from .paths import Roots

KINDS_FILE = "reference/plaid-investment-kinds.yaml"


class UnknownTransaction(Exception):
    """Plaid sent a pair this map does not cover.

    Not an `ExtractionError`: the distinction matters at the caller, because an
    unknown pair is fixed by editing a reference file, while an extraction error
    is fixed by changing a parser.
    """


@dataclass(frozen=True)
class Kind:
    kind: str
    confidence: str
    reinvested: bool = False
    term: str | None = None
    tax_character: str | None = None
    disambiguate: str | None = None
    note: str | None = None
    source: str = ""

    @property
    def needs_review(self) -> bool:
        return self.disambiguate == "human-review"


def normalize(text: object) -> str:
    """Case- and whitespace-insensitive comparison key for map lookups."""
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


_normalize = normalize


@lru_cache(maxsize=8)
def _load(path_str: str) -> dict:
    with Path(path_str).open(encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def load(roots: Roots) -> dict:
    return _load(str(roots.repo / KINDS_FILE))


def classify(
    roots: Roots,
    *,
    tx_type: str,
    subtype: str | None,
    institution: str | None = None,
    name: str | None = None,
) -> Kind:
    """Resolve one pair, applying institution quirks first.

    Quirks are keyed on the payload's `name` as well as its type/subtype,
    because that is how the documented Vanguard behavior is distinguishable:
    the same `cash`/`deposit` pair means a contribution in general and a
    money-market sweep when the name says "Sweep out".
    """
    data = load(roots)
    quirks = _quirk_for(data, institution, tx_type, subtype, name)
    if quirks is not None:
        return quirks

    want_type = _normalize(tx_type)
    want_subtype = _normalize(subtype)

    best: dict | None = None
    best_specificity = -1
    for entry in data.get("mappings") or []:
        by = entry.get("by") or {}
        if _normalize(by.get("type")) != want_type:
            continue
        entry_subtype = by.get("subtype")
        if entry_subtype is None:
            specificity = 0  # bare-type rule
        elif _normalize(entry_subtype) == want_subtype:
            specificity = 2
        else:
            continue
        if specificity > best_specificity:
            best, best_specificity = entry, specificity

    if best is None:
        for fallback in data.get("type_fallbacks") or []:
            if _normalize(fallback.get("type")) == want_type:
                best = fallback
                break

    if best is None:
        raise UnknownTransaction(
            f"unmapped Plaid investment transaction type={tx_type!r} "
            f"subtype={subtype!r}. Add it to {KINDS_FILE} with a confidence "
            "level, or record an override for the specific record. The map's "
            "unmapped_policy is `fail`: defaulting an unknown transaction to a "
            "plausible kind is a wrong number nobody will think to check."
        )

    return Kind(
        kind=best["kind"],
        confidence=best.get("confidence", "medium"),
        reinvested=bool(best.get("reinvested", False)),
        term=best.get("term"),
        tax_character=best.get("tax-character"),
        disambiguate=best.get("disambiguate"),
        note=best.get("note"),
        source="map",
    )


def _quirk_for(
    data: dict, institution: str | None, tx_type: str, subtype: str | None, name: str | None
) -> Kind | None:
    """Institution-specific behavior, checked before the generic map.

    Quirks key on the payload's `name` as well as type/subtype because that is
    how the documented Vanguard sweeps are distinguishable: the same
    `cash`/`deposit` pair means a contribution in general and a money-market
    sweep when the name says "Sweep out".
    """
    if not institution:
        return None
    want_type = _normalize(tx_type)
    want_subtype = _normalize(subtype)
    want_name = _normalize(name)
    for group in data.get("institution_quirks") or []:
        if _normalize(group.get("institution")) != _normalize(institution):
            continue
        for quirk in group.get("quirks") or []:
            observed = quirk.get("observed") or {}
            if _normalize(observed.get("type")) != want_type:
                continue
            if observed.get("subtype") and _normalize(observed["subtype"]) != want_subtype:
                continue
            names = observed.get("names")
            if names and want_name not in {_normalize(n) for n in names}:
                continue
            return Kind(
                kind=quirk["means"],
                confidence="medium",
                note=f"institution quirk ({institution}); unverified by us",
                source=f"quirk:{institution}",
            )
    return None


def kinds(roots: Roots) -> dict[str, dict]:
    """kind id -> definition, for callers that need the ledger shape."""
    return {k["id"]: k for k in load(roots).get("kinds") or []}
