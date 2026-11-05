#!/usr/bin/env python3
"""link_server.py — a tiny web server that walks a user through Plaid Link
in production, entirely server-side.

Why this exists: production Plaid Link requires a redirect_uri that is HTTPS
AND pre-registered in the Plaid dashboard. This box is a home machine behind
NAT with no public HTTPS hostname, so the seamless redirect flow is not an
option. Instead we use the server-side poll:

    1. /link/token/create  (with a `user` object)      -> link_token
    2. the user opens the Link URL in their browser and logs in
    3. we poll /link/token/get                          -> public_token
    4. /item/public_token/exchange                      -> access_token
    5. access_token saved to state/production.json

The public_token never passes through the user's browser — it goes straight
from Plaid to this server. The page only ever shows the Link URL and status.

Stdlib only. Run:  python3 link_server.py [port]     (default 8899)
"""

from __future__ import annotations

import base64
import json
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib import parse

import plaid_beangulp as pb

ENV = "production"
PRODUCTS = ["transactions"]
CLIENT_USER_ID = "home-user-1"   # not PII; used only to search Plaid logs
POLL_TIMEOUT_S = 300             # link tokens live ~5 minutes
LOG_PATH = pb.OUT_DIR / "link-server.log"

# One active link session at a time (single-user tool).
_lock = threading.Lock()
SESSION: dict = {
    "state": "idle",        # idle | waiting | connected | expired | error
    "link_token": None,
    "link_url": None,
    "expiration": None,
    "item_id": None,
    "error": None,
}


def log(msg: str) -> None:
    line = f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} {msg}\n"
    try:
        pb.OUT_DIR.mkdir(parents=True, exist_ok=True)
        with open(LOG_PATH, "a") as f:
            f.write(line)
    except Exception:
        pass
    print(line, end="", file=sys.stderr)


def create_link_token() -> dict:
    fields: dict = {
        "client_name": "Personal Finance",
        "language": "en",
        "country_codes": ["US"],
        "products": PRODUCTS,
        "user": {"client_user_id": CLIENT_USER_ID},
    }
    payload = pb.plaid_post(ENV, "/link/token/create", fields)
    link_token = payload["link_token"]
    link_client_id = payload["link_client_id"]
    frag = base64.b64encode(json.dumps({
        "clientID": link_client_id,
        "linkToken": link_token,
        "version": "stable",
    }).encode()).decode()
    return {
        "link_token": link_token,
        "link_url": pb.LINK_URLS[ENV] + frag,
        "expiration": payload.get("expiration"),
    }


def poll_link_token(link_token: str) -> tuple[str, str | None, str | None]:
    """Return (status, public_token, error).

    status is one of: "ready" | "pending" | "expired" | "error".
    """
    try:
        payload = pb.plaid_post(ENV, "/link/token/get", {"link_token": link_token})
    except pb.PlaidError as e:
        code = e.code.upper()
        # Not-ready / in-progress shapes are expected while the user is in Link.
        if any(k in code for k in ("NOT_READY", "PENDING", "IN_PROGRESS", "NOT_FOUND")):
            return "pending", None, None
        if "EXPIR" in code:
            return "expired", None, e.message
        return "error", None, str(e)
    token = payload.get("public_token")
    if token:
        return "ready", token, None
    return "pending", None, None


def exchange_public_token(public_token: str) -> dict:
    payload = pb.plaid_post(ENV, "/item/public_token/exchange",
                            {"public_token": public_token})
    state = pb.load_state(ENV)
    state.update({
        "env": ENV,
        "access_token": payload["access_token"],
        "item_id": payload.get("item_id"),
        "linked": time.strftime("%Y-%m-%d"),
        "cursor": None,
        "accounts": {},
    })
    pb.save_state(ENV, state)
    return {"item_id": payload.get("item_id")}


def advance_session() -> None:
    """If we're waiting, poll Plaid and, on success, exchange + save."""
    with _lock:
        if SESSION["state"] != "waiting" or not SESSION["link_token"]:
            return
        status, token, err = poll_link_token(SESSION["link_token"])
        if status == "pending":
            if SESSION.get("expiration"):
                # If the token has lapsed, stop waiting.
                pass
            return
        if status == "expired":
            SESSION.update(state="expired", error="link token expired — start again")
            log("session expired")
            return
        if status == "error":
            SESSION.update(state="error", error=err)
            log(f"poll error: {err}")
            return
        # ready
        log("public_token received; exchanging")
        try:
            info = exchange_public_token(token)
        except pb.PlaidError as e:
            SESSION.update(state="error", error=f"exchange failed: {e}")
            log(f"exchange failed: {e}")
            return
        SESSION.update(state="connected", item_id=info.get("item_id"),
                       link_token=None)
        log(f"connected item_id={info.get('item_id')}")


# --- HTML ----------------------------------------------------------------------

PAGE = """<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Plaid Link — Personal Finance</title>
<style>
  :root { color-scheme: light dark; }
  body { font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
         max-width: 46rem; margin: 3rem auto; padding: 0 1.25rem; line-height: 1.5; }
  h1 { font-size: 1.4rem; }
  .card { border: 1px solid #8884; border-radius: 12px; padding: 1.25rem;
          margin: 1rem 0; }
  button { font: inherit; padding: .6rem 1rem; border-radius: 8px;
           border: 1px solid #8886; background: #4f7cff; color: #fff; cursor: pointer; }
  button.secondary { background: transparent; color: inherit; }
  button:disabled { opacity: .5; cursor: default; }
  a.linkbtn { display:inline-block; font: inherit; padding:.6rem 1rem;
              border-radius:8px; background:#111; color:#fff; text-decoration:none; }
  .status { font-variant-numeric: tabular-nums; }
  .ok { color: #1a7f37; } .err { color: #b42318; } .wait { color: #8a6d00; }
  code { background: #8882; padding: .1rem .35rem; border-radius: 4px; }
  .muted { opacity: .7; font-size: .9rem; }
  textarea { width: 100%; font: inherit; box-sizing: border-box; }
</style></head>
<body>
  <h1>Connect a bank account via Plaid</h1>
  <p class="muted">This temporary server runs on your DSH box. Complete the steps
     below; the access token is stored on the box, not in your browser.</p>

  <div class="card" id="step1">
    <h3>1. Start a Link session</h3>
    <button id="startBtn" onclick="startLink()">Start Plaid Link</button>
    <span id="startStatus" class="status"></span>
  </div>

  <div class="card" id="step2" hidden>
    <h3>2. Log in to your bank</h3>
    <p>Open Plaid Link in a new tab, choose your institution, and sign in.</p>
    <a class="linkbtn" id="linkUrl" target="_blank" rel="noopener">Open Plaid Link</a>
    <p class="status" id="waitStatus">Waiting for you to finish… (auto-detects)</p>
  </div>

  <div class="card" id="step3" hidden>
    <h3>3. Done</h3>
    <p class="ok" id="doneMsg"></p>
    <p class="muted">Next, on the box: <code>python3 plaid_beangulp.py
       --env production accounts --init-map</code>, then edit
       <code>accounts.json</code>.</p>
  </div>

  <div class="card" id="step4" hidden>
    <h3>Fallback: paste the public token</h3>
    <p class="muted">If auto-detect doesn't catch it, Plaid Link shows a
       <code>public_token</code> (in the URL or success screen). Paste it here.</p>
    <textarea id="pt" rows="3" placeholder="public_token…"></textarea>
    <p><button class="secondary" onclick="exchangeManual()">Exchange token</button>
       <span class="status" id="manualStatus"></span></p>
  </div>

<script>
async function jget(url){ const r = await fetch(url); return r.json(); }
async function jpost(url, body){
  const r = await fetch(url, {method:'POST',
    headers:{'Content-Type':'application/x-www-form-urlencoded'},
    body: new URLSearchParams(body).toString()});
  return r.json();
}
let pollTimer = null;

async function startLink(){
  document.getElementById('startBtn').disabled = true;
  const s = document.getElementById('startStatus');
  s.textContent = 'creating link token…';
  const r = await jpost('/start', {});
  if (r.error){ s.textContent = r.error; s.className='status err';
                document.getElementById('startBtn').disabled=false; return; }
  s.textContent = 'ready'; s.className='status ok';
  const a = document.getElementById('linkUrl');
  a.href = r.link_url; a.target='_blank';
  document.getElementById('step2').hidden = false;
  document.getElementById('step4').hidden = false;
  poll();
  pollTimer = setInterval(poll, 3000);
}
async function poll(){
  const st = await jget('/status');
  const w = document.getElementById('waitStatus');
  if (st.state === 'connected'){
    clearInterval(pollTimer);
    w.hidden = true;
    document.getElementById('step3').hidden = false;
    document.getElementById('doneMsg').textContent =
      'Connected. item_id = ' + (st.item_id || '(unknown)') +
      '. Access token saved to state/production.json.';
    window.scrollTo(0, document.body.scrollHeight);
  } else if (st.state === 'expired'){
    clearInterval(pollTimer);
    w.textContent = 'Link session expired — start a new one.'; w.className='status err';
    document.getElementById('startBtn').disabled = false;
  } else if (st.state === 'error'){
    clearInterval(pollTimer);
    w.textContent = 'Error: ' + (st.error||'unknown'); w.className='status err';
    document.getElementById('startBtn').disabled = false;
  } else {
    w.textContent = 'Waiting for you to finish… (auto-detects)'; w.className='status wait';
  }
}
async function exchangeManual(){
  const pt = document.getElementById('pt').value.trim();
  const s = document.getElementById('manualStatus');
  if (!pt){ s.textContent='paste a token first'; return; }
  s.textContent = 'exchanging…';
  const r = await jpost('/exchange', {public_token: pt});
  if (r.error){ s.textContent = r.error; s.className='status err'; return; }
  s.textContent = 'connected'; s.className='status ok';
  document.getElementById('step3').hidden = false;
  document.getElementById('doneMsg').textContent =
    'Connected. item_id = ' + (r.item_id || '(unknown)') +
    '. Access token saved to state/production.json.';
}
// Refresh status if the page is already on a waiting session.
window.addEventListener('load', async () => {
  const st = await jget('/status');
  if (st.state === 'waiting' && st.link_url){
    document.getElementById('startBtn').disabled = true;
    const a = document.getElementById('linkUrl');
    a.href = st.link_url; a.target='_blank';
    document.getElementById('step2').hidden = false;
    document.getElementById('step4').hidden = false;
    pollTimer = setInterval(poll, 3000);
  }
});
</script>
</body></html>
"""


class Handler(BaseHTTPRequestHandler):
    server_version = "plaid-link/1.0"

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj: dict, code: int = 200) -> None:
        self._send(code, json.dumps(obj).encode(), "application/json")

    def log_message(self, fmt, *args):  # route to our log file
        log(f"http {self.address_string()} {fmt % args}")

    def do_GET(self):
        path = parse.urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._send(200, PAGE.encode(), "text/html; charset=utf-8")
        elif path == "/status":
            advance_session()
            with _lock:
                self._json({
                    "state": SESSION["state"],
                    "item_id": SESSION.get("item_id"),
                    "link_url": SESSION.get("link_url") if SESSION["state"] == "waiting" else None,
                    "error": SESSION.get("error"),
                })
        elif path == "/healthz":
            self._json({"ok": True})
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        path = parse.urlparse(self.path).path
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode() if length else ""
            form = dict(parse.parse_qsl(raw))
            if path == "/start":
                with _lock:
                    if SESSION["state"] == "waiting":
                        self._json({"error": "a session is already in progress — "
                                             "finish or let it expire first"})
                        return
                try:
                    info = create_link_token()
                except pb.PlaidError as e:
                    log(f"start failed: {e}")
                    self._json({"error": str(e)}, 400)
                    return
                with _lock:
                    SESSION.update(state="waiting", error=None, item_id=None, **info)
                log(f"link session started (expires {info.get('expiration')})")
                self._json({"link_url": info["link_url"]})
            elif path == "/exchange":
                pt = (form.get("public_token") or "").strip()
                if not pt:
                    self._json({"error": "no public_token provided"}, 400)
                    return
                try:
                    info = exchange_public_token(pt)
                except pb.PlaidError as e:
                    log(f"manual exchange failed: {e}")
                    self._json({"error": str(e)}, 400)
                    return
                with _lock:
                    SESSION.update(state="connected", item_id=info.get("item_id"),
                                   link_token=None)
                log(f"manual exchange connected item_id={info.get('item_id')}")
                self._json({"item_id": info.get("item_id")})
            else:
                self._json({"error": "not found"}, 404)
        except Exception:
            log("unhandled error:\n" + traceback.format_exc())
            self._json({"error": "internal error"}, 500)


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8899
    # Fail fast if the production secret is missing.
    try:
        pb.credentials(ENV)
    except SystemExit as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)
    httpd = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    log(f"listening on 0.0.0.0:{port} (env={ENV}, products={PRODUCTS})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        log("stopped")


if __name__ == "__main__":
    main()
