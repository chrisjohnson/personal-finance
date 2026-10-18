"""The security directory: which ticker a fund name refers to (§8, §11).

Two tiers of this corpus name the same fund differently. The bulk holdings exports
print both forms in one row — `VTABX VANGUARD TOTAL INTL BOND INDEX ADMIRAL CL` —
while the statement PDFs print only the name: `VANGUARD FEDERAL MONEY 104.8200
$1.00 $104.47 $104.82`. A price directive has to name the same commodity the trades
booked, so without a directory the PDF holdings are a value that cannot be attached
to anything, and the ledger has prices only on dates that happened to have a trade.

That gap is why the rollover IRA's March 2020 assertion is off by 7,037: the last
price the ledger knows is February's, and the market fell in between. Not a parsing
failure — a missing observation.

Why a config file rather than a lookup baked into the parser: a name-to-ticker
mapping is not an observation about any single document, and Rule 2 forbids
extraction carrying judgment. But the *pairing* is an observation — Vanguard printed
both forms together, and transcribing that pairing is exactly what extraction is for.
So the directory is **generated from documents that state both**, written to
configuration where a person can inspect and correct it, and consulted as a lookup.
An unmatched name is reported, never guessed at.

Nothing here invents a mapping. A ticker enters the directory only because some
document printed it beside a name.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .bootstrap import Roots

TICKER_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,7}$")
# A holdings export names the security as "<TICKER> <FULL NAME>". The ticker is the
# first whitespace-delimited token and the name is everything after it.
PAIRED_RE = re.compile(r"^([A-Z0-9][A-Z0-9.\-]{0,7})\s+(\S.{5,})$")
# A statement PDF row: name, then quantity (four places), then money values.
POSITION_RE = re.compile(
    r"^(?P<name>[A-Z][A-Z0-9 /&.'\-]{4,60}?)\s+"
    r"(?P<quantity>[\d,]+\.\d{3,6})\s+"
    r"\$?(?P<price>[\d,]+\.\d{2})\s+"
    r"(?:\$?(?P<begin>[\d,]+\.\d{2})\s+)?"
    r"\$?(?P<end>[\d,]+\.\d{2})\s*$"
)
_TOTAL_WORDS = ("total", "net assets", "grand total", "sweep balance")


@dataclass
class Directory:
    """name -> ticker, plus the documents that said so."""

    by_name: dict[str, str] = field(default_factory=dict)
    provenance: dict[str, str] = field(default_factory=dict)
    #: Names seen in more than one document with different tickers. Ambiguity is
    #: surfaced rather than resolved by whichever file was read last.
    conflicts: list[str] = field(default_factory=list)

    def resolve(self, name: object) -> str | None:
        key = normalize(str(name))
        if not key:
            return None
        # Exact match only. Fuzzy matching a fund name is how a plausible wrong
        # ticker gets attached to a real price, and the resulting ledger is wrong
        # in a way that looks correct.
        return self.by_name.get(key)

    def __len__(self) -> int:
        return len(self.by_name)


def normalize(name: object) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(name).lower()).strip()


def bare_symbols(records) -> set:
    """Symbols a document states on their own, with no name attached.

    This is the only authority on what counts as a ticker here. Deriving one by
    splitting a longer string on whitespace produced a fund called `VANGUARD` at
    $1.00 a share, parsed out of `VANGUARD FEDERAL MONEY` — plausible-looking,
    silently wrong, and it propagated into the directory and every price line built
    from it. A token qualifies only if some record carries it as the entire value.
    """
    out: set = set()
    for record in records or []:
        raw = str(record.get("security-id") or "").strip()
        if raw and " " not in raw and TICKER_RE.match(raw.upper()):
            out.add(raw.upper())
    return out


def _pairs_from_records(records, known: set | None = None) -> list[tuple[str, str, str]]:
    """(name, ticker, source) for every row that prints both forms together."""
    out: list[tuple[str, str, str]] = []
    for record in records or []:
        raw = str(record.get("security-id") or record.get("security-name") or "")
        m = PAIRED_RE.match(raw.strip())
        if not m:
            continue
        ticker, name = m.group(1), m.group(2).strip()
        if not TICKER_RE.match(ticker):
            continue
        if known is not None and ticker.upper() not in known:
            continue
        key = normalize(name)
        if key and key not in _TOTAL_WORDS:
            out.append((key, ticker, raw))
    return out


def build(roots: Roots) -> Directory:
    """Scan every T1 extraction for rows that pair a ticker with a name."""
    from .generate import load_extractions

    documents = [doc for _r, doc in load_extractions(roots)]
    known: set = set()
    for document in documents:
        known |= bare_symbols(document.get("records"))
    directory = Directory()
    for document in documents:
        for key, ticker, source in _pairs_from_records(document.get("records"), known):
            known = directory.by_name.get(key)
            if known and known != ticker:
                directory.conflicts.append(f"{key}: {known} vs {ticker} ({source})")
                continue
            if key not in directory.by_name:
                directory.by_name[key] = ticker
                directory.provenance[key] = source
    return directory


def read_manual(path: Path) -> dict[str, str]:
    """Manual entries already in the file, so regeneration preserves them.

    `pf securities` rewrites the whole file, and a human decision written there is
    exactly what must survive that (§11). Without this, the act of refreshing the
    directory would silently erase every correction it was meant to carry.
    """
    if not path.exists():
        return {}
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    out: dict[str, str] = {}
    for entry in data.get("manual") or []:
        if isinstance(entry, dict) and entry.get("name") and entry.get("ticker"):
            out[normalize(entry["name"])] = str(entry["ticker"]).strip().upper()
    return out


def render(directory: Directory, manual: dict[str, str] | None = None) -> str:
    """The directory as configuration, with the document that justified each entry."""
    lines = [
        "# Security directory: fund name -> ticker.",
        "#",
        "# GENERATED by `pf securities` from documents that print both forms (the bulk",
        "# holdings exports). It exists because statement PDFs name a position only in",
        "# words, while trades book a ticker, and a price directive must name the same",
        "# commodity the trade used. A name absent from this file is reported, never",
        "# guessed at (§8).",
        "#",
        "# Corrections belong here, not in the parser: regeneration reproduces what a",
        "# document stated, and a human decision has to survive regeneration (§11).",
        "version: 1",
        "securities:",
    ]
    for key in sorted(directory.by_name):
        entry = f'  - name: "{directory.provenance[key]}"'
        entry += f"\n    ticker: {directory.by_name[key]}"
        lines.append(entry)
    if manual:
        lines += ["#", "# Human decisions. Not derived from any document, and preserved",
                  "# verbatim across regeneration — this is where a mapping a person knows",
                  "# and no downloaded file states gets recorded (§11).",
                  "manual:"]
        for key in sorted(manual):
            lines.append(f'  - name: "{key}"')
            lines.append(f"    ticker: {manual[key]}")
    if directory.conflicts:
        lines.append("# CONFLICTS (not applied; resolve by hand):")
        for c in directory.conflicts:
            lines.append(f"#   {c}")
    return "\n".join(lines) + "\n"


def load(roots: Roots) -> Directory:
    """Read the directory back from configuration."""
    path = roots.config / "securities.yaml"
    if not path.exists():
        return Directory()
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    directory = Directory()
    for entry in data.get("securities") or []:
        if not isinstance(entry, dict):
            continue
        ticker = str(entry.get("ticker") or "").strip()
        name = normalize(entry.get("name") or "")
        if not ticker or not name or not TICKER_RE.match(ticker):
            continue
        directory.by_name[name] = ticker
        directory.provenance[name] = str(entry.get("name") or "")
    # Manual entries win: they are the corrections, and a document restating the
    # old state must not overwrite a decision made with knowledge it lacks.
    for entry in data.get("manual") or []:
        if isinstance(entry, dict) and entry.get("name") and entry.get("ticker"):
            key = normalize(entry["name"])
            directory.by_name[key] = str(entry["ticker"]).strip().upper()
            directory.provenance[key] = f"manual: {entry['name']}"
    return directory


def positions_from_text(text: str, directory: Directory | None = None,
                        known: set | None = None) -> list[dict]:
    """Read holding rows out of a statement page's text.

    Returns one dict per position with the name exactly as printed, the quantity,
    the per-share price, and the period-end value — all transcribed. `security-id`
    is attached only when the directory resolves the name; an unresolved position
    still carries its value, because dropping it would lose an observation to make
    the output tidier.
    """
    out: list[dict] = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped or any(w in stripped.lower() for w in _TOTAL_WORDS):
            continue
        m = POSITION_RE.match(stripped)
        if not m:
            continue
        try:
            quantity = Decimal(m.group("quantity").replace(",", ""))
            price = Decimal(m.group("price").replace(",", ""))
            end = Decimal(m.group("end").replace(",", ""))
        except InvalidOperation:
            continue
        if quantity <= 0 or price <= 0:
            continue
        name = m.group("name").strip()
        # Some statement layouts print the ticker as the first token of the name
        # ("VBTLX VANGUARD TOTAL BOND MARKET …"). Taking it is transcription, not
        # inference: the document printed the pairing, which is the same evidence
        # the bulk holdings export provides. The remainder is then matched against
        # the directory in case a layout prints both.
        # A leading token counts as a ticker only when the corpus already trades
        # under that symbol. Without that check "VANGUARD FEDERAL MONEY" yielded a
        # position in a fund called VANGUARD priced at a dollar — a plausible-looking
        # fabrication, which is the worst kind. The trade rows are the authority on
        # what a ticker is here, not a shape guess.
        leading = name.split()[0] if name.split() else ""
        leading_ticker = None
        if known and leading.upper() in known and TICKER_RE.match(leading.upper()):
            leading_ticker = leading.upper()
            name = name[len(leading):].strip() or name
        record = {
            "type": "holding",
            "security-name": name,
            "quantity": str(quantity),
            "price": str(price),
            "market-value": str(end),
        }
        ticker = leading_ticker or (directory.resolve(name) if directory else None)
        if ticker:
            record["security-id"] = ticker
        else:
            # Kept as an observation with no ticker rather than dropped: the value is
            # still something the document stated, and a later directory addition
            # resolves it without re-reading the PDF.
            record["security-name"] = name
        out.append(record)
    return out
