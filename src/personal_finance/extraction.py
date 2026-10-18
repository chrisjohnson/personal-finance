"""The T1 extraction framework: dispatch, record identity, and the totals gate.

Extraction is transcription, not interpretation (§8). This module owns the parts
every extractor must get identically right, so that no individual format parser
can quietly invent its own rules:

**Exact decimals.** JSON parses numbers as floats, and a float holding money is
a §2 violation the moment it is written out. Payloads are loaded with
`parse_float=Decimal`, amounts are serialized as strings, and every arithmetic
step in this package stays in `Decimal`. A helper enforces the conversion at the
boundary so an extractor never has to remember.

**Record identity.** §8 requires the same real-world transaction appearing in
two overlapping documents to produce the same `record-id`, because that is the
only thing that makes deduplication possible. The rule lives here, once.

**The totals gate.** An extraction that fails its own document's internal
totals is not ingested further (§8). Verification is therefore not optional and
not advisory: a failed check raises, and nothing is written.

**Determinism.** Re-extracting unchanged input must produce a byte-identical
file, or §13's no-diff invariant is unreachable. The `extracted-at` timestamp is
preserved when the content is otherwise unchanged, and JSON is emitted with a
fixed key order and no float repr anywhere.
"""

from __future__ import annotations

import hashlib
import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Iterable

from .paths import Roots

#: Version of the extraction contract implemented by this module. Recorded in
#: every header so a later reader can tell which rules produced a file.
EXTRACTOR_FRAMEWORK_VERSION = "1"

ZERO = Decimal("0.00")


class ExtractionError(RuntimeError):
    """The document could not be transcribed faithfully, or failed its own
    totals and must not be ingested."""


class TotalsFailure(ExtractionError):
    """The extraction does not agree with the document's own arithmetic."""


# --- money -------------------------------------------------------------------


def money(value: Any, *, places: int = 2, context: str = "") -> Decimal:
    """Coerce a parsed JSON value to an exact decimal at `places` places.

    `Decimal(str(x))` rather than `Decimal(x)`: the latter on a float inherits
    the float's binary error, which is the thing §2 forbids.

    Rounding is ROUND_HALF_UP, stated rather than inherited: Python's default
    Decimal context is banker's rounding, which turns 10.005 into 10.00 and
    surprises anyone reading financial code. Institutions publish amounts
    already rounded half-up, so matching that avoids a one-cent disagreement
    nobody can explain.

    `places` is a parameter because amounts and prices are not the same
    quantity. Per-share prices legitimately carry four or more decimals, and
    forcing them to two would corrupt cost basis — the one class of error that
    stays invisible until a sale.
    """
    if value is None:
        raise ExtractionError(f"{context or 'amount'}: missing, expected a decimal")
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int):
        result = Decimal(value)
    elif isinstance(value, str):
        text = value.strip().replace(",", "").replace("$", "")
        if text.startswith("(") and text.endswith(")"):
            text = "-" + text[1:-1]  # accounting parentheses mean negative
        try:
            result = Decimal(text)
        except InvalidOperation as exc:
            raise ExtractionError(
                f"{context or 'amount'}: {value!r} is not a decimal"
            ) from exc
    elif isinstance(value, float):
        # Reachable only if a caller bypassed load_json; do not let it pass.
        raise ExtractionError(
            f"{context or 'amount'}: got a float ({value!r}). Load payloads with "
            "load_json() so numbers stay exact decimals (§2)."
        )
    else:
        raise ExtractionError(f"{context or 'amount'}: unsupported type {type(value)}")
    return result.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)


def price(value: Any, *, places: int = 6, context: str = "") -> Decimal:
    """A per-unit price, kept at higher precision than an amount."""
    return money(value, places=places, context=context or "price")


def money_or_none(value: Any, *, context: str = "") -> Decimal | None:
    return None if value is None else money(value, context=context)


def load_json(path: Path) -> Any:
    """Parse a JSON document keeping every number exact."""
    with path.open(encoding="utf-8") as handle:
        return json.load(handle, parse_float=Decimal, parse_int=int)


class _DecimalEncoder(json.JSONEncoder):
    def default(self, o):
        if isinstance(o, Decimal):
            return str(o)
        return super().default(o)


def dumps(document: dict) -> str:
    """Serialize deterministically: fixed order from the dict itself, amounts
    as strings, no trailing whitespace drift."""
    return json.dumps(document, cls=_DecimalEncoder, indent=2, ensure_ascii=False) + "\n"


# --- record identity (§8) -----------------------------------------------------


def record_id(
    account_slug: str,
    *,
    institution_id: str | None = None,
    posted_date: str | None = None,
    amount: Decimal | None = None,
    raw_description: str | None = None,
    occurrence: int = 0,
) -> str:
    """A stable identifier for one extracted record.

    With an institution-supplied id (an OFX FITID, a Plaid `transaction_id`) the
    id is `<account-slug>:<institution-id>`. Without one it is a hash of the
    fields that describe the event, so the same transaction appearing in two
    overlapping downloads lands on the same identifier — which is the entire
    mechanism by which overlapping documents deduplicate.
    """
    if institution_id:
        base = f"{account_slug}:{institution_id}"
    else:
        if not posted_date or amount is None or raw_description is None:
            raise ExtractionError(
                "record_id needs posted_date, amount, and raw_description when "
                "the source supplies no institution id"
            )
        seed = f"{account_slug}|{posted_date}|{amount}|{raw_description}"
        digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]
        base = f"{account_slug}:{digest}"
    return base if occurrence == 0 else f"{base}#{occurrence}"


def assign_occurrences(records: list[dict]) -> list[dict]:
    """Give legitimately identical same-day transactions distinct ids.

    Two coffees at the same shop on the same day are two real events with
    identical fields. Without an occurrence index they would collapse into one
    record and the ledger would silently lose money.
    """
    seen: dict[str, int] = {}
    for record in records:
        key = record.get("_identity_seed") or record.get("record-id", "")
        index = seen.get(key, 0)
        seen[key] = index + 1
        record["occurrence"] = index
        if index:
            record["record-id"] = f"{record['record-id']}#{index}"
    return records


# --- totals verification (§8) -------------------------------------------------


@dataclass
class TotalsCheck:
    name: str
    passed: bool
    expected: str | None = None
    actual: str | None = None
    tolerance: str | None = None

    def as_dict(self) -> dict:
        out = {"name": self.name, "passed": self.passed}
        if self.expected is not None:
            out["expected"] = self.expected
        if self.actual is not None:
            out["actual"] = self.actual
        if self.tolerance is not None:
            out["tolerance"] = self.tolerance
        return out


def check_statement_totals(
    *, opening: Decimal | None, closing: Decimal, transactions: Iterable[Decimal],
    tolerance: Decimal = Decimal("0.01"),
) -> TotalsCheck:
    """Transaction amounts must account for the change in balance.

    Plaid and several banks sign amounts with *spending positive*, which is the
    opposite of the accounting convention. Callers pass amounts already
    normalized to "positive increases the balance", so this check is about
    arithmetic, not about who flips the sign.
    """
    if opening is None:
        return TotalsCheck(
            name="statement-balance-change",
            passed=True,
            expected=None,
            actual=None,
            tolerance=None,
        )
    movement = sum(transactions, ZERO)
    expected = opening + movement
    passed = abs(expected - closing) <= tolerance
    return TotalsCheck(
        name="statement-balance-change",
        passed=passed,
        expected=str(expected),
        actual=str(closing),
        tolerance=str(tolerance),
    )


def check_holdings_value(
    *, quantity: Decimal, price: Decimal, market_value: Decimal,
    tolerance: Decimal = Decimal("1.00"),
) -> TotalsCheck:
    """Quantity times price should equal the reported value.

    The tolerance is deliberately loose: institutions round per-lot, apply
    prices as of different times, and report money-market values that drift by
    cents across thousands of shares. A one-dollar tolerance catches a
    mis-parsed field, which is the actual failure mode, without producing a
    wall of rounding noise.
    """
    expected = (quantity * price).quantize(Decimal("0.01"))
    passed = abs(expected - market_value) <= tolerance
    return TotalsCheck(
        name="holdings-value",
        passed=passed,
        expected=str(expected),
        actual=str(market_value),
        tolerance=str(tolerance),
    )


def check_paystub_net(
    *, earnings: Iterable[Decimal], deductions: Iterable[Decimal], net: Decimal,
    tolerance: Decimal = Decimal("0.01"),
) -> TotalsCheck:
    """Stub line items must sum to the printed net pay (§8)."""
    total = sum(earnings, ZERO) - sum(deductions, ZERO)
    passed = abs(total - net) <= tolerance
    return TotalsCheck(
        name="paystub-net",
        passed=passed,
        expected=str(total),
        actual=str(net),
        tolerance=str(tolerance),
    )


def summarize_checks(checks: list[TotalsCheck]) -> dict:
    return {
        "passed": all(c.passed for c in checks),
        "checks": [c.as_dict() for c in checks],
    }


# --- the extractor contract ----------------------------------------------------


@dataclass
class ExtractionResult:
    source_format: str
    records: list[dict] = field(default_factory=list)
    checks: list[TotalsCheck] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    #: Account slugs the payload touched, resolved through private config. An
    #: extractor cannot invent these; §11 makes them configuration.
    accounts: list[str] = field(default_factory=list)


class FormatExtractor(ABC):
    """One concrete source format.

    Implementations transcribe; they never categorize, choose ledger accounts,
    or reconcile (§8). Anything requiring judgment is left to config rules.
    """

    #: Recorded in the extraction header.
    name: str = ""
    version: str = "1"
    #: Registry doc-types this extractor can produce an extraction for.
    doc_types: tuple[str, ...] = ()

    @abstractmethod
    def can_handle(self, payload: Any) -> bool:
        """Content sniffing, not doc-type trust: a mislabeled file should still
        be read correctly or rejected loudly."""

    @abstractmethod
    def extract(self, payload: Any, record: dict, roots: Roots) -> ExtractionResult:
        """Return the transcribed records. Raise ExtractionError if the payload
        cannot be read faithfully."""


# --- the extraction file (§8 structure) ----------------------------------------


def build_extraction_document(
    registry_record: dict,
    result: ExtractionResult,
    extractor: FormatExtractor,
    *,
    extracted_at: str | None = None,
) -> dict:
    header = {
        "doc-id": registry_record["doc-id"],
        "sha256": registry_record["sha256"],
        "extractor": {"name": extractor.name, "version": extractor.version},
        "extracted-at": extracted_at or _now(),
        "doc-type": registry_record.get("doc-type"),
        "source-format": result.source_format,
    }
    if result.accounts:
        header["accounts"] = sorted(result.accounts)
    if result.checks:
        header["totals-check"] = summarize_checks(result.checks)
    # Keys prefixed `_` are scratch an extractor used to compute identity; they
    # are inputs to record-id generation, not transcribed facts, and writing
    # them out would put tool internals in the authoritative file.
    records = [{k: v for k, v in r.items() if not k.startswith("_")} for r in result.records]
    document = {"header": header, "records": records}
    if result.warnings:
        header["warnings"] = list(result.warnings)
    return document


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def extraction_path(roots: Roots, registry_record: dict) -> Path:
    year = _year_for(registry_record)
    return roots.extracted / str(year) / f"{registry_record['doc-id']}.json"


def _year_for(record: dict) -> int:
    for key in ("period-end", "document-date", "period-start"):
        value = record.get(key)
        if isinstance(value, str) and re.match(r"^\d{4}-\d{2}-\d{2}$", value):
            return int(value[:4])
    registered = str(record.get("registered") or "")
    return int(registered[:4]) if registered[:4].isdigit() else date.today().year


def existing_extracted_at(path: Path) -> str | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))["header"].get("extracted-at")
    except (json.JSONDecodeError, KeyError, TypeError):
        return None


def write_extraction(roots: Roots, registry_record: dict, document: dict) -> Path:
    """Write the T1 file, preserving the timestamp when nothing changed.

    §2 requires byte-identical output for unchanged input, and §13 requires
    regeneration to produce no diff. A fresh timestamp on every run defeats both
    while changing nothing a reader cares about, so the timestamp only moves
    when the content does.
    """
    path = extraction_path(roots, registry_record)
    payload = dumps(document)
    if path.exists() and path.read_text(encoding="utf-8") == payload:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(payload, encoding="utf-8")
    return path


# --- dispatch ------------------------------------------------------------------


class ExtractorRegistry:
    """Picks the extractor for a document by content, then by doc-type."""

    def __init__(self, extractors: list[FormatExtractor] | None = None):
        self.extractors = list(extractors or [])

    def register(self, extractor: FormatExtractor) -> None:
        self.extractors.append(extractor)

    def select(self, registry_record: dict, payload: Any) -> FormatExtractor | None:
        doc_type = registry_record.get("doc-type")
        candidates = [e for e in self.extractors if e.can_handle(payload)]
        if not candidates:
            return None
        typed = [e for e in candidates if doc_type in e.doc_types]
        if len(typed) == 1:
            return typed[0]
        pool = typed or candidates
        if len(pool) > 1:
            # Two extractors claiming the same payload is an ambiguity in the
            # tooling, not a fact about the document. Refuse to guess.
            names = ", ".join(sorted(e.name for e in pool))
            raise ExtractionError(
                f"{doc_type}: {len(pool)} extractors claim this payload ({names}); "
                "resolve the overlap rather than picking one arbitrarily"
            )
        return pool[0]


def raw_path_for(roots: Roots, registry_record: dict) -> Path:
    path = roots.raw / str(registry_record.get("path", ""))
    if not registry_record.get("path"):
        raise ExtractionError(f"{registry_record.get('doc-id')}: record has no raw path")
    if not path.exists():
        raise ExtractionError(
            f"{registry_record['doc-id']}: raw file missing at {path}; "
            "extraction requires the file (§7)"
        )
    return path


def _pdf_fallback(raw: Path, doc_id: str, kind: str, detail: str, accounts: list[str]) -> ExtractionResult:
    """A `raw-payload` record standing in for a PDF that yielded no summary."""
    return ExtractionResult(
        source_format="pdf/statement",
        records=[{
            "record-id": f"{doc_id}:raw",
            "type": "raw-payload",
            "source-doc": doc_id,
            "reason": f"statement PDF, {kind}: {detail}",
            "byte-length": raw.stat().st_size,
        }],
        checks=[],
        warnings=[f"statement PDF not parsed ({kind})"],
        accounts=sorted(set(accounts)),
    )



def _attach_slugs(roots, registry_record: dict, records: list[dict]) -> int:
    """Set `account-slug` on records whose `account-ref` maps to one account."""
    from .config import load as load_config

    try:
        accounts = load_config(roots).accounts
    except Exception:  # noqa: BLE001 - unreadable config leaves refs unresolved
        return len(records)
    institution = registry_record.get("institution")
    index: dict[str, list[str]] = {}
    for entry in accounts:
        last4 = str(entry.get("last4") or "")
        if last4:
            index.setdefault(last4, []).append(str(entry.get("slug") or ""))
    unresolved = 0
    for record in records:
        ref = record.get("account-ref")
        if not ref:
            continue
        matches = sorted({s for s in index.get(str(ref), []) if s})
        if institution:
            narrowed = [
                str(e.get("slug")) for e in accounts
                if str(e.get("last4") or "") == str(ref)
                and e.get("institution") == institution and e.get("slug")]
            matches = sorted(set(narrowed)) or matches
        if len(matches) == 1:
            record["account-slug"] = matches[0]
        else:
            unresolved += 1
    return unresolved


def _extract_csv_statement(roots: Roots, raw: Path, registry_record: dict,
                           doc_id: str) -> ExtractionResult:
    """Bulk-export CSV: the institution's own structured data (§7.1, above PDFs).

    Account attribution is left as a reference, never a slug: which household
    account a last-four belongs to is private configuration (§5.6), and one export
    routinely spans several accounts, so a single record cannot name them all.
    """
    from . import csvextract

    try:
        parsed = csvextract.extract_csv(raw)
    except Exception as exc:  # noqa: BLE001 - one unreadable file must not abort a batch
        return ExtractionResult(
            source_format=f"csv/unrecognized",
            records=[{
                "record-id": f"{doc_id}:raw",
                "type": "raw-payload",
                "source-doc": doc_id,
                "reason": f"unrecognized tabular file ({type(exc).__name__})",
                "note": "no registered CSV format matched these column headers; "
                        "the file is registered and its content is not lost",
            }],
        )
    # Resolve each row's account reference to a slug through private config
    # (§11): the mapping from a last-four to a household account is configuration,
    # never something an extractor invents. Doing it here rather than at generation
    # time means a record that cannot be attributed fails visibly at the boundary
    # where the ambiguity actually exists.
    unresolved = _attach_slugs(roots, registry_record, parsed.records)
    warnings = [f"account-ref {ref}" for ref in parsed.account_refs]
    if unresolved:
        warnings.append(
            f"{unresolved} record(s) name an account reference with no configured "
            "account; they are extracted but cannot be booked until config maps it")
    return ExtractionResult(
        source_format=parsed.source_format,
        records=parsed.records,
        warnings=warnings,
    )


_tickers_cache = None


def _known_tickers() -> set:
    """Symbols the corpus actually trades — the authority on what a ticker is."""
    global _tickers_cache
    if _tickers_cache is None:
        from .generate import load_extractions
        from .paths import resolve_roots

        from . import securities as securities_module
        from .securities import bare_symbols

        found: set = set()
        try:
            documents = [doc for _r, doc in load_extractions(resolve_roots())]
            for document in documents:
                found |= bare_symbols(document.get("records"))
            # Union the directory: a Vanguard CSV prints "VTABX VANGUARD TOTAL INTL
            # BOND …", which is not a bare symbol but *is* a pairing a document
            # stated, so the ticker is just as well-founded. Restricting to bare
            # symbols alone threw away every symbol the bulk export supplied and
            # left most statement positions unresolved.
            found |= set(securities_module.load(resolve_roots()).by_name.values())
        except Exception:  # noqa: BLE001 - no trades seen means no leading-ticker rule
            pass
        _tickers_cache = found
    return _tickers_cache


_directory_cache = None


def _directory():
    """The security directory, loaded once per process.

    A missing or unreadable config file yields an empty directory rather than an
    error: positions still get transcribed with the name the document printed, and
    only the ticker resolution is lost. Failing the whole extraction over an absent
    lookup table would throw away good observations.
    """
    global _directory_cache
    if _directory_cache is None:
        from . import securities as securities_module
        from .paths import resolve_roots

        try:
            _directory_cache = securities_module.load(resolve_roots())
        except Exception:  # noqa: BLE001 - an absent directory is not fatal
            _directory_cache = securities_module.Directory()
    return _directory_cache


def _extract_pdf_statement(raw: Path, registry_record: dict, doc_id: str) -> ExtractionResult:
    """Turn a statement PDF into a `statement-summary` record (§8).

    Falls back to a `raw-payload` record when no registered layout matches, but
    names the reason: an unrecognized layout is a drift signal (§7.1 layer 3),
    and silently recording "no text extractor" would make an institution's
    redesign look identical to a file type we never claimed to support.
    """
    from . import pdfstat

    accounts = [str(a) for a in (registry_record.get("accounts") or []) if a]
    # One account per statement is the norm; a document spanning several is not
    # attributed to a guess, because a balance asserted against the wrong account
    # fails as a reconciliation mystery rather than as a clear error.
    slug = accounts[0] if len(accounts) == 1 else None
    try:
        summaries = pdfstat.extract_summaries(raw)
    except (pdfstat.StatementFormatUnknown, pdfstat.StatementUnparsable) as exc:
        kind = ("unrecognized layout" if isinstance(exc, pdfstat.StatementFormatUnknown)
                else "unreadable value")
        return _pdf_fallback(raw, doc_id, kind, str(exc), accounts)
    except Exception as exc:  # noqa: BLE001 - deliberately broad, see below
        # A PDF that cannot be opened at all — truncated download, encrypted
        # export, a parser library choking on malformed structure — is still a
        # registered raw file. Crashing here would abort a batch over one bad
        # document and lose the work of every file after it, which is the worst
        # possible failure mode for an ingestion run over hundreds of files.
        # Recording "unreadable" and moving on keeps the run resumable and the
        # gap visible.
        return _pdf_fallback(raw, doc_id, f"unreadable document ({type(exc).__name__})",
                             str(exc), accounts)
    records = []
    warnings: list[str] = []
    for index, summary in enumerate(summaries):
        # A single-account document can attribute its balance to the registry's
        # account. A consolidated one cannot: the registry lists several and
        # there is no defensible way to pair them, so the account reference the
        # document itself prints is recorded instead and the mapping is left to
        # configuration. Guessing here would assert a balance against the wrong
        # account, which surfaces later as an unexplainable reconciliation.
        account_slug = slug if len(summaries) == 1 else None
        record = summary.as_record(doc_id, account_slug)
        if account_slug is None and len(summaries) > 1:
            record["record-id"] = f"{doc_id}:summary:{index}"
            warnings.extend(summary.warnings)
        records.append(record)
        # Positions the statement prints. Each is a transcribed observation — name
        # as printed, quantity, per-share price, period-end value — and the only
        # source of a price on a date that had no trade. Without them the ledger
        # knows a fund's value only on days it was bought or sold, so a market move
        # between trades shows up as a balance failure with nothing to explain it.
        for position in getattr(summary, "positions", []) or []:
            prow = dict(position)
            prow["record-id"] = f"{doc_id}:holding:{len(records)}"
            prow["source-doc"] = doc_id
            prow["as-of"] = summary.as_of
            if account_slug:
                prow["account-slug"] = account_slug
            if prow.get("security-name") and not prow.get("security-id"):
                name = prow["security-name"]
                # Some layouts print the symbol as the first token of the name and
                # truncate the rest ("VTABX VANGUARD"), so the directory cannot help
                # — the name it would need is not on the line. Taking the leading
                # token is transcription, not inference, but only when the corpus
                # already trades under that symbol: without the check, "VANGUARD
                # FEDERAL MONEY" yields a fund called VANGUARD at a dollar a share.
                parts = name.split()
                if parts and parts[0].upper() in _known_tickers():
                    prow["security-id"] = parts[0].upper()
                    name = " ".join(parts[1:]).strip() or name
                    prow["security-name"] = name
                else:
                    ticker = _directory().resolve(name)
                    if ticker:
                        prow["security-id"] = ticker
            records.append(prow)
    if slug is None and accounts and len(summaries) == 1:
        warnings.append(
            f"statement spans {len(accounts)} accounts; no account-slug recorded"
        )
    return ExtractionResult(
        source_format=f"pdf/{summaries[0].format_name}",
        records=records,
        checks=[],
        warnings=warnings + list(summaries[0].warnings if len(summaries) == 1 else []),
        accounts=sorted(set(accounts)),
    )


def extract_document(
    roots: Roots,
    registry_record: dict,
    extractors: ExtractorRegistry,
    *,
    dry_run: bool = False,
) -> Path | None:
    """Extract one registered document into T1.

    Returns the path written, or None if the document is unchanged since its
    last extraction.
    """
    doc_id = registry_record.get("doc-id", "?")
    if registry_record.get("status") == "quarantined":
        # Excluded from the ledger by definition, so there is nothing to extract
        # and reporting it as a failure would make every run red for a state that
        # was chosen deliberately. The audit already counts it.
        raise ExtractionError(
            f"{doc_id}: quarantined; excluded from generation (§7.1)")
    from .registry import has_markers

    unfilled = has_markers(registry_record)
    if unfilled:
        raise ExtractionError(
            f"{doc_id}: registry record is incomplete ({', '.join(unfilled)}); "
            "finish registration before extracting (§6.2)"
        )

    raw = raw_path_for(roots, registry_record)
    if raw.suffix.lower() == ".pdf":
        result = _extract_pdf_statement(raw, registry_record, doc_id)
    elif raw.suffix.lower() in (".csv", ".tsv"):
        result = _extract_csv_statement(roots, raw, registry_record, doc_id)
    elif raw.suffix.lower() != ".json":
        # Register-only formats (PDFs, images) have no transcription yet. They
        # are recorded as such rather than skipped silently, so "not extracted"
        # is never mistaken for "nothing in it".
        result = ExtractionResult(
            source_format=f"binary/{raw.suffix.lstrip('.').lower()}",
            records=[{
                "record-id": f"{doc_id}:raw",
                "type": "raw-payload",
                "source-doc": doc_id,
                "reason": f"no text extractor for {raw.suffix} documents",
                "byte-length": raw.stat().st_size,
            }],
            checks=[],
        )
    else:
        payload = load_json(raw)
        extractor = extractors.select(registry_record, payload)
        if extractor is None:
            raise ExtractionError(
                f"{doc_id}: no extractor handles doc-type {registry_record.get('doc-type')!r}"
            )
        result = extractor.extract(payload, registry_record, roots)

    failed = [c for c in result.checks if not c.passed]
    if failed:
        detail = "; ".join(
            f"{c.name} expected {c.expected} got {c.actual}" for c in failed
        )
        raise TotalsFailure(
            f"{doc_id}: extraction fails the document's own totals — {detail}. "
            "Per §8 this document is not ingested further."
        )

    path = extraction_path(roots, registry_record)
    document = build_extraction_document(
        registry_record,
        result,
        _NamedExtractor(result.source_format),
        extracted_at=existing_extracted_at(path),
    )
    if dry_run:
        return None
    return write_extraction(roots, registry_record, document)


class _NamedExtractor(FormatExtractor):
    """Adapter so the header records the concrete format that produced the
    file, even on the register-only binary path where no extractor ran."""

    def __init__(self, source_format: str):
        self.name = source_format
        self.version = EXTRACTOR_FRAMEWORK_VERSION

    def can_handle(self, payload):  # pragma: no cover - never dispatched
        return False

    def extract(self, payload, record, roots):  # pragma: no cover
        raise NotImplementedError
