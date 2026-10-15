"""Plaid payload handling: account resolution and the extractor set.

No code here talks to the Plaid API. Fetching is a separate concern requiring
credentials that, per §11, never live in either repository; this module handles
payloads that have already been saved into `inbox/` and registered.

The extractors are format knowledge and therefore public (§5.2). What is *not*
public — which Plaid account corresponds to which household account slug — is
resolved through `config/plaid.yaml` and never hard-coded here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .extraction import ExtractionError, ExtractorRegistry, FormatExtractor
from .paths import Roots


class AccountResolver:
    """Maps a Plaid `account_id` to this household's account slug.

    Raises rather than guessing: an extraction that invents an account slug
    produces a record-id that will never match the real one, and the damage
    surfaces much later as a transaction that appears to belong to nobody.
    """

    def __init__(self, roots: Roots):
        self._by_plaid_id: dict[str, str] = {}
        self._load(roots)

    def _load(self, roots: Roots) -> None:
        from .config import load as load_config

        config = load_config(roots)
        for item in (config.plaid or {}).get("items") or []:
            for account in item.get("accounts") or []:
                plaid_id = account.get("plaid-account-id")
                slug = account.get("account-slug")
                if plaid_id and slug:
                    self._by_plaid_id[str(plaid_id)] = str(slug)

    def resolve(self, plaid_account_id: str) -> str:
        try:
            return self._by_plaid_id[str(plaid_account_id)]
        except KeyError:
            raise ExtractionError(
                f"Plaid account {plaid_account_id!r} is not mapped in "
                "config/plaid.yaml. Add the mapping (§11); do not extract "
                "transactions against an account the household has not named."
            ) from None

    @property
    def known(self) -> list[str]:
        return sorted(set(self._by_plaid_id.values()))


def default_extractors(roots: Roots) -> ExtractorRegistry:
    """The extractor set `pf extract` dispatches over.

    Empty until the Plaid extractors land. An empty registry makes every
    extraction fail loudly with "no extractor handles doc-type X" rather than
    silently producing nothing, which is the correct behavior for a system whose
    whole value rests on provenance.
    """
    extractors: list[FormatExtractor] = []
    try:
        from .plaid_extractors import build_extractors

        extractors = build_extractors(AccountResolver(roots))
    except ImportError:
        pass
    return ExtractorRegistry(extractors)
