"""Per-environment state: items (access tokens, cursors, account caches).

One Plaid access token is tied to one linked institution item, so an
environment holds a *list* of items — a household may connect several banks.
The file is 0600 and gitignored; tokens are persisted immediately after any
exchange, so a later display bug can never strand one.

Schema v2 (this file):

    {
      "env": "production",
      "items": {
        "<item_id>": {
          "access_token": "access-…",
          "institution": "Some Bank" | null,
          "linked": "2026-11-06",
          "cursor": null | "…",
          "accounts": { "<account_id>": <brief> }
        }
      },
      "last_sync": { … } | null
    }

Old v1 files (single item at the top level) are migrated on load.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from . import atomic, config


def state_path(env: str) -> Path:
    return config.STATE_DIR / f"{env}.json"


def _empty(env: str) -> dict:
    return {"env": env, "items": {}, "last_sync": None, "recent": []}


def _migrate(st: dict) -> dict:
    """v1 (single item at top level) -> v2 (items dict). In place, idempotent."""
    if "items" in st:
        st.setdefault("last_sync", None)
        st.setdefault("recent", [])
        return st
    token = st.get("access_token")
    if not token:
        # v1 with no token: nothing to carry over
        st["items"] = {}
        st.setdefault("last_sync", None)
        return st
    item_id = st.get("item_id") or "unknown-item"
    st["items"] = {
        item_id: {
            "access_token": token,
            "institution": st.get("institution"),
            "linked": st.get("linked"),
            "cursor": st.get("cursor"),
            "accounts": st.get("accounts") or {},
        }
    }
    for key in ("access_token", "item_id", "accounts", "cursor", "linked",
                "institution"):
        st.pop(key, None)
    st.setdefault("last_sync", None)
    st.setdefault("recent", [])
    return st


def load_state(env: str) -> dict:
    path = state_path(env)
    if path.exists():
        st = json.loads(path.read_text())
        was_v1 = "items" not in st
        st = _migrate(st)
        if was_v1:
            save_state(env, st)  # persist the migration on first touch
        return st
    return _empty(env)


def save_state(env: str, state: dict) -> None:
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = state_path(env)
    atomic.write_text(path, json.dumps(state, indent=2, sort_keys=True) + "\n",
                      stat.S_IRUSR | stat.S_IWUSR)  # 0600


def items(st: dict) -> dict[str, dict]:
    return st.get("items") or {}


def add_item(env: str, item_id: str, access_token: str,
             institution: str | None = None) -> dict:
    """Register (or refresh) one connected item. Returns the item record."""
    st = load_state(env)
    from datetime import date
    item = st["items"].setdefault(item_id, {
        "access_token": None, "institution": None,
        "linked": None, "cursor": None, "accounts": {},
    })
    item["access_token"] = access_token
    item["institution"] = institution or item.get("institution")
    if not item.get("linked"):
        item["linked"] = date.today().isoformat()
    save_state(env, st)
    return item


def remove_item(env: str, item_id: str) -> bool:
    st = load_state(env)
    removed = st["items"].pop(item_id, None) is not None
    save_state(env, st)
    return removed


def require_state(env: str) -> dict:
    st = load_state(env)
    if not items(st):
        how = ("run `python3 -m beangulp_plaid sandbox-item` (sandbox)"
               if env == "sandbox"
               else "run `python3 -m beangulp_plaid link` (production)")
        raise SystemExit(f"no connected item for {env!r}. {how} first.")
    return st
