"""Investment transaction classification.

The type/subtype map lives in ``reference/plaid-investment-kinds.yaml`` at
the repository root — shared format knowledge, single source of truth with
the rest of the system. An unmapped pair is a **hard error**: defaulting an
unknown transaction to a plausible kind produces a ledger that balances and
is wrong (the map's unmapped_policy is ``fail``).

Status: the map is unverified against real Plaid payloads (see the file's
own header). Book with eyes open until a live 1099-B/statement cross-check
says otherwise.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache

import yaml

from . import config

KINDS_FILE = "plaid-investment-kinds.yaml"


class UnknownTransaction(Exception):
    """Plaid sent a type/subtype pair the map does not cover."""


@dataclass(frozen=True)
class Kind:
    kind: str
    confidence: str = "medium"
    reinvested: bool = False
    term: str | None = None
    tax_character: str | None = None
    source: str = ""


def _normalize(text: object) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


@lru_cache(maxsize=1)
def _load() -> dict:
    path = config.reference_file(KINDS_FILE)
    with path.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def classify(tx_type: str, subtype: str | None = None,
             name: str | None = None) -> Kind:
    """Resolve one type/subtype pair (institution quirks checked first)."""
    data = _load()
    quirk = _quirk_for(data, tx_type, subtype, name)
    if quirk is not None:
        return quirk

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
            specificity = 0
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
            f"subtype={subtype!r}. Add it to reference/{KINDS_FILE}."
        )

    return Kind(
        kind=best["kind"],
        confidence=best.get("confidence", "medium"),
        reinvested=bool(best.get("reinvested", False)),
        term=best.get("term"),
        tax_character=best.get("tax-character"),
        source="map",
    )


def _quirk_for(data: dict, tx_type: str, subtype: str | None,
               name: str | None) -> Kind | None:
    """Institution quirks keyed on the payload's name (e.g. Vanguard sweeps)."""
    want_type = _normalize(tx_type)
    want_subtype = _normalize(subtype)
    want_name = _normalize(name)
    for group in data.get("institution_quirks") or []:
        quirks = group.get("quirks") or []
        for quirk in quirks:
            observed = quirk.get("observed") or {}
            if _normalize(observed.get("type")) != want_type:
                continue
            if observed.get("subtype") and _normalize(observed["subtype"]) != want_subtype:
                continue
            names = observed.get("names")
            if names and want_name not in {_normalize(n) for n in names}:
                continue
            # Optional kind attributes may ride on the quirk entry itself
            # (e.g. reinvested: true for a DRIP the institution reports
            # as a plain buy).
            return Kind(kind=quirk["means"],
                        reinvested=bool(quirk.get("reinvested", False)),
                        tax_character=quirk.get("tax-character"),
                        source="quirk")
    return None


# --- kind -> ledger shape ---------------------------------------------------------
#
# Kind ids are the reference map's own vocabulary (see the `kinds:` section of
# the YAML for the intended ledger shape of each).

#: Cash-movement kinds and their offsetting account.
KIND_OFFSETS: dict[str, str] = {
    "contribution": "Assets:Clearing:Plaid",
    "withdrawal": "Assets:Clearing:Plaid",
    "distribution": "Assets:Clearing:Plaid",
    "income-dividend": "Income:Investments:Dividends",
    "income-interest": "Income:Investments:Interest",
    "income-capital-gain": "Income:Investments:Gains",
    "expense": "Expenses:Investments:Fees",
    "tax": "Expenses:Taxes",
}

#: Position kinds: booked as security-lot postings (see recipes).
POSITION_KINDS = {"purchase", "sale"}

#: Kinds that must NOT be auto-booked. They are skipped and reported, never
#: guessed: `ignore` has no ledger consequence; `ambiguous` and
#: `non-cash-position-change` would corrupt cost basis if misposted;
#: `basis-reduction` credits lot basis, which this MVP does not track.
NO_POST_KINDS = {"ignore", "ambiguous", "non-cash-position-change", "basis-reduction"}
