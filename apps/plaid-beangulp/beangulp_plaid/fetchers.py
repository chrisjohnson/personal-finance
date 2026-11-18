"""Fetch-only ingest: artifacts arrive, the standard code does the rest.

The contract (docs/agent-fetch.md): an agent — or a human, using the Import
tab's drop zone — fetches RAW artifacts from a web property (HTML pages,
JSON responses) with a real browser session and hands the BYTES to this
module (web endpoint, CLI, or drop zone). The fetcher parses nothing,
judges nothing, and writes no data store directly. Everything after the
bytes arrive is standard code:

  1. the artifact files are stored verbatim under the raw layer
     (``out/raw/<env>/<item>/artifacts/``), append-only, named by content
     hash (re-fetching the same page is a no-op on the filesystem);
  2. a batch record is appended to the raw log referencing them
     (kind, name, sha256, size, path) — that is the provenance chain;
  3. the format-specific extractor (public code, one per artifact kind)
     turns the bytes into canonical detail records (orders / receipts);
  4. the derived layer is recomputed from the raw log.

Extractors are fail-loud per record: a record that cannot be parsed is
skipped with a report reason, never guessed (the same policy as the
investment kinds map). Detail records (orders, receipts) are NOT booked
into the ledger: they are item-level enrichments of payments the bank feed
already carries, and double-booking them would corrupt the books.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import rawlog, sources, state

_ORDER_ID_RE = re.compile(r"\b(\d{3}-\d{7}-\d{7})\b")
_MONTHS = {m: i + 1 for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
     "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"])}


class FetchError(ValueError):
    """An artifact problem that must be fixed, not guessed over."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _merge_records(records: list[dict], id_key: str) -> list[dict]:
    """Collapse one batch's records by their stable id.

    A list stub (no items) and a details record for the same order/receipt
    merge into one: the first occurrence fixes the identity, later ones
    fill in what the earlier lacked (items, total, store). First-seen
    order is preserved, so the batch is deterministic.
    """
    out: dict[str, dict] = {}
    order: list[str] = []
    for r in records:
        k = str(r.get(id_key) or "")
        if not k:
            continue
        if k not in out:
            out[k] = r
            order.append(k)
            continue
        cur = out[k]
        if r.get("items") and not cur.get("items"):
            cur["items"] = r["items"]
        for f in ("total", "store"):
            if r.get(f) and not cur.get(f):
                cur[f] = r[f]
    return [out[k] for k in order]


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def register_fetch_item(env: str, source: dict) -> dict:
    """Create/refresh the synthetic item for a fetch source. No token —
    the engine's sync loops skip tokenless items (same as CSV sources)."""
    st = state.load_state(env)
    item = st["items"].setdefault(sources.item_id_for(source), {
        "access_token": None, "institution": source["name"],
        "linked": None, "cursor": None, "accounts": {},
        "source": "fetch",
    })
    item["institution"] = source["name"]
    item.setdefault("linked", "fetch-import")
    state.save_state(env, st)
    return item


def store_artifact(env: str, item_id: str, data: bytes,
                   filename: str) -> dict:
    """Write one artifact verbatim under the raw layer (append-only: a
    re-fetched identical file lands on the same hash-named path and is not
    rewritten). Returns the provenance record for the batch envelope."""
    root = rawlog._raw_root(env) / item_id / "artifacts"
    root.mkdir(parents=True, exist_ok=True)
    digest = _sha256(data)
    suffix = Path(filename).suffix.lower() or ".bin"
    path = root / f"{_now()}-{digest[:16]}{suffix}"
    if not path.exists():
        path.write_bytes(data)
    return {
        "artifact_id": f"art-{digest[:16]}",
        "name": filename,
        "sha256": digest,
        "size": len(data),
        "path": f"artifacts/{path.name}",
    }


def ingest(env: str, source: dict, kind: str,
           files: list[tuple[str, bytes]]) -> dict:
    """Ingest fetched artifacts for a source. Returns a summary.

    ``files`` is a list of (filename, bytes). The batch carries the
    artifact provenance records plus whatever the extractor produced.
    """
    if kind not in KINDS:
        raise FetchError(f"unknown artifact kind {kind!r} "
                         f"(want one of {sorted(KINDS)})")
    if source["access"] != "fetch":
        raise FetchError(f"source {source['id']!r} is not a fetch source")
    if not files:
        raise FetchError("no files provided")
    spec = KINDS[kind]
    item_id = sources.item_id_for(source)
    register_fetch_item(env, source)

    artifacts: list[dict] = []
    records: list[dict] = []
    skipped: list[str] = []
    for filename, data in files:
        artifacts.append(store_artifact(env, item_id, data, filename))
        if spec["extract"] is None:
            continue
        try:
            text = data.decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001 - report, don't guess
            skipped.append(f"{filename}: unreadable bytes ({e})")
            continue
        try:
            recs, reasons = spec["extract"](text, filename)
        except Exception as e:  # noqa: BLE001 - a broken extractor is loud
            raise FetchError(f"extractor for {kind!r} failed on {filename!r}: {e}") from e
        for r in recs:
            r.setdefault("source", f"fetch:{source['id']}")
        records.extend(recs)
        skipped.extend(f"{filename}: {x}" for x in reasons)

    detail = spec["detail"]
    if detail:
        records = _merge_records(records, "order_id" if detail == "orders"
                                 else "receipt_id")
    batch = rawlog.append_batch(
        env, item_id, {"added": []},
        endpoint=f"fetch:{kind}",
        artifacts=artifacts,
        orders=(records if detail == "orders" else None),
        receipts=(records if detail == "receipts" else None),
    )
    return {
        "item": item_id,
        "kind": kind,
        "artifacts": len(artifacts),
        "orders": len(records) if detail == "orders" else 0,
        "receipts": len(records) if detail == "receipts" else 0,
        "skipped": skipped,
        "batch": str(batch),
    }


# --- Amazon extractors -------------------------------------------------------------


def _money(text: str) -> str | None:
    """The first '$1,234.56' in a text span -> '1234.56' (exact decimal)."""
    m = re.search(r"\$\s*([\d,]+\.\d{2})", text)
    if not m:
        return None
    return m.group(1).replace(",", "")


def _first_date(text: str) -> str | None:
    """The first recognizable date in a text span -> ISO 'YYYY-MM-DD'.

    Tries ISO first, then the two US display orders. Only the FIRST match
    counts: order cards lead with the order date, and a later date (a
    delivery estimate) would be a guess.
    """
    m = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", text)
    if m:
        return m.group(0)
    m = re.search(r"\b((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
                  r"\.?\s+\d{1,2},?\s+\d{4})\b", text)
    if not m:
        m = re.search(r"\b(\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
                      r"\.?\s+\d{4})\b", text)
    if not m:
        return None
    parts = re.split(r"[\s,]+", m.group(1))
    mon = next((p.rstrip(".") for p in parts if p.rstrip(".") in _MONTHS), None)
    year = next((p for p in parts if p.isdigit() and len(p) == 4), None)
    day = next((p for p in parts if p.isdigit() and len(p) <= 2), None)
    if not (mon and year and day):
        return None
    return f"{year}-{_MONTHS[mon]:02d}-{int(day):02d}"


def _order_cards(html: str) -> list[str]:
    """Split an order-history page into one chunk per order card.

    The 2024+ layout marks each card with data-component="orderCard"; the
    split is attribute-quote-agnostic and falls back to cutting at every
    order id when the marker is absent (a layout change degrades to
    per-order-id chunks rather than to zero data).
    """
    chunks = re.split(r"""data-component=["']orderCard["']""", html)
    if len(chunks) > 1:
        return chunks[1:]
    # fallback: cut BEFORE each order id (a lookahead split, so the id
    # stays inside its own chunk)
    return [c for c in re.split(r"(?=\b\d{3}-\d{7}-\d{7}\b)", html)
            if _ORDER_ID_RE.search(c)]


def _amazon_order_id(text: str) -> str | None:
    m = _ORDER_ID_RE.search(text)
    return m.group(1) if m else None


def extract_amazon_list(html: str, filename: str = "") -> tuple[list[dict], list[str]]:
    """Order-history list page -> order-level records (id, date, total)."""
    orders: list[dict] = []
    skipped: list[str] = []
    seen: set[str] = set()
    for chunk in _order_cards(html):
        oid = _amazon_order_id(chunk)
        if not oid:
            skipped.append("order card without an order id")
            continue
        if oid in seen:
            continue
        date = _first_date(chunk)
        if not date:
            skipped.append(f"order {oid}: no order date found")
            continue
        seen.add(oid)
        orders.append({
            "order_id": oid,
            "date": date,
            "total": _money(chunk) or "",
            "items": [],
        })
    return orders, skipped


def extract_amazon_detail(html: str, filename: str = "") -> tuple[list[dict], list[str]]:
    """One order-detail page -> the order with its line items.

    Item-level fields come from the data attributes the detail page carries
    (csa product title, asin, item price). When the layout has changed and
    no item fields are found, the order is still recorded at order level
    with a skip reason — the order total is the reconciliation anchor, the
    items are the enrichment.
    """
    oid = _amazon_order_id(html) or (
        re.match(r"(\d{3}-\d{7}-\d{7})", Path(filename).stem).group(1)
        if re.match(r"(\d{3}-\d{7}-\d{7})", Path(filename).stem) else None)
    if not oid:
        return [], [f"{filename}: no order id in page or filename"]
    date = _first_date(html)
    if not date:
        return [], [f"order {oid}: no order date found"]
    items: list[dict] = []
    # one span per item: title attribute ... asin ... price, in document
    # order; pair them by walking the item section sequentially
    titles = re.findall(r'data-csa-c-product-title="([^"]+)"', html)
    asins = re.findall(r'data-asin="([A-Z0-9]{10})"', html)
    prices = re.findall(r'class="a-price-whole">([\d,]+)', html)
    n = min(len(titles), len(asins))
    for i in range(n):
        price = prices[i] if i < len(prices) else None
        items.append({
            "title": titles[i].strip(),
            "asin": asins[i],
            "quantity": "1",
            "price": price.replace(",", "") if price else "",
        })
    skipped: list[str] = []
    if not items:
        skipped.append(f"order {oid}: no item-level fields found "
                       "(order-level record only)")
    return ([{
        "order_id": oid,
        "date": date,
        "total": _money(html) or "",
        "items": items,
    }], skipped)


# --- Kroger extractor ----------------------------------------------------------------


def _kroger_money(value: object) -> str | None:
    """'USD 16.98' / '16.98' / 16.98 -> '16.98' (exact decimal)."""
    if value is None:
        return None
    text = re.sub(r"^[A-Z]{3}\s*", "", str(value).strip()).replace(",", "")
    if not text:
        return None
    try:
        return str(Decimal(text))
    except InvalidOperation:
        return None


def _kroger_date(value: object) -> str | None:
    """An ISO-ish timestamp ('2026-11-02T13:04:05') -> 'YYYY-MM-DD'."""
    if not value:
        return None
    m = re.match(r"(\d{4}-\d{2}-\d{2})", str(value))
    return m.group(1) if m else None


def _walk_receipts(node: object, out: list[dict]) -> None:
    """Collect every receipt-shaped object anywhere in a Kroger payload.

    A receipt-shaped object has a receiptKey (list shape) or a
    purchaseId/receiptId (details shape). Walking (rather than assuming one
    nesting) makes the extractor tolerant of the API's wrapper drift.
    """
    if isinstance(node, dict):
        if "receiptKey" in node or "purchaseId" in node:
            out.append(node)
        else:
            for v in node.values():
                _walk_receipts(v, out)
    elif isinstance(node, list):
        for v in node:
            _walk_receipts(v, out)


def _kroger_items(entry: dict) -> list[dict]:
    items = []
    for it in entry.get("items") or []:
        pd = (it or {}).get("purchasedData") or {}
        disp = pd.get("displayInfo") or {}
        price = (pd.get("pricingInfo") or {}).get("totalPricePaid")
        qty = (pd.get("quantityInfo") or {}).get("received")
        name = " ".join(x for x in (disp.get("description"),
                                    disp.get("customerFacingSize")) if x).strip()
        items.append({
            "upc": str(pd.get("upc") or ""),
            "name": name,
            "quantity": str(qty) if qty is not None else "1",
            "price": _kroger_money(price) or "",
        })
    return items


def extract_kroger(text: str, filename: str = "") -> tuple[list[dict], list[str]]:
    """Kroger atlas JSON (list and/or details responses) -> receipts.

    A list entry (receiptKey, total, date) and a details entry (items) for
    the same receipt merge into one record; the receiptKey —
    division~store~date~terminal~transaction — is the stable identity.
    """
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as e:
        return [], [f"{filename}: not JSON ({e})"]
    found: list[dict] = []
    _walk_receipts(doc, found)
    receipts: dict[str, dict] = {}
    order: list[str] = []
    skipped: list[str] = []
    for entry in found:
        rid = str(entry.get("receiptKey")
                  or (entry.get("purchaseId") or {}).get("receiptId") or "")
        if not rid:
            skipped.append("receipt entry without a receiptKey/receiptId")
            continue
        def _dt(v):
            return v.get("value") if isinstance(v, dict) else v

        date = _kroger_date(_dt(entry.get("createdDateTime"))
                            or _dt(entry.get("receiptCreateDateTime")))
        total = _kroger_money(entry.get("total"))
        store = ((entry.get("storeInfo") or {}).get("vanityName")
                 or (entry.get("storeInfo") or {}).get("storeName") or "")
        items = _kroger_items(entry)
        if rid not in receipts:
            if not date:
                skipped.append(f"receipt {rid}: no date found")
                continue
            receipts[rid] = {
                "receipt_id": rid,
                "date": date,
                "total": total or "",
                "store": str(store),
                "items": items,
            }
            order.append(rid)
        else:
            rec = receipts[rid]
            if items and not rec["items"]:
                rec["items"] = items
            if total and not rec["total"]:
                rec["total"] = total
            if store and not rec["store"]:
                rec["store"] = str(store)
    return [receipts[r] for r in order], skipped


#: artifact kind -> what it extracts. "detail" names the fold namespace the
#: extracted records land in ("orders" or "receipts"); "extract" takes the
#: decoded text and returns (records, skip_reasons). Defined last: the
#: extractors above are its values.
KINDS: dict[str, dict] = {
    "amazon-order-list": {"detail": "orders", "extract": extract_amazon_list},
    "amazon-order-detail": {"detail": "orders", "extract": extract_amazon_detail},
    "kroger-receipts": {"detail": "receipts", "extract": extract_kroger},
    "raw": {"detail": None, "extract": None},  # store-only (e.g. invoice PDFs)
}
