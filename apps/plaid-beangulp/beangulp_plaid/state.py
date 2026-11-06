"""Per-environment state: access token, item id, account cache, sync cursor.

One Plaid access token is tied to one linked institution item, so state is
kept per environment. The file is 0600 and gitignored; the token is the
valuable artifact and is persisted immediately after any exchange, so a
later display bug can never strand it.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from . import config


def state_path(env: str) -> Path:
    return config.STATE_DIR / f"{env}.json"


def load_state(env: str) -> dict:
    path = state_path(env)
    if path.exists():
        st = json.loads(path.read_text())
    else:
        st = {"env": env, "access_token": None, "item_id": None,
              "accounts": {}, "cursor": None}
    st.setdefault("last_sync", None)
    return st


def save_state(env: str, state: dict) -> None:
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    path = state_path(env)
    path.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)  # 0600


def require_state(env: str) -> dict:
    state = load_state(env)
    if not state.get("access_token"):
        how = ("run `python3 -m beangulp_plaid sandbox-item` (sandbox)"
               if env == "sandbox"
               else "run `python3 -m beangulp_plaid link` (production)")
        raise SystemExit(f"no access token for {env!r}. {how} first.")
    return state
