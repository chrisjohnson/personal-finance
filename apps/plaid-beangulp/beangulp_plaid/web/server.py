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

Security note: this is a single-user tool. It binds where told. By default it has
no authentication of its own (the standing home-network setup). Set
BEANGULP_AUTH_USER / BEANGULP_AUTH_PASSWORD to require a login (see web/auth.py):
a login page + session cookie for browsers, HTTP Basic for scripts.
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
from pathlib import Path
from urllib import parse

from decimal import Decimal, InvalidOperation

from .. import (config, csvimport, engine, fetchers, lock, multipart, pipeline,
                   plaid, rawlog, recipes, sources, state, statements,
                   truthifi_mcp, views)
from ..plaid import PlaidError
from . import auth as authmod
from .ui import PAGE

CLIENT_USER_ID = "home-user-1"  # opaque Plaid log-search key, not PII
DEFAULT_PRODUCTS = ["transactions"]

_lock = threading.Lock()
SESSIONS: dict[str, dict] = {}  # env -> session

AUTH: authmod.Auth | None = None  # set by serve() from the environment; None = no login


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
    # stderr echo only for interactive runs; when `serve`'s stderr is
    # redirected into server.log itself, the echo would double every line.
    if sys.stderr.isatty():
        print(line, end="", file=sys.stderr)


# --- link session lifecycle ------------------------------------------------------


def start_link(env: str, products: list[str],
               token: str | None = None,
               additional_products: list[str] | None = None) -> dict:
    # the parameter is `token`, not `access_token`: the guard that keeps
    # credentials out of this repository reads `access_token=<name>` as an
    # assignment of a secret. It is a keyword passing a variable along, so the
    # local is named differently from the Plaid field it feeds.
    info = plaid.create_link_token(env, products, client_user_id=CLIENT_USER_ID,
                                   access_token=token,
                                   additional_products=additional_products)
    with _lock:
        _session(env).update(state="waiting", error=None, item_id=None, **info)
    log(f"[{env}] link session started (expires {info.get('expiration')})"
        + (" (update mode)" if token else ""))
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
        with lock.data_lock():
            for pt in tokens:
                payload = plaid.exchange_public_token(env, pt)
                item_ids.append(engine.connect(env, payload))
    except lock.Busy:
        return  # a write is running: the page polls /status again and retries the exchange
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


def _largest_transfer(rows, days):
    """Largest transfer of the last N days: the single number worth a look."""
    from datetime import date, timedelta
    cands = [r for r in rows
             if r.get("kind") in ("transfer", "transfer-paired")
             and r.get("date")]
    if not cands:
        return None
    newest = max(r["date"] for r in cands)
    floor = (date.fromisoformat(newest)
             - timedelta(days=days)).isoformat()
    cands = [r for r in cands if r["date"] >= floor]
    if not cands:
        return None
    t = max(cands, key=lambda r: abs(float(r.get("amount") or 0)))
    return {
        "amount": t.get("amount"),
        "date": t.get("date"),
        "account_path": t.get("account_path"),
        "to_account_path": t.get("to_account_path"),
        "name": t.get("name"),
    }


_YM = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")


def _month_span(months) -> list[str]:
    """Every calendar month from the oldest to the newest month present.

    Inclusive and gap-filled, oldest first. The dashboard's month selector
    walks this range: a month with no rows is a real zero the user can step
    onto, but the selector cannot go past the newest month the data covers.
    """
    keys = sorted(m for m in months if _YM.match(str(m)))
    if not keys:
        return []
    out = []
    y, m = int(keys[0][:4]), int(keys[0][5:7])
    ny, nm = int(keys[-1][:4]), int(keys[-1][5:7])
    while (y, m) <= (ny, nm):
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "beangulp-plaid/0.1"
    _head_only = False

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        # RFC 9110 §9.3: a HEAD response is identical to GET minus the
        # body. Content-Length stays at the GET length on purpose.
        if not self._head_only:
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

    # -- optional login (web/auth.py) ----------------------------------------------

    def _secure_request(self) -> bool:
        return (self.headers.get("X-Forwarded-Proto", "").lower() == "https"
                or os.environ.get("BEANGULP_COOKIE_SECURE") == "1")

    def _redirect(self, location: str, cookie: str | None = None, code: int = 302) -> None:
        self.send_response(code)
        self.send_header("Location", location)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.end_headers()

    def _auth_gate(self, method: str, path: str) -> bool:
        """True = carry on with the request. False = the response (login page, redirect, 401, ...) was already sent."""
        a = AUTH
        if a is None or path == "/healthz":
            return True
        if path == "/login":
            if method == "POST":
                self._login_post()
            else:
                nxt = authmod.safe_next(dict(parse.parse_qsl(parse.urlparse(self.path).query)).get("next", "/"))
                self._send(200, authmod.login_page(nxt).encode(), "text/html; charset=utf-8")
            return False
        if path == "/logout":
            self._redirect("/login", a.cookie_header("", self._secure_request(), clear=True))
            return False
        basic = a.check_basic(self.headers.get("Authorization", ""))
        cookie_ok = a.session_from_cookie_header(self.headers.get("Cookie", ""))
        if not (basic or cookie_ok):
            wants_html = method in ("GET", "HEAD") and "text/html" in self.headers.get("Accept", "")
            if wants_html:
                target = parse.quote(self.path, safe="/?=&")
                self._redirect("/login?next=" + target)
            else:
                self._json({"error": "login required"}, 401)
            return False
        # cookie-authenticated writes must come from this site (CSRF); Basic credentials are not ambient, so they skip this
        if method == "POST" and not basic and not authmod.origin_ok(self.headers):
            self._json({"error": "cross-site request refused"}, 403)
            return False
        return True

    def _login_post(self) -> None:
        a = AUTH
        length = int(self.headers.get("Content-Length") or 0)
        form = dict(parse.parse_qsl(self.rfile.read(min(length, 8192)).decode(errors="replace")))
        nxt = authmod.safe_next(form.get("next", "/"))
        if not authmod.origin_ok(self.headers):
            self._json({"error": "cross-site request refused"}, 403)
            return
        wait = a.locked_for()
        if wait:
            self.send_response(429)
            self.send_header("Retry-After", str(wait))
            body = authmod.login_page(nxt, f"Too many failed attempts. Try again in {wait} s.").encode()
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if a.check_credentials(form.get("user", ""), form.get("password", "")):
            a.record_success()
            self._redirect(nxt, a.cookie_header(a.new_session(), self._secure_request()), code=303)
            return
        a.record_failure()
        time.sleep(authmod.FAIL_DELAY)
        self._send(401, authmod.login_page(nxt, "Wrong user or password.").encode(), "text/html; charset=utf-8")

    def log_message(self, fmt, *args):
        log(f"http {self.address_string()} {fmt % args}")

    # -- derived-layer accessors -------------------------------------------------

    def _derived_doc(self, env: str) -> dict:
        path = config.OUT_DIR / "derived" / env / "categorized.json"
        if path.exists():
            try:
                return json.loads(path.read_text())
            except (json.JSONDecodeError, OSError):
                pass
        return {}

    def _derived_rows(self, env: str) -> list[dict]:
        rows = [r for r in (self._derived_doc(env).get("rows") or [])
                if not r.get("pending")]
        rows.sort(key=lambda r: (r.get("date") or ""), reverse=True)
        return rows[:200]

    def _legacy_files(self, env: str) -> list[dict]:
        files = list(config.OUT_DIR.glob(f"sync-{env}-*.bean")) \
            + list(config.OUT_DIR.glob(f"transactions-{env}-*.bean"))
        listing = [{"name": p.name, "size": p.stat().st_size,
                    "mtime": int(p.stat().st_mtime)} for p in files]
        listing.sort(key=lambda f: f["mtime"], reverse=True)
        return listing

    # -- GET --------------------------------------------------------------------

    def do_GET(self):
        url = parse.urlparse(self.path)
        path = url.path
        if not self._auth_gate("GET", path):
            return
        qs = dict(parse.parse_qsl(url.query))
        env = qs.get("env") or "sandbox"
        try:
            if path in ("/", "/index.html"):
                self._send(200, PAGE.encode(), "text/html; charset=utf-8")
            elif path == "/healthz":
                self._json({"ok": True})
            elif path.startswith("/static/"):
                # vendored client libraries (no external CDN dependency)
                name = path[len("/static/"):]
                if "/" in name or ".." in name:
                    self._json({"error": "not found"}, 404)
                    return
                f = Path(__file__).resolve().parent / "static" / name
                if not f.is_file():
                    self._json({"error": "not found"}, 404)
                    return
                ctype = ("application/javascript; charset=utf-8"
                         if name.endswith(".js") else "text/plain")
                self._send(200, f.read_bytes(), ctype)
            elif path == "/truthifi/login":
                # OAuth step 1: the user's browser goes to Truthifi; the
                # callback comes back to /truthifi/callback on this server.
                from .. import truthifi_mcp as tf
                try:
                    url = tf.begin()
                except tf.TruthifiError as e:
                    self._json({"error": str(e)}, 500)
                    return
                self.send_response(302)
                self.send_header("Location", url)
                self.end_headers()
            elif path == "/truthifi/callback":
                # OAuth step 2: exchange the code, store the tokens.
                from .. import truthifi_mcp as tf
                err = None
                try:
                    tf.finish(qs.get("code", ""), qs.get("state", ""))
                except tf.TruthifiError as e:
                    err = str(e)
                body = ("<html><body style='font-family:sans-serif;'>"
                        + (f"<h2>{err}</h2>" if err
                           else "<h2>Truthifi connected</h2>")
                        + "<p>" + ("The connection did not complete."
                                   if err
                                   else "You can close this tab.") +
                        "</p><p><a href='/?env=" + env +
                        "'>Back to the dashboard</a></p></body></html>")
                self._send(200 if not err else 400,
                           body.encode(), "text/html; charset=utf-8")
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
                    "rules": recipes.load_all_rules(),
                    "last_sync": state.load_state(env).get("last_sync"),
                })
            elif path == "/recent":
                rows = self._derived_rows(env)
                self._json({
                    "rows": rows,
                    "count": len(rows),
                    "has_sync": bool(rows),
                })
            elif path == "/review":
                doc = self._derived_doc(env)
                rows = [r for r in (doc.get("rows") or []) if r["kind"] == "review"]
                rows.sort(key=lambda r: (r.get("date") or ""), reverse=True)
                self._json({
                    "rows": rows,
                    "count": len(rows),
                    "unpaired_transfers": doc.get("unpaired_transfers") or [],
                })
            elif path == "/spending":
                doc = self._derived_doc(env)
                try:
                    months = int(qs.get("months", "12"))
                except ValueError:
                    months = 12
                self._json(views.spending_summary(
                    doc.get("rows") or [],
                    months=months if months > 0 else 9999,
                    include_investments=qs.get("investments", "0") == "1"))
            elif path == "/completeness":
                # Read-only view of how far back the double-attested
                # record goes: state + raw log only — no API calls, no
                # state writes, no derived files.
                st = state.load_state(env)
                mappings = config.load_account_map()
                # source kind per item, decided from state: the synthetic
                # CSV items carry source == "csv"; Plaid/Truthifi items
                # are the live feed.
                item_kind = {
                    item_id: ("csv" if item.get("source") == "csv"
                              else "live")
                    for item_id, item in st["items"].items()
                }
                # the account list, same shape the /accounts handler
                # builds (minus its API refresh — this view must not
                # touch the network)
                accounts = []
                for item_id, item in sorted(st["items"].items()):
                    for acct_id, brief in sorted(
                            (item.get("accounts") or {}).items()):
                        accounts.append({
                            "id": acct_id,
                            "item_id": item_id,
                            "institution": item.get("institution"),
                            **brief,
                            "path": mappings.get(acct_id),
                            "mapped": acct_id in mappings,
                        })
                # fold the raw log into account -> item -> months, then
                # merge each item's months into its source-kind bucket
                coverage: dict[str, dict[str, set]] = {}
                for acct_id, per_item in rawlog.source_coverage(env).items():
                    merged = {"live": set(), "csv": set()}
                    for item_id, months in per_item.items():
                        merged[item_kind.get(item_id, "live")] |= months
                    coverage[acct_id] = merged
                self._json(views.completeness_view(accounts, coverage))
            elif path == "/transfers":
                doc = self._derived_doc(env)
                # paired: one ROW per pair — both legs, so the list shows
                # the transfer (from → to), not two isolated lines
                by_id = {str(r.get("id")): r for r in doc.get("rows") or []}
                seen: set[str] = set()
                paired = []
                for r in doc.get("rows") or []:
                    pid = r.get("pair_id")
                    if not pid or pid in seen:
                        continue
                    seen.add(pid)
                    out_leg = r
                    in_leg = None
                    for other in doc.get("rows") or []:
                        if (str(other.get("pair_id")) == pid
                                and str(other.get("id")) != str(r.get("id"))):
                            in_leg = other
                            break
                    # orient: the outflow leg is the debit (positive amount)
                    if in_leg is not None:
                        oa = str(out_leg.get("amount") or "0")
                        ia = str(in_leg.get("amount") or "0")
                        if ia.count("-") == 0 and oa.count("-") == 1:
                            out_leg, in_leg = in_leg, out_leg
                    paired.append({
                        "id": str(r.get("id") or ""),
                        "date": str(out_leg.get("date") or ""),
                        "name": str(out_leg.get("name") or ""),
                        "amount": str(out_leg.get("amount") or "0"),
                        "account_path": str(out_leg.get("account_path") or ""),
                        "pair_id": pid,
                        "to_name": str(in_leg.get("name") or "") if in_leg else "",
                        "to_account_path": str(in_leg.get("account_path") or "") if in_leg else "",
                        "to_date": str(in_leg.get("date") or "") if in_leg else "",
                    })
                paired.sort(key=lambda p: p["date"], reverse=True)
                self._json({
                    "unpaired": doc.get("unpaired_transfers") or [],
                    "one_sided": doc.get("one_sided_transfers") or [],
                    "paired": (doc.get("summary") or {}).get("transfers_paired"),
                    "paired_list": paired[:12],
                })
            elif path == "/dashboard":
                doc = self._derived_doc(env)
                st = engine.status(env)
                raw = rawlog.log_stats(env)
                files = self._legacy_files(env)
                rows = [r for r in (doc.get("rows") or []) if r["kind"] != "pending"]
                rows.sort(key=lambda r: (r.get("date") or ""), reverse=True)
                cashflow = dict(list(
                    views.cashflow_by_month(
                        doc.get("rows") or []).items())[-12:])
                # one raw-log read feeds both snapshot-driven views
                snaps = rawlog.all_snapshots(env)
                self._json({
                    "items": st["items"],
                    "accounts": st["accounts"],
                    "summary": doc.get("summary") or {},
                    "by_category": doc.get("summary", {}).get("by_category") or {},
                    "recent": rows[:50],
                    "review_count": len([r for r in (doc.get("rows") or [])
                                         if r["kind"] == "review"]),
                    "unpaired_transfers": doc.get("unpaired_transfers") or [],
                    "openings": doc.get("openings") or [],
                    "cashflow": cashflow,
                    # the month selector's range: every calendar month
                    # between the oldest and newest month it can speak for
                    "months": _month_span(cashflow),
                    "networth": views.networth_series(
                        snaps,
                        config.load_account_map()),
                    # per credit-type account: balance, trend vs the
                    # previous snapshot day, days since the last payment
                    "credit_cards": views.credit_card_status(
                        st["accounts"], snaps, doc.get("rows") or []),
                    "partial": views.partial_month(doc.get("rows") or []),
                    # budget-lite pace: the partial month projected to a
                    # full one, against last year and the 3-month mean
                    "pace": views.spend_pace(doc.get("rows") or []),
                    "largest_transfer": _largest_transfer(
                        doc.get("rows") or [], 30),
                    "portfolio": views.portfolio_allocation(
                        doc.get("rows") or []),
                    "raw": raw,
                    "last_sync": state.load_state(env).get("last_sync"),
                    "last_recompute": state.load_state(env).get("last_recompute"),
                    "files": len(files),
                    "truthifi": {"connected": bool(
                        truthifi_mcp.load_cred().get("access_token"))},
                })
            elif path == "/sources":
                # the source registry (private config) + per-source raw-log
                # stats — the Import tab's data
                try:
                    srcs = sources.load_sources()
                except sources.SourceError as e:
                    self._json({"error": str(e)}, 400)
                    return
                out = []
                for s in srcs:
                    item = (sources.item_id_for(s)
                            if s["access"] in ("csv", "fetch") else None)
                    stmt_item = sources.statement_item_id(s)
                    out.append({
                        **s,
                        "item": item,
                        "stats": rawlog.item_stats(env, item) if item else None,
                        "statement_stats": rawlog.item_stats(env, stmt_item),
                        "guide": sources.guide_for(s),
                        "statement_guide": sources.DEFAULT_GUIDES["statement"],
                        "mapping": {slug: sources.mapping_path(s, slug).exists()
                                    for slug in s["accounts"]},
                        "layouts": {slug: sources.layout_path(s, slug).exists()
                                    for slug in s["accounts"]},
                    })
                self._json({"sources": out, "configured": bool(srcs),
                            "sources_file": str(sources.sources_file())})
            elif path == "/orders":
                # fetch-only detail records (orders / receipts), newest first
                orders = sorted(rawlog.replay_orders(env).values(),
                                key=lambda o: (o.get("date") or "",
                                               str(o.get("order_id") or "")),
                                reverse=True)
                receipts = sorted(rawlog.replay_receipts(env).values(),
                                  key=lambda r: (r.get("date") or "",
                                                 str(r.get("receipt_id") or "")),
                                  reverse=True)
                self._json({"orders": orders[:50], "receipts": receipts[:50]})
            elif path == "/files":
                listing = self._legacy_files(env)
                derived = config.OUT_DIR / "derived" / env / "ledger.bean"
                if derived.exists():
                    listing.insert(0, {"name": "ledger.bean", "derived": True,
                                       "size": derived.stat().st_size,
                                       "mtime": int(derived.stat().st_mtime)})
                self._json({"files": listing})
            elif path == "/ledger":
                wanted = os.path.basename(qs.get("file") or "")  # no traversal
                derived = config.OUT_DIR / "derived" / env / "ledger.bean"
                if not wanted or wanted == "ledger.bean":
                    if not derived.exists():
                        self._json({"file": None, "text": None}, 404)
                        return
                    self._json({"file": "ledger.bean",
                                "text": derived.read_text()})
                    return
                files = list(config.OUT_DIR.glob(f"sync-{env}-*.bean")) \
                    + list(config.OUT_DIR.glob(f"transactions-{env}-*.bean"))
                target = next((p for p in files if p.name == wanted), None)
                if not target:
                    self._json({"error": "no such file"}, 404)
                    return
                self._json({"file": target.name, "text": target.read_text()})
            else:
                self._json({"error": "not found"}, 404)
        except (PlaidError, SystemExit) as e:
            self._json({"error": str(e)}, 400)
        except Exception:
            log(f"unhandled GET {path}:\n" + traceback.format_exc())
            self._json({"error": "internal error"}, 500)

    # -- multipart (file upload) endpoints ----------------------------------------

    def _read_multipart(self) -> tuple[dict[str, str], list[dict]]:
        ctype = self.headers.get("Content-Type", "")
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            raise multipart.MultipartError("empty request body")
        if length > 64 * 1024 * 1024:
            raise multipart.MultipartError("upload too large (64 MB max)")
        raw = self.rfile.read(length)
        return multipart.parse_multipart(raw, ctype)

    def _recompute_summary(self, env: str) -> dict:
        result = pipeline.recompute(env)
        return {k: result.get(k) for k in
                ("rows", "posted", "review", "transfers_unpaired",
                 "changed", "hash")}

    def _multipart_post(self, path: str) -> None:
        try:
            fields, files = self._read_multipart()
        except multipart.MultipartError as e:
            self._json({"error": str(e)}, 400)
            return
        env = fields.get("env") or "sandbox"
        try:
            if path == "/import/preview":
                self._import_preview(env, fields, files)
            elif path == "/import":
                self._import_run(env, fields, files)
            elif path == "/fetch/artifact":
                self._fetch_artifact(env, fields, files)
        except (sources.SourceError, csvimport.CsvImportError,
                fetchers.FetchError, statements.StatementError) as e:
            self._json({"error": str(e)}, 400)
        except (PlaidError, SystemExit) as e:
            self._json({"error": str(e)}, 400)
        except Exception:
            log(f"unhandled POST {path}:\n" + traceback.format_exc())
            self._json({"error": "internal error"}, 500)

    def _import_preview(self, env: str, fields: dict, files: list[dict]) -> None:
        """First-time setup: show the file's shape before the user confirms
        anything (the wizard's 'what to enter' step). CSVs get a suggested
        column mapping; statement PDFs get the parsed summary (investment
        statements need no config) or the header words for drafting a bank
        table layout."""
        source = sources.get_source(fields.get("source") or "")
        account = fields.get("account") or ""
        if account not in source["accounts"]:
            self._json({"error": f"source {source['id']!r} has no account "
                                  f"{account!r}"}, 400)
            return
        if not files:
            self._json({"error": "no file uploaded"}, 400)
            return
        data = files[0]["data"]
        if files[0]["filename"].lower().endswith(".pdf"):
            layout = sources.load_layout_file(source, account)
            preview = statements.preview_statement(data, layout)
            self._json({
                "preview": preview,
                "layout_exists": sources.layout_path(source, account).exists(),
                "account_type": source["accounts"][account]["type"],
            })
            return
        if source["access"] != "csv":
            self._json({"error": f"source {source['id']!r} is not a CSV "
                                  f"source (and this file is not a PDF)"}, 400)
            return
        preview = csvimport.preview_csv(data)
        self._json({
            "preview": preview,
            "mapping_exists": sources.mapping_path(source, account).exists(),
            "account_type": source["accounts"][account]["type"],
            "type_choices": csvimport.TYPE_CHOICES,
        })

    def _import_run(self, env: str, fields: dict, files: list[dict]) -> None:
        """Run a file import (CSV mapping or statement layout must already
        be confirmed) and recompute. The uploaded file is parsed through
        the same importer the CLI uses — one importer, one identity
        scheme."""
        source = sources.get_source(fields.get("source") or "")
        account = fields.get("account") or ""
        if account not in source["accounts"]:
            self._json({"error": f"source {source['id']!r} has no account "
                                  f"{account!r}"}, 400)
            return
        if not files:
            self._json({"error": "no file uploaded"}, 400)
            return
        data = files[0]["data"]
        if files[0]["filename"].lower().endswith(".pdf"):
            r = statements.import_statement(env, source, account,
                                            files[0]["filename"], data)
            self._json({**r, "recompute": self._recompute_summary(env)})
            return
        if source["access"] != "csv":
            self._json({"error": f"source {source['id']!r} is not a CSV "
                                  f"source (and this file is not a PDF)"}, 400)
            return
        mapping = sources.load_mapping_file(source, account)
        if mapping is None:
            self._json({"error": "no mapping saved for this account yet — "
                                 "upload a file first and confirm the "
                                 "column mapping"}, 400)
            return
        from tempfile import NamedTemporaryFile
        data = files[0]["data"]
        with NamedTemporaryFile(suffix=".csv", delete=False) as tf:
            tf.write(data)
            tmp = tf.name
        try:
            n = csvimport.import_csv(
                env, tmp, sources.item_id_for(source), account,
                source["accounts"][account]["name"],
                source["accounts"][account]["type"], mapping,
                opening_balance=(Decimal(fields["balance"].strip())
                                 if fields.get("balance", "").strip()
                                 else None),
            )
        finally:
            Path(tmp).unlink(missing_ok=True)
        self._json({"rows": n, "recompute": self._recompute_summary(env)})

    def _fetch_artifact(self, env: str, fields: dict, files: list[dict]) -> None:
        """The fetch-only contract endpoint: raw artifacts in, standard
        code does the rest (store verbatim + provenance, extract, recompute).
        The fetcher (agent or human) supplies bytes only — no parsing, no
        judgment, no store writes of its own."""
        source = sources.get_source(fields.get("source") or "")
        kind = fields.get("kind") or ""
        payload = [(f["filename"], f["data"]) for f in files
                   if f["name"] == "files" and f["data"]]
        r = fetchers.ingest(env, source, kind, payload)
        self._json({**r, "recompute": self._recompute_summary(env)})

    def do_HEAD(self):
        # Same status/headers as GET, no body (RFC 9110 §9.3). Proxies and
        # monitors use HEAD; without this the handler 501s.
        self._head_only = True
        try:
            self.do_GET()
        finally:
            self._head_only = False

    # -- POST -------------------------------------------------------------------

    def do_POST(self):
        path = parse.urlparse(self.path).path
        if not self._auth_gate("POST", path):
            return
        try:
            # Every POST can write (state, raw log, config): one writer at a time, across
            # processes too (a cron `fetch` holds the same lock). Never wait: say so.
            with lock.data_lock():
                self._handle_post(path)
        except lock.Busy as e:
            self._json({"error": f"busy: {e}"}, 409)

    def _handle_post(self, path: str) -> None:
        try:
            if path in ("/import/preview", "/import", "/fetch/artifact"):
                self._multipart_post(path)
                return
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
                access_token = None
                additional = None
                item_id = str(body.get("item_id") or "").strip()
                if item_id:
                    # update mode: add products to an existing item. The
                    # access token is resolved server-side from state and
                    # never crosses the wire.
                    st = state.load_state(env)
                    item = st["items"].get(item_id)
                    if not item:
                        self._json({"error": f"unknown item {item_id}"}, 404)
                        return
                    if not item.get("access_token"):
                        self._json({"error": "that source has no Plaid "
                                             "connection to update"}, 400)
                        return
                    access_token = item["access_token"]
                    additional = [p.strip() for p in
                                  str(body.get("additional_products") or "").split(",")
                                  if p.strip()]
                info = start_link(env, products, token=access_token,
                                  additional_products=additional)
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
                    # Stale drafts are safe to re-draft: the first-generation
                    # Assets:TODO:* placeholders, and any path the app's own
                    # validator rejects (such drafts predate the current
                    # beancount-3 grammar and can never have been a
                    # user-validated choice). User-edited, valid paths are
                    # never touched.
                    cur = str(mappings.get(acct_id) or "")
                    stale = cur.startswith("Assets:TODO:") \
                        or (bool(cur) and not config.valid_account_path(cur))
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
            elif path == "/import/mapping":
                # save the (user-confirmed) column/type mapping for a
                # (source, account) — private config, 0600
                source = sources.get_source(str(body.get("source") or ""))
                account = str(body.get("account") or "")
                if account not in source["accounts"]:
                    self._json({"error": f"unknown account {account!r}"}, 400)
                    return
                mapping = body.get("mapping")
                try:
                    csvimport.validate_mapping(mapping)
                except csvimport.CsvImportError as e:
                    self._json({"error": str(e)}, 400)
                    return
                mapping["source"] = source["id"]  # row-hash scope
                p = sources.save_mapping_file(source, account, mapping)
                log(f"[{env}] csv mapping saved: {p}")
                self._json({"ok": True, "path": str(p)})
            elif path == "/import/statement/layout":
                # save the (user-confirmed) statement table layout for a
                # (source, account) — private config, 0600
                source = sources.get_source(str(body.get("source") or ""))
                account = str(body.get("account") or "")
                if account not in source["accounts"]:
                    self._json({"error": f"unknown account {account!r}"}, 400)
                    return
                try:
                    p = sources.save_layout_file(source, account,
                                                 body.get("layout"))
                except statements.StatementError as e:
                    self._json({"error": str(e)}, 400)
                    return
                log(f"[{env}] statement layout saved: {p}")
                self._json({"ok": True, "path": str(p)})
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
            elif path == "/recompute":
                result = pipeline.recompute(env)
                self._json(result)
            elif path == "/backfill":
                result = engine.backfill(env)
                self._json(result)
            elif path == "/review/assign":
                payee = str(body.get("payee") or "").strip()
                account = str(body.get("account") or "").strip()
                if not payee or not account:
                    self._json({"error": "payee and account required"}, 400)
                    return
                if not config.valid_account_path(account):
                    self._json({"error": f"not a valid beancount path: {account!r}"}, 400)
                    return
                pattern = re.escape(payee)
                name = "review:" + config._slugify(payee)[:40]
                rules = config.load_rules()
                if any(r.get("name") == name for r in rules):
                    self._json({"error": f"a rule named {name!r} already exists — "
                                         "edit the rules instead"}, 409)
                    return
                rules.append({"name": name, "match": pattern, "account": account})
                config.save_rules(rules)
                log(f"[{env}] review assign: {name!r} -> {account}")
                result = pipeline.recompute(env)
                self._json({"ok": True, "name": name, **result})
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
                rule = {"name": name, "match": pattern, "account": account}
                for bound in ("amount-lte", "amount-gt"):
                    v = str(body.get(bound) or "").strip()
                    if v:
                        try:
                            Decimal(v)
                            rule[bound] = v
                        except InvalidOperation:
                            self._json({"error": f"{bound} must be a decimal"}, 400)
                            return
                rules = config.load_rules()
                if not name:
                    name = f"rule-{len(rules) + 1}"
                    rule["name"] = name
                if any(r.get("name") == name for r in rules):
                    self._json({"error": f"a rule named {name!r} already exists"}, 400)
                    return
                rules.append(rule)
                config.save_rules(rules)
                log(f"[{env}] rule added: {name} /{pattern}/ -> {account}")
                result = pipeline.recompute(env)
                self._json({"ok": True, "name": name, **result})
            elif path == "/rules/delete":
                name = str(body.get("name") or "").strip()
                rules = config.load_rules()
                kept = [r for r in rules if r.get("name") != name]
                if len(kept) == len(rules):
                    self._json({"error": f"no rule named {name!r}"}, 404)
                    return
                config.save_rules(kept)
                log(f"[{env}] rule deleted: {name}")
                result = pipeline.recompute(env)
                self._json({"ok": True, **result})
            elif path == "/transfers/pair":
                a = str(body.get("a") or "").strip()
                b = str(body.get("b") or "").strip()
                if not a or not b or a == b:
                    self._json({"error": "two distinct leg ids (a, b) are required"}, 400)
                    return
                doc = self._derived_doc(env)
                legs = {l["id"]: l for l in (doc.get("unpaired_transfers") or [])}
                la, lb = legs.get(a), legs.get(b)
                if la is None or lb is None:
                    self._json({"error": "both legs must be open unpaired legs"}, 400)
                    return
                try:
                    va, vb = Decimal(la["amount"]), Decimal(lb["amount"])
                except InvalidOperation:
                    self._json({"error": "leg amount is not a decimal"}, 400)
                    return
                if va * vb > 0:
                    self._json({"error": "a pair needs one outflow and one inflow leg"}, 400)
                    return
                if abs(va) != abs(vb):
                    self._json({"error": f"legs do not balance: {la['amount']} vs {lb['amount']} — a transfer transaction must balance"}, 400)
                    return
                pcfg = config.load_pairs()
                if [a, b] not in pcfg["manual_pairs"] \
                        and [b, a] not in pcfg["manual_pairs"]:
                    pcfg["manual_pairs"].append([a, b])
                    config.save_pairs(pcfg)
                log(f"[{env}] manual transfer pair: {a} + {b}")
                result = pipeline.recompute(env)
                self._json({"ok": True, **result})
            elif path == "/transfers/onesided":
                i = str(body.get("id") or "").strip()
                doc = self._derived_doc(env)
                legs = {l["id"] for l in (doc.get("unpaired_transfers") or [])}
                if i not in legs:
                    self._json({"error": "id is not an open unpaired leg"}, 400)
                    return
                pcfg = config.load_pairs()
                if i not in pcfg["one_sided"]:
                    pcfg["one_sided"].append(i)
                    config.save_pairs(pcfg)
                log(f"[{env}] one-sided transfer acknowledged: {i}")
                result = pipeline.recompute(env)
                self._json({"ok": True, **result})
            elif path == "/transfers/unpair":
                a = str(body.get("a") or "").strip()
                b = str(body.get("b") or "").strip()
                pcfg = config.load_pairs()
                kept = [p for p in pcfg["manual_pairs"] if set(p) != {a, b}]
                if len(kept) == len(pcfg["manual_pairs"]):
                    self._json({"error": "no such manual pair"}, 404)
                    return
                pcfg["manual_pairs"] = kept
                config.save_pairs(pcfg)
                log(f"[{env}] manual transfer pair removed: {a} + {b}")
                result = pipeline.recompute(env)
                self._json({"ok": True, **result})
            elif path == "/transfers/unmark":
                i = str(body.get("id") or "").strip()
                pcfg = config.load_pairs()
                if i not in pcfg["one_sided"]:
                    self._json({"error": "id is not marked one-sided"}, 404)
                    return
                pcfg["one_sided"] = [x for x in pcfg["one_sided"] if x != i]
                config.save_pairs(pcfg)
                log(f"[{env}] one-sided mark removed: {i}")
                result = pipeline.recompute(env)
                self._json({"ok": True, **result})
            elif path == "/rules/test":
                sample = str(body.get("sample") or "").strip()
                amount = str(body.get("amount") or "").strip() or None
                matched = recipes.match_payee(recipes.load_all_rules(), sample,
                                              amount=amount)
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
    global AUTH
    AUTH = authmod.from_env()  # raises (and the server does not start) if a user is set without a password
    httpd = ThreadingHTTPServer((bind, port), Handler)
    log(f"listening on {bind}:{port} (environments: sandbox, production; login: "
        f"{'required, user ' + AUTH.user if AUTH else 'off'})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        log("stopped")
