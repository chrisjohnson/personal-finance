"""Plaid payload extractors.

Transcription only (§8): these read what Plaid sent and write it down in Plaid's
own terms. No categorization, no ledger account selection, no reconciling. Where
Plaid supplies a third party's judgment — the personal finance category — it is
transcribed as a fact about the payload and left for configuration rules to act
on (§9.12).

Two things about Plaid are load-bearing here and easy to get wrong:

**Signs are inverted from accounting.** Plaid reports spending as a positive
amount. The verbatim value is kept in `amount` and the accounting-normalized
value in `amount-accounting`, with the rule recorded in the header, so a later
reader can tell which convention produced a number instead of trusting that
nobody flipped it twice.

**A sync response is a delta, not a statement.** `added`, `modified`, and
`removed` describe changes since a cursor, and `has_more` says whether the page
is complete. Extracting a partial page as though it were the whole truth would
put an incomplete picture in the ledger with a provenance chain pointing at it,
which is worse than having nothing: at least a missing document is obviously
missing.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from .extraction import (
    ExtractionError,
    ExtractionResult,
    FormatExtractor,
    TotalsCheck,
    assign_occurrences,
    money,
    record_id,
)
from .paths import Roots
from .plaid import AccountResolver

#: Plaid's own convention, recorded so the normalization is auditable.
PLAID_SIGN_CONVENTION = "positive-is-outflow"

ZERO = Decimal("0.00")


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _date(value: Any) -> str | None:
    """Plaid dates are ISO `YYYY-MM-DD`, sometimes with a time or a `Z`."""
    text = _text(value)
    if not text:
        return None
    return text[:10]


def _account_of(tx: dict, resolver: AccountResolver) -> str:
    account_id = tx.get("account_id")
    if not account_id:
        raise ExtractionError(
            f"transaction {tx.get('transaction_id', '?')}: no account_id; "
            "an extraction cannot attribute a record it cannot place"
        )
    return resolver.resolve(account_id)


def _category(tx: dict) -> dict | None:
    """Plaid's category is a third party's judgment. Transcribed verbatim, never
    used as the ledger account without a rule (§9.12)."""
    pfc = tx.get("personal_finance_category") or {}
    if not pfc:
        return None
    out = {"scheme": "plaid-personal-finance-category"}
    if pfc.get("primary"):
        out["level-1"] = pfc["primary"]
    if pfc.get("detailed"):
        out["level-2"] = pfc["detailed"]
    return out


def _transaction_record(tx: dict, resolver: AccountResolver, doc_id: str, delta: str | None) -> dict:
    slug = _account_of(tx, resolver)
    amount = money(tx.get("amount"), context=f"transaction {tx.get('transaction_id')}")
    posted = _date(tx.get("date"))
    authorized = _date(tx.get("authorized_date")) or _date(tx.get("authorized_datetime"))
    raw = _text(tx.get("original_description")) or _text(tx.get("name")) or ""
    if not posted:
        raise ExtractionError(
            f"transaction {tx.get('transaction_id', '?')}: no date; §9.4 makes the "
            "posted date the ledger date, so an undated row cannot be ingested"
        )
    record: dict[str, Any] = {
        "record-id": record_id(slug, institution_id=str(tx["transaction_id"])),
        "_identity_seed": f"{slug}:{tx['transaction_id']}",
        "type": "transaction-row",
        "source-doc": doc_id,
        "account-slug": slug,
        "institution-id": str(tx["transaction_id"]),
        "date": posted,
        "posted-date": posted,
        "amount": str(amount),
        # Plaid's positive means money leaving; the ledger's convention is the
        # opposite for an asset. Both are stored; neither replaces the other.
        "amount-accounting": str(-amount),
        "sign-convention": PLAID_SIGN_CONVENTION,
        "raw-description": raw,
        "currency": _text(tx.get("iso_currency_code")) or "USD",
        "pending": bool(tx.get("pending", False)),
    }
    if authorized and authorized != posted:
        record["transaction-date"] = authorized
    if (name := _text(tx.get("name"))) and name != raw:
        record["normalized-description"] = name
    if (merchant := _text(tx.get("merchant_name"))):
        record["merchant-name"] = merchant
    if (website := _text(tx.get("website"))):
        record["website"] = website
    if (channel := _text(tx.get("payment_channel"))):
        record["payment-channel"] = channel
    if (check := _text(tx.get("check_number"))):
        record["check-number"] = check
    if (pending_id := _text(tx.get("pending_transaction_id"))):
        record["pending-transaction-id"] = pending_id
    if (location := tx.get("location")) and isinstance(location, dict):
        clean = {k: v for k, v in (
            ("address", _text(location.get("address"))),
            ("city", _text(location.get("city"))),
            ("region", _text(location.get("region"))),
            ("postal-code", _text(location.get("postal_code"))),
            ("country", _text(location.get("country"))),
        ) if v}
        if clean:
            record["location"] = clean
    if (category := _category(tx)):
        record["category"] = category
    if delta:
        record["delta"] = delta
    return record


def _removal_record(item: dict, resolver: AccountResolver, doc_id: str) -> dict:
    """A `removed` entry carries only identifiers. §9.4 means a pending row that
    posted is removed and re-added; a removal of a posted row is a real
    retraction and must be visible downstream."""
    slug = _account_of(item, resolver)
    return {
        "record-id": f"{slug}:removal:{item.get('transaction_id')}",
        "type": "delta-removal",
        "source-doc": doc_id,
        "account-slug": slug,
        "removed-transaction-id": str(item.get("transaction_id")),
    }


class PlaidTransactionsExtractor(FormatExtractor):
    """`/transactions/sync` and `/transactions/get` response bodies."""

    name = "plaid-transactions"
    version = "1"
    doc_types = ("plaid-transactions",)

    def __init__(self, resolver: AccountResolver):
        self.resolver = resolver

    def can_handle(self, payload: Any) -> bool:
        if not isinstance(payload, dict):
            return False
        if "transactions" in payload and "investment_transactions" not in payload:
            return True
        return all(k in payload for k in ("added", "removed", "modified"))

    def extract(self, payload: dict, record: dict, roots: Roots) -> ExtractionResult:
        doc_id = record["doc-id"]
        rows: list[dict] = []
        accounts: set[str] = set()
        checks: list[TotalsCheck] = []
        warnings: list[str] = []

        if "transactions" in payload:
            source_format = "plaid/transactions-get"
            for tx in payload.get("transactions") or []:
                rows.append(_transaction_record(tx, self.resolver, doc_id, delta=None))
        else:
            source_format = "plaid/transactions-sync"
            for tx in payload.get("added") or []:
                rows.append(_transaction_record(tx, self.resolver, doc_id, delta="added"))
            for tx in payload.get("modified") or []:
                rows.append(_transaction_record(tx, self.resolver, doc_id, delta="modified"))
            for item in payload.get("removed") or []:
                rows.append(_removal_record(item, self.resolver, doc_id))
            if payload.get("has_more"):
                # A paginated fetch is not a complete statement of what changed.
                # Recording it as though it were would make the ledger look
                # current while silently missing rows.
                checks.append(TotalsCheck(
                    name="fetch-completeness",
                    passed=False,
                    expected="has_more: false",
                    actual="has_more: true",
                ))
            if payload.get("next_cursor") is None:
                warnings.append("response carries no next_cursor; §7 requires it on the record")

        for row in rows:
            if row.get("account-slug"):
                accounts.add(row["account-slug"])

        # Duplicate institution ids inside one fetch mean the payload is
        # internally inconsistent; §13 forbids an import-id appearing twice.
        ids = [r.get("institution-id") for r in rows if r.get("institution-id")]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            checks.append(TotalsCheck(
                name="unique-transaction-ids",
                passed=False,
                expected="no repeated transaction_id",
                actual=f"{len(duplicates)} repeated",
            ))
        if not any(c.name == "fetch-completeness" for c in checks):
            checks.append(TotalsCheck(name="fetch-completeness", passed=True))

        pending = sum(1 for r in rows if r.get("pending"))
        if pending:
            # Recorded faithfully, never ingested (§9.4). Worth saying out loud
            # so a reader does not mistake "absent from the ledger" for "lost".
            warnings.append(f"{pending} pending row(s) transcribed; §9.4 excludes them from the ledger")

        assign_occurrences(rows)
        return ExtractionResult(
            source_format=source_format,
            records=rows,
            checks=checks,
            warnings=warnings,
            accounts=sorted(accounts),
        )


def build_extractors(resolver: AccountResolver) -> list[FormatExtractor]:
    """The extractor set `pf extract` dispatches over.

    Investments and liabilities join as they land (2e, 2f).
    """
    return [PlaidTransactionsExtractor(resolver)]
