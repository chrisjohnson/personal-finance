"""The source registry: the household's data sources and how to reach them.

The registry is PRIVATE configuration: ``config/sources.json`` (gitignored).
It names the household's real institutions, which is relationship-revealing
(Rule 1), so the names live only in the gitignored config — this module, the
web app, and the committed docs refer to sources by ``id`` and ``role``.

Each source says how data gets in:

    access: "plaid"    connected through Plaid Link (Accounts tab)
    access: "truthifi" connected through Truthifi (Accounts tab)
    access: "csv"      the user downloads a file from the institution's own
                       online banking and drops it into the Import tab
    access: "fetch"    an agent fetches raw artifacts (HTML/JSON) from the
                       web property and hands them to the fetch-only
                       ingest (Import tab drop zone or the CLI)

The per-source import guide (the numbered steps the wizard shows) defaults
to a generic, name-free template per access mode in THIS file (public code);
a source may override it with its own steps in the private config. The
column/type mapping a CSV source needs is per (source, account) private
config under ``config/mappings/`` — the same file the CLI ``csv-import``
uses.
"""

from __future__ import annotations

import json
import re
import stat
from pathlib import Path

from . import config

def sources_file() -> Path:
    """The registry file (resolved at call time so tests can repoint
    config.CONFIG_DIR)."""
    return config.CONFIG_DIR / "sources.json"


def mappings_dir() -> Path:
    return config.CONFIG_DIR / "mappings"

ACCESS_MODES = ("plaid", "truthifi", "csv", "fetch")
ACCOUNT_TYPES = ("depository", "investment")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")

#: Generic import guides per access mode. Kept deliberately short and
#: name-free (a phone should be able to finish the flow in a few steps);
#: a source with an unusual flow overrides them in the private config.
DEFAULT_GUIDES: dict[str, list[str]] = {
    "csv": [
        "Open the institution's online banking in a browser (the web site, "
        "not the mobile app — file downloads are a web feature).",
        "Log in and open the account's transaction history.",
        "Set the date range to what you want to import (a month, or the "
        "gap since the last import).",
        "Download the transaction file (CSV).",
        "Drop the file below. If the balance was visible while exporting, "
        "enter it — it anchors the account's opening balance.",
    ],
    "fetch": [
        "An agent logs in to the retailer's web property (a real browser "
        "session) and downloads the raw pages — it fetches only; all "
        "parsing is done here.",
        "Drop the fetched file(s) below (or hand them to the server via "
        "the CLI / the fetch-artifact endpoint).",
        "The files are stored verbatim in the raw log with their hash, and "
        "the standard code extracts the order/receipt records.",
    ],
    "plaid": [
        "Use the Accounts tab: Start Plaid Link, then log in at the "
        "institution through Plaid's hosted page.",
    ],
    "truthifi": [
        "Use the Accounts tab: the Truthifi Connect button, then authorize "
        "at the institution through Truthifi.",
    ],
    "statement": [
        "In the institution's online banking, open the account's statement "
        "page (the statement/archive section, not the transaction list).",
        "Set the period to the month(s) you want to import — typically the "
        "gap before the live feed's coverage starts.",
        "Download the statement as a PDF (one PDF per month is easiest).",
        "Drop it below. The document carries its own balances. The first "
        "PDF for a bank statement confirms the table layout once; after "
        "that it is drop-and-go.",
    ],
}


class SourceError(ValueError):
    """The registry is malformed in a way the user must fix, not guess over."""


def load_sources() -> list[dict]:
    """Load and validate the registry. Returns [] when the file is absent
    (a fresh install: the wizard shows a setup hint instead of an error)."""
    if not sources_file().exists():
        return []
    doc = json.loads(sources_file().read_text())
    sources = doc.get("sources") if isinstance(doc, dict) else doc
    if not isinstance(sources, list):
        raise SourceError("sources.json: top level must be a list of "
                          "sources (or {\"sources\": [...]})")
    out = []
    seen: set[str] = set()
    for i, s in enumerate(sources):
        s = _validate(i, s)
        if s["id"] in seen:
            raise SourceError(f"sources.json: duplicate source id {s['id']!r}")
        seen.add(s["id"])
        out.append(s)
    return out


def _validate(i: int, s: object) -> dict:
    where = f"sources.json[{i}]"
    if not isinstance(s, dict):
        raise SourceError(f"{where}: must be an object")
    for key in ("id", "name", "access"):
        if not s.get(key):
            raise SourceError(f"{where}: missing {key!r}")
    sid = str(s["id"])
    if not ID_RE.match(sid):
        raise SourceError(f"{where}: id {sid!r} must match "
                          "'[a-z0-9][a-z0-9-]*' (max 41 chars)")
    access = str(s["access"])
    if access not in ACCESS_MODES:
        raise SourceError(f"{where} ({sid}): access {access!r} must be one "
                          f"of {ACCESS_MODES}")
    formats = s.get("formats")
    if formats is not None and not (
            isinstance(formats, list)
            and all(isinstance(f, str) for f in formats)):
        raise SourceError(f"{where} ({sid}): formats must be a list of strings")
    guide = s.get("guide")
    if guide is not None and not (
            isinstance(guide, list)
            and all(isinstance(g, str) and g.strip() for g in guide)):
        raise SourceError(f"{where} ({sid}): guide must be a list of "
                          "non-empty strings")
    accounts = s.get("accounts") or {}
    if not isinstance(accounts, dict):
        raise SourceError(f"{where} ({sid}): accounts must be an object")
    clean_accounts = {}
    for slug, a in accounts.items():
        a = a if isinstance(a, dict) else {}
        if a.get("type") not in ACCOUNT_TYPES:
            raise SourceError(f"{where} ({sid}): account {slug!r} type must "
                              f"be one of {ACCOUNT_TYPES}")
        path = a.get("path")
        if path is not None and not config.valid_account_path(str(path)):
            raise SourceError(f"{where} ({sid}): account {slug!r} path "
                              f"{path!r} is not a valid beancount path")
        clean_accounts[slug] = {
            "name": str(a.get("name") or slug),
            "type": a["type"],
            "path": path,
        }
    return {
        "id": sid,
        "name": str(s["name"]),
        "role": str(s.get("role") or ""),
        "access": access,
        "portal": str(s.get("portal") or ""),
        "formats": [str(f) for f in (formats or [])],
        "guide": [str(g) for g in (guide or [])],
        "accounts": clean_accounts,
    }


def get_source(source_id: str) -> dict:
    for s in load_sources():
        if s["id"] == source_id:
            return s
    raise SourceError(f"unknown source {source_id!r} "
                       f"(see {sources_file()})")


def guide_for(source: dict) -> list[str]:
    """The wizard's numbered steps: the source's own guide when it has one,
    else the generic template for its access mode."""
    return source.get("guide") or DEFAULT_GUIDES.get(source["access"], [])


def mapping_path(source: dict, account_slug: str) -> Path:
    """The per-(source, account) CSV mapping file (private config)."""
    return mappings_dir() / f"{source['id']}-{account_slug}.json"


def load_mapping_file(source: dict, account_slug: str) -> dict | None:
    from . import csvimport
    p = mapping_path(source, account_slug)
    if not p.exists():
        return None
    return csvimport.load_mapping(p)


def save_mapping_file(source: dict, account_slug: str, mapping: dict) -> Path:
    """Persist a (user-confirmed) mapping. 0600: it embeds the
    institution's CSV vocabulary. The caller validates it first
    (csvimport.load_mapping is the validator)."""
    p = mapping_path(source, account_slug)
    mappings_dir().mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(mapping, indent=2, sort_keys=True) + "\n")
    p.chmod(stat.S_IRUSR | stat.S_IWUSR)
    return p


def item_id_for(source: dict) -> str:
    """The synthetic raw-log item a non-Plaid source writes into."""
    if source["access"] == "csv":
        return f"csv-{source['id']}"
    if source["access"] == "fetch":
        return f"fetch-{source['id']}"
    raise SourceError(f"source {source['id']!r} is not a file-fed source")


def statement_item_id(source: dict) -> str:
    """The synthetic raw-log item a source's statement PDFs write into.

    Any source can have statements (a Plaid-linked institution's own
    statement page is the deep-history source for that same account), so
    this is not gated on the access mode.
    """
    return f"stmt-{source['id']}"


def layout_dir() -> Path:
    return config.CONFIG_DIR / "statements"


def layout_path(source: dict, account_slug: str) -> Path:
    """The per-(source, account) statement layout file (private config).

    It names the institution's column vocabulary for its statement table,
    which is relationship-revealing (Rule 1), so like the CSV mappings it
    lives in the gitignored config directory, never in this repository.
    """
    return layout_dir() / f"{source['id']}-{account_slug}.json"


def load_layout_file(source: dict, account_slug: str) -> dict | None:
    """Load and validate a statement layout file (None when absent —
    investment statements need no layout at all)."""
    from . import statements
    p = layout_path(source, account_slug)
    if not p.exists():
        return None
    return statements.validate_layout(json.loads(p.read_text()))


def save_layout_file(source: dict, account_slug: str, layout: dict) -> Path:
    """Persist a (user-confirmed) statement layout. 0600: it embeds the
    institution's statement vocabulary. The caller validates it first
    (statements.validate_layout is the validator)."""
    from . import statements
    statements.validate_layout(layout)
    p = layout_path(source, account_slug)
    layout_dir().mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(layout, indent=2, sort_keys=True) + "\n")
    p.chmod(stat.S_IRUSR | stat.S_IWUSR)
    return p
