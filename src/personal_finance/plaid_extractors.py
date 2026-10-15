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
from .plaid_kinds import normalize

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
            # One transaction may legitimately be described twice in a single
            # response — added, then modified before the cursor advanced. That
            # is one event, and emitting two records would post it twice. The
            # later state wins, and the collapse is announced rather than done
            # quietly. A repeat *within* one category is different: it says the
            # payload is internally inconsistent, and nothing here can tell
            # which copy is right.
            by_id: dict[str, dict] = {}
            same_category_repeats: list[str] = []
            for category, delta in (("added", "added"), ("modified", "modified")):
                seen_here: set[str] = set()
                for tx in payload.get(category) or []:
                    tx_id = str(tx.get("transaction_id"))
                    if tx_id in seen_here:
                        same_category_repeats.append(tx_id)
                    seen_here.add(tx_id)
                    built = _transaction_record(tx, self.resolver, doc_id, delta=delta)
                    prior = by_id.get(tx_id)
                    if prior is not None and prior["delta"] != delta:
                        warnings.append(
                            f"{built['record-id']}: appeared as both {prior['delta']} and "
                            f"{delta} in one fetch; keeping {delta}"
                        )
                    by_id[tx_id] = built
            for item in payload.get("removed") or []:
                rows.append(_removal_record(item, self.resolver, doc_id))
            rows = list(by_id.values()) + rows
            if same_category_repeats:
                checks.append(TotalsCheck(
                    name="unique-transaction-ids", passed=False,
                    expected="no transaction_id repeated within one delta category",
                    actual=f"{len(set(same_category_repeats))} repeated",
                ))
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

        if source_format == "plaid/transactions-get":
            # A statement-shaped response has no delta semantics at all: the
            # same id twice is unambiguously a broken payload.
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
        PlaidLiabilitiesExtractor(resolver),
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


# --- liabilities --------------------------------------------------------------

#: Plaid's `/liabilities/get` groups by these keys.
LIABILITY_CATEGORIES = ("credit", "mortgage", "student", "loan", "line_of_credit")

#: Plaid's group keys mapped onto this repository's account-type vocabulary, so
#: a T1 record uses the same spelling as `config/accounts.yaml` and a join
#: between them does not depend on remembering which separator each system uses.
LIABILITY_TYPE_VOCAB = {
    "credit": "credit",
    "mortgage": "mortgage",
    "student": "student",
    "loan": "other",
    "line_of_credit": "line-of-credit",
}

#: Fields that must never leave `raw/`. Rule 1 and §5.6: a full account number
#: exists only in the raw file, and other tiers identify accounts by slug. T1 is
#: in the private repository, which is not the same as being allowed to hold it —
#: the ledger, the tax record, and anything derived from this file would inherit
#: it, and a copy that far from its source is the one that leaks.
FORBIDDEN_FIELDS = frozenset({
    "account_number", "number", "account-number", "full_account_number",
    "ssn", "social_security_number", "taxpayer_identification_number",
})


def _scrub(item: dict) -> tuple[dict, list[str]]:
    """Drop identifier fields that must not be transcribed, and say what was dropped.

    Silent omission would be the wrong shape here: a later reader comparing T1
    against the raw file needs to know the field was there and was left out on
    purpose, not that the parser missed it.
    """
    dropped = sorted(k for k in item if k.lower() in FORBIDDEN_FIELDS)
    clean = {k: v for k, v in item.items() if k.lower() not in FORBIDDEN_FIELDS}
    return clean, dropped


def _balance_for(category: str, item: dict) -> tuple[Decimal | None, str | None, str | None]:
    """Pick the balance field this category actually reports.

    There is no single "balance" in Plaid's liability objects, and guessing
    across categories is how a mortgage ends up carrying its origination amount
    as if it were what is owed today.
    """
    if category == "credit":
        if item.get("last_statement_balance") is not None:
            return money(item["last_statement_balance"]), "last_statement_balance", None
        return None, None, "Plaid reports no current balance for this credit account"
    if category in ("loan", "line_of_credit"):
        if item.get("principal_balance") is not None:
            return money(item["principal_balance"]), "principal_balance", None
        if item.get("current_balance") is not None:
            return money(item["current_balance"]), "current_balance", None
        return None, None, "no principal balance in the payload"
    if category == "student":
        for key in ("principal_balance_amount", "principal_balance"):
            if item.get(key) is not None:
                return money(item[key]), key, None
        return None, None, "no principal balance in the payload"
    if category == "mortgage":
        # Plaid's mortgage object carries origination and YTD figures but no
        # current principal balance. Recording origination as the balance would
        # be a confident wrong number, so the balance is left null and the gap
        # is stated.
        return (
            None,
            None,
            "Plaid's mortgage object reports no current principal balance; "
            "origination_principal_amount is not a substitute",
        )
    return None, None, f"unhandled liability category {category!r}"


def _percentage(value: Any) -> Decimal | None:
    """Plaid nests rates as `{type, percentage}` in some objects and as a bare
    number in others; accept both without guessing which is which."""
    if value is None:
        return None
    if isinstance(value, dict):
        return _percentage(value.get("percentage") or value.get("apr_percentage"))
    try:
        return money(value, places=4, context="rate")
    except ExtractionError:
        return None


class PlaidLiabilitiesExtractor(FormatExtractor):
    """`/liabilities/get` — credit cards, mortgages, student and other loans."""

    name = "plaid-liabilities"
    version = "1"
    doc_types = ("plaid-liabilities",)

    def __init__(self, resolver: AccountResolver):
        self.resolver = resolver

    def can_handle(self, payload: Any) -> bool:
        return isinstance(payload, dict) and isinstance(payload.get("liabilities"), dict)

    def extract(self, payload: dict, record: dict, roots: Roots) -> ExtractionResult:
        doc_id = record["doc-id"]
        groups = payload["liabilities"]
        rows: list[dict] = []
        accounts: set[str] = set()
        warnings: list[str] = []
        checks: list[TotalsCheck] = []

        unknown_groups = sorted(set(groups) - set(LIABILITY_CATEGORIES))
        if unknown_groups:
            warnings.append(
                f"liability categories not recognized and not transcribed: "
                f"{', '.join(unknown_groups)}"
            )

        for category in LIABILITY_CATEGORIES:
            for item in groups.get(category) or []:
                clean, dropped = _scrub(item)
                if dropped:
                    warnings.append(
                        f"{category} {item.get('account_id', '?')}: withheld "
                        f"{', '.join(dropped)} — Rule 1 keeps account numbers in raw/ only"
                    )
                slug = _account_of(clean, self.resolver)
                accounts.add(slug)
                balance, balance_source, balance_note = _balance_for(category, clean)
                row: dict[str, Any] = {
                    "record-id": f"{slug}:liability:{clean.get('account_id')}",
                    "type": "liability",
                    "source-doc": doc_id,
                    "account-id": str(clean.get("account_id")),
                    "account-slug": slug,
                    "liability-type": LIABILITY_TYPE_VOCAB[category],
                    "balance": str(balance) if balance is not None else None,
                }
                if balance_source:
                    row["balance-source"] = balance_source
                if balance_note:
                    row["balance-note"] = balance_note

                if clean.get("credit_limit") is not None:
                    row["credit-limit"] = str(money(clean["credit_limit"]))
                if clean.get("available_credit") is not None:
                    row["available-credit"] = str(money(clean["available_credit"]))
                if clean.get("minimum_payment_amount") is not None:
                    row["minimum-payment"] = str(money(clean["minimum_payment_amount"]))
                if clean.get("next_payment_amount") is not None or clean.get("next_monthly_payment") is not None:
                    amount = clean.get("next_payment_amount") or clean.get("next_monthly_payment")
                    row["next-payment"] = {"amount": str(money(amount))}
                    due = _date(clean.get("next_payment_due_date"))
                    if due:
                        row["next-payment"]["date"] = due
                if (due := _date(clean.get("next_payment_due_date"))):
                    row["due-date"] = due
                if clean.get("last_payment_amount") is not None:
                    row["last-payment"] = {
                        "amount": str(money(clean["last_payment_amount"])),
                        **({"date": _date(clean.get("last_payment_date"))}
                           if _date(clean.get("last_payment_date")) else {}),
                    }
                if (issue := _date(clean.get("last_statement_issue_date"))):
                    row["statement-issue-date"] = issue
                if clean.get("past_due_amount") is not None:
                    row["past-due"] = str(money(clean["past_due_amount"]))
                if clean.get("is_overdue") is not None:
                    row["is-overdue"] = bool(clean["is_overdue"])
                if clean.get("current_late_fee") is not None:
                    row["current-late-fee"] = str(money(clean["current_late_fee"]))
                if clean.get("cash_advance_limit") is not None:
                    row["cash-advance-limit"] = str(money(clean["cash_advance_limit"]))
                if clean.get("escrow_balance") is not None:
                    row["escrow-balance"] = str(money(clean["escrow_balance"]))
                if clean.get("has_pmi") is not None:
                    row["has-pmi"] = bool(clean["has_pmi"])
                if clean.get("origination_principal_amount") is not None:
                    row["original-principal"] = str(money(clean["origination_principal_amount"]))
                if (orig := _date(clean.get("origination_date"))):
                    row["origination-date"] = orig
                if (mat := _date(clean.get("maturity_date"))):
                    row["maturity-date"] = mat
                if clean.get("ytd_interest_paid") is not None:
                    row["ytd-interest-paid"] = str(money(clean["ytd_interest_paid"]))
                if clean.get("ytd_principal_paid") is not None:
                    row["ytd-principal-paid"] = str(money(clean["ytd_principal_paid"]))
                if clean.get("payoff_amount") is not None:
                    row["payoff-amount"] = str(money(clean["payoff_amount"]))
                if clean.get("payment_count") is not None:
                    row["payment-count"] = int(clean["payment_count"])
                if (freq := _text(clean.get("payment_frequency"))):
                    row["payment-frequency"] = freq
                if (term := _text(clean.get("loan_term") or clean.get("loan_term_months"))):
                    row["loan-term"] = term
                if (loan_type := _text(clean.get("loan_type_description"))):
                    row["loan-type-description"] = loan_type
                if (loan_name := _text(clean.get("loan_name"))):
                    row["loan-name"] = loan_name
                if (status := _text(clean.get("loan_status"))):
                    row["loan-status"] = status
                if (guarantor := _text(clean.get("guarantor"))):
                    row["guarantor"] = guarantor
                if clean.get("is_federal") is not None:
                    row["is-federal"] = bool(clean["is_federal"])
                if (repayment := _text(clean.get("repayment_plan_description"))):
                    row["repayment-plan"] = repayment
                if (expected := _date(clean.get("expected_payoff_date"))):
                    row["expected-payoff-date"] = expected
                if (draw_end := _date(clean.get("draw_period_end_date"))):
                    row["draw-period-end-date"] = draw_end
                if clean.get("finance_charges") is not None:
                    row["finance-charges"] = str(money(clean["finance_charges"]))
                if (address := clean.get("property_address")) and isinstance(address, dict):
                    row["property-address"] = {
                        k: v for k, v in address.items() if v is not None
                    }
                if (servicer := clean.get("servicer_address")) and isinstance(servicer, dict):
                    row["servicer-address"] = {k: v for k, v in servicer.items() if v is not None}

                rate = _percentage(clean.get("interest_rate") or clean.get("interest_rate_percentage"))
                if rate is not None:
                    row["apr"] = str(rate)
                if (aprs := clean.get("aprs")):
                    row["aprs"] = list(aprs)
                    if rate is None:
                        for entry in aprs:
                            if isinstance(entry, dict) and normalize(entry.get("apr_type")) == "purchase":
                                row["apr"] = str(_percentage(entry) or 0)
                                row.setdefault("credit-limit-note", "apr taken from the purchase APR entry")
                                break

                rows.append(row)

        if not rows:
            warnings.append("liabilities payload contained no records")

        return ExtractionResult(
            source_format="plaid/liabilities-get",
            records=rows,
            checks=checks,
            warnings=warnings,
            accounts=sorted(accounts),
        )
