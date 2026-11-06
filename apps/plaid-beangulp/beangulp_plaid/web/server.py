"""The web app: a small stdlib HTTP server around the ingestion engine.

Login flow — Plaid **Hosted Link**. A home box behind NAT has no public HTTPS
hostname, so Plaid-hosted Link is used: Plaid serves the bank-login page, no
redirect to us and no JS SDK to bundle are needed.

    1. /link/token/create  (with `user` + `hosted_link`)  -> hosted_link_url
    2. the user opens that URL (secure.plaid.com/hl/…) and logs in
    3. the server polls /link/token/get                    -> public_token
    4. /item/public_token/exchange                         -> access_token
    5. the token is saved to state/<env>.json (0600)

The public_token never passes through the user's browser; the page only ever
shows the hosted URL and the live status. The same flow works in sandbox,
where the user picks any test institution and logs in with the sandbox
credentials shown on the page.

Run:  python3 -m beangulp_plaid serve [--port 8899] [--bind 0.0.0.0]

Security note: this is a single-user home-network tool. It binds where told
(the user's standing choice is 0.0.0.0, reached via an SSH tunnel) and has no
authentication of its own; nothing sensitive is shown in the UI beyond what
the owner already sees in their own bank accounts.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import traceback
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib import parse

from .. import config, engine, plaid, recipes, state
from ..plaid import PlaidError
from .ui import PAGE

CLIENT_USER_ID = "home-user-1"  # opaque Plaid log-search key, not PII
DEFAULT_PRODUCTS = ["transactions"]

_lock = threading.Lock()
SESSIONS: dict[str, dict] = {}  # env -> session


def _session(env: str) -> dict:
    return SESSIONS.setdefault(env, {
        "state": "idle",  # idle | waiting | connected | expired | error
        "link_token": None,
        "link_url": None,
        "expiration": None,
        "item_id": None,
        "error": None,
    })


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}\n"
    try:
        config.OUT_DIR.mkdir(parents=True, exist_ok=True)
        with open(config.OUT_DIR / "server.log", "a") as f:
            f.write(line)
    except Exception:
        pass
    print(line, end="", file=sys.stderr)


# --- link session lifecycle ------------------------------------------------------


def start_link(env: str, products: list[str]) -> dict:
    info = plaid.create_link_token(env, products, client_user_id=CLIENT_USER_ID)
    with _lock:
        _session(env).update(state="waiting", error=None, item_id=None, **info)
    log(f"[{env}] link session started (expires {info.get('expiration')})")
    return info


def advance_session(env: str) -> None:
    """If waiting, poll Plaid; on success exchange + save the token(s).

    A multi-institution Link session completes with one public token per
    institution; each is exchanged and stored as its own item.
    """
    with _lock:
        s = _session(env)
        if s["state"] != "waiting" or not s["link_token"]:
            return
        status, tokens, err = plaid.poll_link_token(env, s["link_token"])
    if status == "pending":
        return
    if status == "expired":
        with _lock:
            s.update(state="expired", error="link token expired — start again")
        log(f"[{env}] session expired")
        return
    if status == "error":
        with _lock:
            s.update(state="error", error=err)
        log(f"[{env}] poll error: {err}")
        return
    log(f"[{env}] {len(tokens)} public_token(s) received; exchanging")
    item_ids = []
    try:
        for pt in tokens:
            payload = plaid.exchange_public_token(env, pt)
            item_ids.append(engine.connect(env, payload))
    except PlaidError as e:
        with _lock:
            s.update(state="error",
                     error=f"exchange failed: {e}"
                           + (f" ({len(item_ids)} of {len(tokens)} saved)"
                              if item_ids else ""))
        log(f"[{env}] exchange failed: {e}")
        return
    with _lock:
        s.update(state="connected", item_id=item_ids[-1] if item_ids else None,
                 link_token=None)
    log(f"[{env}] connected item(s)={item_ids}")


def exchange_manual(env: str, public_token: str) -> str:
    payload = plaid.exchange_public_token(env, public_token)
    item_id = engine.connect(env, payload)
    with _lock:
        _session(env).update(state="connected", item_id=item_id,
                             link_token=None, error=None)
    log(f"[{env}] manual exchange connected item_id={item_id}")
    return item_id


# --- HTTP ------------------------------------------------------------------------


class Handler(BaseHTTPRequestHandler):
    server_version = "beangulp-plaid/0.1"

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj: dict, code: int = 200) -> None:
        self._send(code, json.dumps(obj).encode(), "application/json")

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode() if length else ""
        if not raw:
            return {}
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return {}

    def log_message(self, fmt, *args):
        log(f"http {self.address_string()} {fmt % args}")

    # -- GET --------------------------------------------------------------------

    def do_GET(self):
        url = parse.urlparse(self.path)
        path = url.path
        qs = dict(parse.parse_qsl(url.query))
        env = qs.get("env") or "sandbox"
        try:
            if path in ("/", "/index.html"):
                self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            elif path == "/healthz":
                self._json({"ok": True})
            elif path == "/status":
                advance_session(env)
                with _lock:
                    s = dict(_session(env))
                st = engine.status(env)
                self._json({
                    "link": s,
                    "items": st["items"],
                    "has_token": st["has_token"],
                })
            elif path == "/accounts":
                engine.refresh_accounts(env)
                st = state.load_state(env)
                mappings = config.load_account_map()
                rows = []
                for item_id, item in sorted(st["items"].items()):
                    for acct_id, brief in sorted(
                            (item.get("accounts") or {}).items()):
                        rows.append({
                            "id": acct_id,
                            "item_id": item_id,
                            "institution": item.get("institution"),
                            **brief,
                            "path": mappings.get(acct_id),
                            "mapped": acct_id in mappings,
                        })
                self._json({"accounts": rows})
            elif path == "/state":
                st = engine.status(env)
                st["last_sync"] = state.load_state(env).get("last_sync")
                st["app_dir"] = str(config.APP_DIR)
                self._json(st)
            elif path == "/rules":
                self._json({
                    "rules": config.load_rules(),
                    "last_sync": state.load_state(env).get("last_sync"),
                })
            elif path == "/recent":
                st = state.load_state(env)
                rows = st.get("recent") or []
                self._json({
                    "rows": rows,
                    "count": len(rows),
                    "has_sync": bool(st.get("last_sync")),
                })
            elif path == "/files":
                env_dir = config.OUT_DIR
                files = [
                    *env_dir.glob(f"sync-{env}-*.bean"),
                    *env_dir.glob(f"transactions-{env}-*.bean"),
                ]
                listing = [
                    {"name": p.name, "size": p.stat().st_size,
                     "mtime": int(p.stat().st_mtime)}
                    for p in files
                ]
                listing.sort(key=lambda f: f["mtime"], reverse=True)
                self._json({"files": listing})
            elif path == "/ledger":
                env_dir = config.OUT_DIR
                wanted = os.path.basename(qs.get("file") or "")  # no traversal
                files = [
                    *env_dir.glob(f"sync-{env}-*.bean"),
                    *env_dir.glob(f"transactions-{env}-*.bean"),
                ]
                if not files:
                    self._json({"file": None, "text": None}, 404)
                    return
                if wanted:
                    target = next((p for p in files if p.name == wanted), None)
                    if not target:
                        self._json({"error": "no such file"}, 404)
                        return
                else:
                    target = max(files, key=lambda p: p.stat().st_mtime)
                self._json({"file": target.name, "text": target.read_text()})
            else:
                self._json({"error": "not found"}, 404)
        except (PlaidError, SystemExit) as e:
            self._json({"error": str(e)}, 400)
        except Exception:
            log(f"unhandled GET {path}:\n" + traceback.format_exc())
            self._json({"error": "internal error"}, 500)

    # -- POST -------------------------------------------------------------------

    def do_POST(self):
        path = parse.urlparse(self.path).path
        try:
            body = self._body()
            env = body.get("env") or "sandbox"
            if path == "/link/start":
                with _lock:
                    if _session(env)["state"] == "waiting":
                        self._json({"error": "a session is already in progress — "
                                             "finish it or let it expire first"})
                        return
                products = [p.strip() for p in
                            str(body.get("products") or "transactions").split(",")
                            if p.strip()]
                info = start_link(env, products)
                self._json({"link_url": info["link_url"],
                            "expiration": info.get("expiration")})
            elif path == "/link/exchange":
                pt = str(body.get("public_token") or "").strip()
                if not pt:
                    self._json({"error": "no public_token provided"}, 400)
                    return
                item_id = exchange_manual(env, pt)
                self._json({"item_id": item_id})
            elif path == "/accounts/init":
                briefs, _ = engine.refresh_accounts(env)
                mappings = config.load_account_map()
                changed = 0
                for acct_id, brief in briefs.items():
                    # Stale first-generation drafts (Assets:TODO:*) are
                    # unreviewed placeholders — safe to re-draft.
                    stale = str(mappings.get(acct_id) or "").startswith("Assets:TODO:")
                    if acct_id not in mappings or stale:
                        mappings[acct_id] = config.draft_account_path(
                            brief.get("name"), brief.get("institution"))
                        changed += 1
                config.save_account_map(mappings)
                self._json({"drafted": changed})
            elif path == "/accounts/map":
                acct_id = str(body.get("account_id") or "")
                path_val = str(body.get("path") or "").strip()
                if not acct_id or not path_val:
                    self._json({"error": "account_id and path required"}, 400)
                    return
                if not config.valid_account_path(path_val):
                    self._json({"error": f"not a valid beancount path: {path_val!r} "
                                         "(colon-separated, no spaces)"}, 400)
                    return
                mappings = config.load_account_map()
                mappings[acct_id] = path_val
                config.save_account_map(mappings)
                self._json({"ok": True})
            elif path == "/sync":
                mode = body.get("mode") or "cursor"
                if mode == "range":
                    start = str(body.get("start") or "").strip()
                    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", start):
                        self._json({"error": "start must be YYYY-MM-DD"}, 400)
                        return
                    summary = engine.history(env, start, date.today().isoformat())
                else:
                    summary = engine.fetch(env)
                self._json(summary)
            elif path == "/rules/add":
                name = str(body.get("name") or "").strip()
                pattern = str(body.get("match") or "").strip()
                account = str(body.get("account") or "").strip()
                if not pattern or not account:
                    self._json({"error": "match (regex) and account are required"}, 400)
                    return
                try:
                    re.compile(pattern)
                except re.error as e:
                    self._json({"error": f"bad regex: {e}"}, 400)
                    return
                rules = config.load_rules()
                if not name:
                    name = f"rule-{len(rules) + 1}"
                if any(r.get("name") == name for r in rules):
                    self._json({"error": f"a rule named {name!r} already exists"}, 400)
                    return
                rules.append({"name": name, "match": pattern, "account": account})
                config.save_rules(rules)
                log(f"[{env}] rule added: {name} /{pattern}/ -> {account}")
                self._json({"ok": True, "name": name})
            elif path == "/rules/delete":
                name = str(body.get("name") or "").strip()
                rules = config.load_rules()
                kept = [r for r in rules if r.get("name") != name]
                if len(kept) == len(rules):
                    self._json({"error": f"no rule named {name!r}"}, 404)
                    return
                config.save_rules(kept)
                log(f"[{env}] rule deleted: {name}")
                self._json({"ok": True})
            elif path == "/rules/test":
                sample = str(body.get("sample") or "").strip()
                matched = recipes.match_payee(config.load_rules(), sample)
                self._json({
                    "matched": matched[0] if matched else None,
                    "account": matched[1] if matched else None,
                })
            elif path == "/disconnect":
                item_id = str(body.get("item_id") or "").strip()
                if not item_id:
                    self._json({"error": "item_id required"}, 400)
                    return
                removed = engine.disconnect_item(env, item_id)
                log(f"[{env}] item {item_id} "
                    + ("disconnected" if removed else "not found (no-op)"))
                self._json({"ok": True, "removed": removed})
            else:
                self._json({"error": "not found"}, 404)
        except (PlaidError, SystemExit) as e:
            self._json({"error": str(e)}, 400)
        except Exception:
            log(f"unhandled POST {path}:\n" + traceback.format_exc())
            self._json({"error": "internal error"}, 500)


def serve(port: int, bind: str) -> None:
    httpd = ThreadingHTTPServer((bind, port), Handler)
    log(f"listening on {bind}:{port} (environments: sandbox, production)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        log("stopped")
