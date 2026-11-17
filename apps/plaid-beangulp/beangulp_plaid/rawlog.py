"""The raw layer: an append-only log of everything Plaid has ever sent us.

Layout (all under OUT_DIR/raw/, gitignored, private):

    raw/<env>/<item_id>/sync-<timestamp>.jsonl     one line per fetch run

Each line is a JSON object:

    {
      "fetched_at": "…Z",            # when we called the API
      "endpoint": "transactions/sync" | "transactions/get",
      "cursor_start": "…", "cursor_end": "…",
      "request_id": "…",
      "added":    [ <raw Plaid transaction objects, verbatim> ],
      "modified": [ <raw Plaid transaction objects, verbatim> ],
      "removed":  [ {"transaction_id": "…"}, … ],
      "snapshots": [ <balance snapshot records> ]   # optional
      "investment_transactions": [ <raw investment tx objects> ]  # optional
      "securities": [ <raw security reference objects> ]  # optional
    }

A balance snapshot record is a point-in-time account balance captured at
fetch time (from /accounts/get):

    {"record_type": "balance_snapshot", "snapshot_id": "…",
     "account_id": "…", "balance": "123.45", "currency": "USD",
     "fetched_at": "…Z"}

It is raw data like everything else: verbatim, append-only, and the only
source the derived layer may use for an institution-reported balance.

An investment transaction record is a raw /investments/transactions/get
object (verbatim): it carries its own identity,
`investment_transaction_id`, in a namespace separate from the transactions
product's `transaction_id`. The investments product has no cursor sync, so
batches are date-windowed with overlap; the fold de-duplicates by
`investment_transaction_id`, which makes overlapping windows safe.

A security reference record is a raw /investments/holdings/get ``securities``
entry (verbatim): ``security_id`` plus whatever identity the institution
provides (some provide symbols, some only names). Investment transactions
reference securities by ``security_id`` only, so the fold keeps
``security_id -> latest record`` for the derived layer to resolve names.

Immutability is the point: files are only ever created, never rewritten.
A bank correcting a row arrives as a new line (``modified``); a row the
bank deletes arrives as a ``removed`` entry. Nothing in this module mutates
existing data, and no other module writes here.

``replay`` folds the log into the current row set. It is deterministic:
the same log files always produce the same rows, in the same order, which
is what makes the derived layers (categorization, ledger) fully
recomputable from raw + config.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from . import config


def _raw_root(env: str) -> Path:
    return config.OUT_DIR / "raw" / env


def batch_path(env: str, item_id: str, ts: str) -> Path:
    return _raw_root(env) / item_id / f"sync-{ts}.jsonl"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def append_batch(env: str, item_id: str, payload: dict, *,
                 endpoint: str, cursor_start: str = "",
                 cursor_end: str = "",
                 snapshots: list[dict] | None = None,
                 investment_transactions: list[dict] | None = None,
                 securities: list[dict] | None = None) -> Path:
    """Append one fetch run to the raw log. Returns the batch file path.

    ``payload`` is the raw API response (added/modified/removed are stored
    verbatim). ``snapshots`` is an optional list of balance snapshot
    records captured at the same moment; ``investment_transactions`` an
    optional list of raw /investments/transactions objects. The file is
    created, never modified; a name collision (two runs in the same
    second) gets a numeric suffix.
    """
    base_ts = _now()
    path = batch_path(env, item_id, base_ts)
    n = 1
    while path.exists():
        n += 1
        path = _raw_root(env) / item_id / f"sync-{base_ts}-{n}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "endpoint": endpoint,
        "cursor_start": cursor_start,
        "cursor_end": cursor_end,
        "request_id": payload.get("request_id") or "",
        "added": list(payload.get("added") or []),
        "modified": list(payload.get("modified") or []),
        "removed": list(payload.get("removed") or []),
        "snapshots": list(snapshots or []),
        "investment_transactions": list(investment_transactions or []),
        "securities": list(securities or []),
    }
    path.write_text(json.dumps(record, sort_keys=True) + "\n")
    return path


def _batch_sort_key(p: Path):
    """(timestamp, collision-suffix) so a same-second ``-2`` file replays
    AFTER its base file. Plain string sorting gets this wrong: '-' sorts
    before '.' in the extension, so 'sync-T-2.jsonl' would precede
    'sync-T.jsonl'."""
    m = re.match(r"sync-(\d{8}T\d{6}Z)(?:-(\d+))?\.jsonl$", p.name)
    if m:
        return (m.group(1), int(m.group(2) or 0))
    return (p.name, 0)


def batch_files(env: str) -> list[Path]:
    """All batch files for the env, in (item, timestamp, suffix) order —
    the deterministic replay order."""
    root = _raw_root(env)
    if not root.is_dir():
        return []
    files = []
    for item_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        files.extend(sorted(item_dir.glob("sync-*.jsonl"), key=_batch_sort_key))
    return files


def _fold(env: str) -> tuple[dict[str, dict], dict[str, dict],
                             dict[str, dict], dict[str, dict]]:
    """Fold the raw log into (rows, inv_rows, snapshots, securities).

    Rows: transaction_id -> row. added inserts, modified replaces (or
    inserts), removed deletes. Inv rows: investment_transaction_id -> raw
    investment transaction (last batch in replay order wins — this is what
    makes overlapping date windows safe). Snapshots: account_id -> latest
    balance snapshot record. Securities: security_id -> latest reference
    record. Nothing is mutated in place: each version is a distinct raw
    record, and the fold produces fresh dicts on every call.
    """
    rows: dict[str, dict] = {}
    inv_rows: dict[str, dict] = {}
    snaps: dict[str, dict] = {}
    securities: dict[str, dict] = {}
    for path in batch_files(env):
        try:
            record = json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            continue  # a torn write from a crash: skip, the next batch heals
        for key in ("added", "modified"):
            for tx in record.get(key) or []:
                tid = str(tx.get("transaction_id"))
                if tid:
                    rows[tid] = tx
        for r in record.get("removed") or []:
            tid = str(r.get("transaction_id") if isinstance(r, dict) else r)
            rows.pop(tid, None)
        for it in record.get("investment_transactions") or []:
            iid = str(it.get("investment_transaction_id") or "")
            if iid:
                inv_rows[iid] = it
        for s in record.get("snapshots") or []:
            aid = str(s.get("account_id") or "")
            if aid:
                snaps[aid] = s
        for sec in record.get("securities") or []:
            sid = str(sec.get("security_id") or "")
            if sid:
                securities[sid] = sec
    return rows, inv_rows, snaps, securities


def replay(env: str) -> dict[str, dict]:
    """Fold the raw log into the current row set: transaction_id -> row."""
    return _fold(env)[0]


def replay_investments(env: str) -> dict[str, dict]:
    """Fold the raw log into investment_transaction_id -> raw record."""
    return _fold(env)[1]


def replay_snapshots(env: str) -> dict[str, dict]:
    """Fold the raw log into account_id -> latest balance snapshot."""
    return _fold(env)[2]


def replay_securities(env: str) -> dict[str, dict]:
    """Fold the raw log into security_id -> latest reference record."""
    return _fold(env)[3]


def all_snapshots(env: str) -> list[dict]:
    """Every balance snapshot record, in replay order (no folding).

    The time series of reported balances — the input for the net-worth
    view. Unlike replay_snapshots (latest per account), nothing is
    dropped: a snapshot that is superseded is still history.
    """
    out: list[dict] = []
    for path in batch_files(env):
        record = json.loads(path.read_text())
        out.extend(record.get("snapshots") or [])
    return out


_YM = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def source_coverage(env: str) -> dict[str, dict[str, set[str]]]:
    """Fold the raw log into account_id -> item_id -> set of YYYY-MM months.

    Month-level coverage per source item: which months each item's
    transaction stream actually touches, keyed by account so the
    completeness view can compare sources. Uses the same deterministic
    replay order as ``replay`` (see ``batch_files``) and counts
    transaction rows from the ``added`` and ``modified`` entries plus
    ``investment_transactions`` — the rows that carry a date and an
    account_id.

    Two exclusions, both deliberate:

    - ``removed`` rows are excluded, matching the replay fold: a row the
      bank deleted is dropped from the fold, so a month whose only row
      was removed is not coverage either. (A month keeps its coverage
      as long as some surviving row lands in it.)
    - balance snapshots are not transaction coverage: they attest a
      balance on a fetch day, not activity in a month.

    Read-only over ``out/raw/<env>``: nothing is written, torn batch
    files are skipped exactly as ``replay`` skips them.
    """
    # tid -> (item_id, account_id, YYYY-MM) for the surviving rows,
    # folded in replay order exactly like _fold does
    rows: dict[str, tuple[str, str, str]] = {}
    inv_rows: dict[str, tuple[str, str, str]] = {}
    for path in batch_files(env):
        item_id = path.parent.name
        try:
            record = json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            continue  # a torn write from a crash: skip, the next batch heals
        for key in ("added", "modified"):
            for tx in record.get(key) or []:
                if not isinstance(tx, dict):
                    continue
                tid = str(tx.get("transaction_id") or "")
                if tid:
                    rows[tid] = (item_id, str(tx.get("account_id") or ""),
                                 str(tx.get("date") or "")[:7])
        for r in record.get("removed") or []:
            tid = str(r.get("transaction_id") if isinstance(r, dict) else r)
            rows.pop(tid, None)
        for it in record.get("investment_transactions") or []:
            if not isinstance(it, dict):
                continue
            iid = str(it.get("investment_transaction_id") or "")
            if iid:
                inv_rows[iid] = (item_id, str(it.get("account_id") or ""),
                                 str(it.get("date") or "")[:7])
    out: dict[str, dict[str, set[str]]] = {}
    for item_id, aid, ym in list(rows.values()) + list(inv_rows.values()):
        if not aid or not _YM.match(ym):
            continue
        out.setdefault(aid, {}).setdefault(item_id, set()).add(ym)
    return out


def log_stats(env: str) -> dict:
    """Small summary for the UI: batches, raw row count, current row count."""
    files = batch_files(env)
    raw_rows = 0
    for path in files:
        try:
            record = json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            continue
        raw_rows += (len(record.get("added") or [])
                     + len(record.get("modified") or [])
                     + len(record.get("removed") or [])
                     + len(record.get("snapshots") or [])
                     + len(record.get("investment_transactions") or [])
                     + len(record.get("securities") or []))
    return {
        "batches": len(files),
        "raw_rows": raw_rows,
        "current_rows": len(replay(env)),
    }
