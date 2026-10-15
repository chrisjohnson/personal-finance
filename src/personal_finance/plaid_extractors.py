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
    check_holdings_value,
    money,
    price,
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
    return [
        PlaidTransactionsExtractor(resolver),
        PlaidHoldingsExtractor(resolver),
        PlaidInvestmentsExtractor(resolver),
    ]


# --- investments --------------------------------------------------------------


def _security_record(sec: dict, doc_id: str) -> dict:
    """A security declaration. Names, tickers, and identifiers are transcribed
    as the source gives them; nothing here decides what the security *is*."""
    record: dict[str, Any] = {
        "record-id": f"{doc_id}:security:{sec.get('security_id')}",
        "type": "security",
        "source-doc": doc_id,
        "security-id": str(sec.get("security_id")),
        "name": _text(sec.get("name")) or "",
    }
    for src, dst in (
        ("ticker_symbol", "ticker-symbol"),
        ("isin", "isin"),
        ("cusip", "cusip"),
        ("sedol", "sedol"),
        ("figi", "figi"),
        ("market_identifier_code", "market-identifier-code"),
        ("institution_security_id", "institution-security-id"),
        ("close_price_as_of", "close-price-as-of"),
        ("update_datetime", "update-datetime"),
    ):
        if (value := _text(sec.get(src))) is not None:
            record[dst] = value
    if (stype := _text(sec.get("type"))):
        # The discriminator stays "security"; Plaid's own instrument type needs
        # its own field rather than overwriting it.
        record["security-type"] = stype
    if (subtype := _text(sec.get("subtype"))):
        record["subtype"] = subtype
    if sec.get("is_cash_equivalent") is not None:
        record["is-cash-equivalent"] = bool(sec["is_cash_equivalent"])
    if sec.get("close_price") is not None:
        record["close-price"] = str(price(sec["close_price"], context="security close_price"))
    if (currency := _text(sec.get("iso_currency_code"))):
        record["iso-currency-code"] = currency
    return record


def _holding_record(holding: dict, doc_id: str, slug: str, fallback_as_of: str) -> tuple[dict, str]:
    """One position, with its tax lots when the institution reports them.

    Returns the record and where the as-of date came from, so a caller can warn
    when the payload itself did not state one.
    """
    as_of = _date(holding.get("institution_price_as_of")) or fallback_as_of
    source = "payload" if _date(holding.get("institution_price_as_of")) else "registry-record"
    record: dict[str, Any] = {
        "record-id": f"{doc_id}:holding:{slug}:{holding.get('security_id')}",
        "type": "holding",
        "source-doc": doc_id,
        "account-slug": slug,
        "security-id": str(holding.get("security_id")),
        "quantity": str(money(holding.get("quantity"), places=6, context="holding quantity")),
        "as-of": as_of,
    }
    if holding.get("institution_price") is not None:
        record["price"] = str(price(holding["institution_price"], context="institution_price"))
    if holding.get("institution_value") is not None:
        record["market-value"] = str(money(holding["institution_value"], context="institution_value"))
    if holding.get("cost_basis") is not None:
        record["cost-basis"] = str(money(holding["cost_basis"], context="cost_basis"))
    if holding.get("vested_quantity") is not None:
        record["vested-quantity"] = str(money(holding["vested_quantity"], places=6))
    if holding.get("vested_value") is not None:
        record["vested-value"] = str(money(holding["vested_value"]))
    lots = []
    for lot in holding.get("tax_lots") or []:
        entry: dict[str, Any] = {
            "quantity": str(money(lot.get("quantity"), places=6, context="tax lot quantity"))
        }
        if (lot_id := _text(lot.get("id"))):
            entry["id"] = lot_id
        if lot.get("cost_basis") is not None:
            entry["basis"] = str(money(lot["cost_basis"]))
        if lot.get("price") is not None:
            entry["price"] = str(price(lot["price"]))
        if (purchase := _date(lot.get("purchase_date"))):
            entry["purchase-date"] = purchase
        if (trader := _text(lot.get("trader_id"))):
            entry["trader-id"] = trader
        lots.append(entry)
    # An empty list is preserved: it says the institution provides no lot-level
    # data, which is a fact about the source and changes what the ledger can do.
    record["tax-lots"] = lots
    return record, source


class PlaidHoldingsExtractor(FormatExtractor):
    """`/investments/holdings/get` — securities and positions."""

    name = "plaid-holdings"
    version = "1"
    doc_types = ("plaid-holdings",)

    def __init__(self, resolver: AccountResolver):
        self.resolver = resolver

    def can_handle(self, payload: Any) -> bool:
        return isinstance(payload, dict) and "holdings" in payload and "securities" in payload

    def extract(self, payload: dict, record: dict, roots: Roots) -> ExtractionResult:
        doc_id = record["doc-id"]
        fallback = _date(record.get("period-end")) or _date(record.get("document-date")) or _date(record.get("retrieved"))
        if not fallback:
            raise ExtractionError(
                f"{doc_id}: holdings payload states no price date and the registry "
                "record has no period-end, document-date, or retrieved date to use"
            )
        rows: list[dict] = []
        accounts: set[str] = set()
        checks: list[TotalsCheck] = []
        warnings: list[str] = []

        for sec in payload.get("securities") or []:
            rows.append(_security_record(sec, doc_id))
        known_security_ids = {s.get("security_id") for s in payload.get("securities") or []}

        value_checks: list[TotalsCheck] = []
        for holding in payload.get("holdings") or []:
            slug = _account_of(holding, self.resolver)
            accounts.add(slug)
            row, as_of_source = _holding_record(holding, doc_id, slug, fallback)
            if as_of_source != "payload":
                warnings.append(
                    f"{slug}/{row['security-id']}: as-of date taken from the registry "
                    "record, not the payload"
                )
            rows.append(row)
            if all(k in row for k in ("quantity", "price", "market-value")):
                value_checks.append(check_holdings_value(
                    quantity=Decimal(row["quantity"]),
                    price=Decimal(row["price"]),
                    market_value=Decimal(row["market-value"]),
                ))
        failed_values = [c for c in value_checks if not c.passed]
        if value_checks:
            checks.append(TotalsCheck(
                name="holdings-value",
                passed=not failed_values,
                expected=f"{len(value_checks) - len(failed_values)}/{len(value_checks)} within tolerance",
                actual=f"{len(failed_values)} mismatched",
            ))

        orphans = sorted({
            h.get("security_id") for h in payload.get("holdings") or []
            if h.get("security_id") not in known_security_ids
        })
        if orphans:
            checks.append(TotalsCheck(
                name="security-references",
                passed=False,
                expected="every holding names a declared security",
                actual=f"{len(orphans)} holding(s) reference undeclared security ids",
            ))
        else:
            checks.append(TotalsCheck(name="security-references", passed=True))

        return ExtractionResult(
            source_format="plaid/investments-holdings-get",
            records=rows,
            checks=checks,
            warnings=warnings,
            accounts=sorted(accounts),
        )


class PlaidInvestmentsExtractor(FormatExtractor):
    """`/investments/transactions/get` — trades, dividends, sweeps, transfers."""

    name = "plaid-investments"
    version = "1"
    doc_types = ("plaid-investments",)

    def __init__(self, resolver: AccountResolver):
        self.resolver = resolver

    def can_handle(self, payload: Any) -> bool:
        return isinstance(payload, dict) and "investment_transactions" in payload

    def extract(self, payload: dict, record: dict, roots: Roots) -> ExtractionResult:
        from .plaid_kinds import classify

        doc_id = record["doc-id"]
        institution = _text(record.get("institution"))
        rows: list[dict] = []
        accounts: set[str] = set()
        checks: list[TotalsCheck] = []
        warnings: list[str] = []

        for sec in payload.get("securities") or []:
            rows.append(_security_record(sec, doc_id))
        known_security_ids = {s.get("security_id") for s in payload.get("securities") or []}

        for tx in payload.get("investment_transactions") or []:
            slug = _account_of(tx, self.resolver)
            accounts.add(slug)
            posted = _date(tx.get("date")) or _date(tx.get("transaction_datetime"))
            if not posted:
                raise ExtractionError(
                    f"investment transaction {tx.get('investment_transaction_id', '?')}: no date"
                )
            kind = classify(
                roots,
                tx_type=tx.get("type"),
                subtype=tx.get("subtype"),
                institution=institution,
                name=tx.get("name"),
            )
            row: dict[str, Any] = {
                "record-id": f"{slug}:{tx['investment_transaction_id']}",
                "type": "trade",
                "source-doc": doc_id,
                "account-slug": slug,
                "institution-id": str(tx["investment_transaction_id"]),
                "date": posted,
                "security-id": _text(tx.get("security_id")),
                "raw-description": _text(tx.get("name")) or "",
                "trade-type": _text(tx.get("type")),
                "subtype": _text(tx.get("subtype")),
                "source-type": f"{tx.get('type')}/{tx.get('subtype')}",
                "kind": kind.kind,
                "kind-confidence": kind.confidence,
                "kind-source": kind.source,
            }
            if tx.get("quantity") is not None:
                row["quantity"] = str(money(tx["quantity"], places=6, context="trade quantity"))
            if tx.get("price") is not None:
                row["price"] = str(price(tx["price"], context="trade price"))
            if tx.get("amount") is not None:
                amount = money(tx.get("amount"), context="trade amount")
                row["amount"] = str(amount)
                row["amount-accounting"] = str(-amount)
                row["sign-convention"] = PLAID_SIGN_CONVENTION
            if tx.get("fees") is not None:
                row["fees"] = str(money(tx["fees"], context="trade fees"))
            if (cancel := _text(tx.get("cancel_transaction_id"))):
                row["cancel-transaction-id"] = cancel
            if (currency := _text(tx.get("iso_currency_code"))):
                row["currency"] = currency
            if kind.needs_review:
                row["needs-review"] = True
                warnings.append(
                    f"{row['record-id']}: {kind.source} could not decide direction; "
                    "needs a config override before it can be booked (§9.12)"
                )
            elif kind.confidence == "low":
                warnings.append(
                    f"{row['record-id']}: classified as {kind.kind} with low confidence"
                )
            rows.append(row)

        ids = [r.get("institution-id") for r in rows if r.get("institution-id")]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            checks.append(TotalsCheck(
                name="unique-transaction-ids", passed=False,
                expected="no repeated investment_transaction_id",
                actual=f"{len(duplicates)} repeated",
            ))
        else:
            checks.append(TotalsCheck(name="unique-transaction-ids", passed=True))

        orphans = sorted({
            t.get("security_id") for t in payload.get("investment_transactions") or []
            if t.get("security_id") and t.get("security_id") not in known_security_ids
        })
        if orphans:
            checks.append(TotalsCheck(
                name="security-references", passed=False,
                expected="every trade names a declared security",
                actual=f"{len(orphans)} trade(s) reference undeclared security ids",
            ))
        else:
            checks.append(TotalsCheck(name="security-references", passed=True))

        return ExtractionResult(
            source_format="plaid/investments-transactions-get",
            records=rows,
            checks=checks,
            warnings=warnings,
            accounts=sorted(accounts),
        )
