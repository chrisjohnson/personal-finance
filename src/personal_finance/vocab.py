"""Loading the controlled vocabularies from reference/vocabularies/.

The vocabularies are the human-readable source of truth for doc types,
fidelity levels, metadata keys, tags, and the closed enums. Schemas duplicate
those lists for machine validation, and `tests/test_vocabularies.py` asserts
the two agree — so this module is what the test compares against, and what the
ledger generator uses to map an account type to a ledger prefix.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from .paths import Roots

VOCAB_DIR = "reference/vocabularies"


@dataclass(frozen=True)
class Vocabulary:
    name: str
    values: list[dict]
    raw: dict

    def ids(self) -> list[str]:
        return [v["id"] for v in self.values]

    def by_id(self) -> dict[str, dict]:
        return {v["id"]: v for v in self.values}


def _load(path: Path) -> Vocabulary:
    with path.open(encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    return Vocabulary(
        name=data.get("name", path.stem),
        values=data.get("values", []) or [],
        raw=data,
    )


@lru_cache(maxsize=1)
def _cache_key(root: Path) -> str:
    return str(root)


def load_all(roots: Roots) -> dict[str, Vocabulary]:
    directory = roots.repo / VOCAB_DIR
    if not directory.is_dir():
        raise FileNotFoundError(f"no vocabularies directory at {directory}")
    return {
        path.stem: _load(path)
        for path in sorted(directory.glob("*.yaml"))
    }


def enums(roots: Roots) -> dict[str, list[str]]:
    """The grouped enum vocabularies from enums.yaml, as name -> [ids]."""
    path = roots.repo / VOCAB_DIR / "enums.yaml"
    with path.open(encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    return {
        name: [v["id"] for v in spec.get("values", [])]
        for name, spec in (data.get("vocabularies") or {}).items()
    }


def account_type_prefixes(roots: Roots) -> dict[str, str]:
    """account type -> ledger prefix, from account-types.yaml."""
    vocab = _load(roots.repo / VOCAB_DIR / "account-types.yaml")
    return {v["id"]: v["ledger_prefix"] for v in vocab.values if v.get("ledger_prefix")}


def system_account_prefixes(roots: Roots) -> list[str]:
    path = roots.repo / VOCAB_DIR / "account-types.yaml"
    with path.open(encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    return list(data.get("system_accounts") or [])


#: Beancount account components: must start with a letter, alphanumerics and
#: hyphens only.
_COMPONENT = re.compile(r"^[A-Za-z][A-Za-z0-9-]*$")


def slug_to_component(slug: str) -> str:
    """`roth-ira` -> `RothIra`, per reference/account-tree.md.

    Deterministic and reversible in practice, which matters because the slug is
    what documents and overrides key on while the ledger name is derived.
    """
    parts = [p for p in re.split(r"[-_\s]+", slug.strip().lower()) if p]
    if not parts:
        raise ValueError(f"cannot derive a ledger component from {slug!r}")
    if not parts[0][0].isalpha():
        raise ValueError(
            f"slug {slug!r} yields a ledger component starting with a non-letter, "
            "which Beancount rejects"
        )
    return "".join(part[:1].upper() + part[1:] for part in parts)


def valid_component(name: str) -> bool:
    return bool(_COMPONENT.match(name))
