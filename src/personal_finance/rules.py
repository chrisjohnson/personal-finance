"""Categorization and transfer rules (§9.12).

The specification says the counterparty account comes from rules matched against
T1 fields, and that unmatched transactions go to an uncategorized account — but
it does not define the file format. This module defines it, and the amendment is
recorded in `DATA_ARCHITECTURE.md` §16 in the same change, per AGENTS.md: an
implementation must not invent a convention the document then disagrees with.

Three properties are load-bearing:

**First match wins, in file order.** Precedence by specificity sounds nicer and
is worse in practice: it makes a rule's effect depend on the whole set of other
rules, so adding one can silently change what another matches. Order is visible
in the file.

**An unmatched transaction is not an error.** It goes to `Expenses:Uncategorized`
and is reported. Refusing to generate would mean a household could never see
their ledger until every merchant in existence had a rule.

**Overrides beat rules.** A correction to one specific record is keyed by
`import-id`, so regeneration reproduces it instead of erasing a hand edit —
which is the whole point of Rule 2.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

from .paths import Roots

RULES_FILE = "config/rules/rules.yaml"
OVERRIDES_FILE = "config/overrides/overrides.yaml"

#: Fields a rule may match on. Anything else in a rule file is a typo, and a
#: silently ignored condition would make a rule match far more than intended.
MATCH_FIELDS = frozenset({
    "account", "institution", "doc-type",
    "description-regex", "description-contains",
    "merchant-contains", "website-contains",
    "category-level-1", "category-level-2",
    "direction", "amount-is", "amount-between", "amount-under", "amount-over",
    "currency", "payment-channel", "trade-kind", "liability-type",
})

UNCATEGORIZED_EXPENSE = "Expenses:Uncategorized"
UNCATEGORIZED_INCOME = "Income:Uncategorized"

_ACCOUNT_RE = re.compile(r"^[A-Z][A-Za-z0-9-]*(?::[A-Z][A-Za-z0-9-]*)+$")


class RuleError(RuntimeError):
    """A rule file is malformed. Generation stops rather than guessing, because
    a misread rule silently mis-files every transaction it touches."""


@dataclass
class Rule:
    id: str
    match: dict[str, Any]
    into: str | None = None
    transfer: str | None = None
    tags: list[str] = field(default_factory=list)
    note: str | None = None
    source: str = ""

    def applies_to(self, record: dict, account_slug: str, institution: str | None) -> bool:
        m = self.match
        if "account" in m and m["account"] != account_slug:
            return False
        if "institution" in m and m["institution"] != institution:
            return False
        if "doc-type" in m and m["doc-type"] != record.get("_doc-type"):
            return False

        raw = str(record.get("raw-description") or "")
        normalized = str(record.get("normalized-description") or "")
        haystack = f"{raw} {normalized}".lower()

        if (pattern := m.get("description-regex")):
            try:
                if not re.search(pattern, raw, re.IGNORECASE):
                    return False
            except re.error as exc:
                raise RuleError(f"rule {self.id}: bad description-regex: {exc}") from None
        for needle in _as_list(m.get("description-contains")):
            if str(needle).lower() not in haystack:
                return False
        for needle in _as_list(m.get("merchant-contains")):
            if str(needle).lower() not in str(record.get("merchant-name") or "").lower():
                return False
        for needle in _as_list(m.get("website-contains")):
            if str(needle).lower() not in str(record.get("website") or "").lower():
                return False

        category = record.get("category") or {}
        if (level1 := m.get("category-level-1")) and category.get("level-1") != level1:
            return False
        if (level2 := m.get("category-level-2")) and category.get("level-2") != level2:
            return False

        if (want := m.get("direction")):
            amount = _amount_of(record)
            if want == "inflow" and not (amount > 0):
                return False
            if want == "outflow" and not (amount < 0):
                return False
        # Amount conditions compare magnitude. A rule author writing
        # "between 10 and 20" means size, and sign has its own condition in
        # `direction` — making every amount test carry a sign would mean a rule
        # for spending and a rule for refunds that never fire in the way their
        # authors expect.
        value = abs(_amount_of(record))
        if (exact := m.get("amount-is")) is not None:
            if value != abs(Decimal(str(exact))):
                return False
        if (between := m.get("amount-between")):
            low, high = abs(Decimal(str(between[0]))), abs(Decimal(str(between[1])))
            if not (low <= value <= high):
                return False
        if (under := m.get("amount-under")) is not None:
            if not (value < abs(Decimal(str(under)))):
                return False
        if (over := m.get("amount-over")) is not None:
            if not (value > abs(Decimal(str(over)))):
                return False

        if (channel := m.get("payment-channel")):
            if str(record.get("payment-channel") or "").lower() != str(channel).lower():
                return False
        if (kind := m.get("trade-kind")) and record.get("kind") != kind:
            return False
        if (liability := m.get("liability-type")) and record.get("liability-type") != liability:
            return False
        return True


@dataclass
class Rules:
    categorization: list[Rule] = field(default_factory=list)
    transfers: list[Rule] = field(default_factory=list)
    #: import-id -> account slug or ledger account, from the overrides file.
    overrides: dict[str, dict] = field(default_factory=dict)
    loaded_from: list[str] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not (self.categorization or self.transfers or self.overrides)


def _as_list(value):
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _amount_of(record: dict) -> Decimal:
    """The accounting-signed amount, which is what "inflow" and "outflow" mean.

    Falling back to the verbatim field would let a rule's `direction` silently
    invert for any source that signs the other way.
    """
    for key in ("amount-accounting", "amount"):
        value = record.get(key)
        if value is not None:
            try:
                return Decimal(str(value))
            except Exception:
                continue
    return Decimal("0.00")


def _validate_rule(raw: dict, where: str) -> Rule:
    if not isinstance(raw, dict):
        raise RuleError(f"{where}: expected a mapping, got {type(raw).__name__}")
    rule_id = str(raw.get("id") or "").strip()
    if not rule_id:
        raise RuleError(f"{where}: every rule needs an id, or a misfiring rule "
                        "cannot be named in a report")
    match = raw.get("match") or {}
    if not isinstance(match, dict):
        raise RuleError(f"{where} rule {rule_id!r}: match must be a mapping")
    unknown = sorted(set(match) - MATCH_FIELDS)
    if unknown:
        raise RuleError(
            f"{where} rule {rule_id!r}: unknown match field(s) {unknown}. "
            "A condition that is silently ignored makes a rule match more than "
            "the author intended."
        )
    if not match:
        raise RuleError(f"{where} rule {rule_id!r}: empty match would catch everything")
    into = raw.get("into")
    transfer = raw.get("transfer")
    if into and transfer:
        raise RuleError(f"{where} rule {rule_id!r}: a rule is either a "
                        "categorization or a transfer, not both")
    if into and not _ACCOUNT_RE.match(str(into)):
        raise RuleError(
            f"{where} rule {rule_id!r}: {into!r} is not a ledger account name "
            "(expected Assets:… / Expenses:… / Income:… / Equity:…)"
        )
    if not into and not transfer:
        raise RuleError(f"{where} rule {rule_id!r}: needs `into` or `transfer`")
    return Rule(
        id=rule_id,
        match=match,
        into=str(into) if into else None,
        transfer=str(transfer) if transfer else None,
        tags=[str(t) for t in _as_list(raw.get("tags"))],
        note=raw.get("note"),
        source=where,
    )


def _read_optional(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def load(roots: Roots) -> Rules:
    """Read rules and overrides. Absent files are allowed: a household with no
    rules yet still has a ledger to generate."""
    rules = Rules()

    data = _read_optional(roots.config / "rules" / "rules.yaml")
    if data:
        rules.loaded_from.append("config/rules/rules.yaml")
        for index, raw in enumerate(data.get("rules") or [], start=1):
            rules.categorization.append(_validate_rule(raw, f"rules.yaml #{index}"))
        for index, raw in enumerate(data.get("transfers") or [], start=1):
            rules.transfers.append(_validate_rule(raw, f"rules.yaml transfer #{index}"))

    overrides = _read_optional(roots.config / "overrides" / "overrides.yaml")
    if overrides:
        rules.loaded_from.append("config/overrides/overrides.yaml")
        for entry in overrides.get("overrides") or []:
            import_id = str(entry.get("import-id") or "").strip()
            if not import_id:
                raise RuleError("overrides.yaml: every override needs an import-id")
            rules.overrides[import_id] = entry
    return rules


def categorize(
    rules: Rules, record: dict, *, account_slug: str, institution: str | None = None
) -> tuple[str, str, Rule | None]:
    """Resolve the counterparty account for one transaction.

    Returns `(account, how, rule)` where `how` is `override`, `rule`, `transfer`,
    or `uncategorized` — reported on every generated entry so a reader can tell
    a decision from a default.
    """
    import_id = str(record.get("record-id") or "")

    if (override := rules.overrides.get(import_id)):
        if override.get("ignore"):
            return "", "ignored", None
        target = override.get("into") or override.get("transfer")
        if target:
            return str(target), "override", None

    for rule in rules.transfers:
        if rule.applies_to(record, account_slug, institution):
            return f"Assets:Clearing:Transfers", "transfer", rule

    for rule in rules.categorization:
        if rule.applies_to(record, account_slug, institution):
            return str(rule.into), "rule", rule

    amount = _amount_of(record)
    default = UNCATEGORIZED_INCOME if amount > 0 else UNCATEGORIZED_EXPENSE
    return default, "uncategorized", None
