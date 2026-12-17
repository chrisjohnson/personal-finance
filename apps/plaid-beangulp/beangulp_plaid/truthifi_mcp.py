"""Truthifi MCP client: OAuth 2.0 (PKCE) + MCP Streamable HTTP transport.

Truthifi fronts several aggregation providers (Plaid, Yodlee,
ByAllAccounts) and exposes a read-only MCP server at
``https://api.truthifi.com/mcp``. The user's Truthifi account is the
identity; this module stores only the scoped OAuth tokens, in the
gitignored private config (``config/truthifi.json``).

The user's path is the web UI: the dashboard's Connect button hits
``/truthifi/login``, which 302-redirects the user's browser to
Truthifi's authorization screen; Truthifi sends the browser back to
``/truthifi/callback`` on this app's public URL, where the code is
exchanged for tokens. The browser never leaves the user's hands.

``begin()`` / ``finish()`` are the two halves of that flow;
``login_finish(callback_url)`` is a CLI fallback for headless use.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
from urllib import error, parse, request

from . import config

MCP_BASE = os.environ.get("TRUTHIFI_BASE_URL", "https://api.truthifi.com")
MCP_URL = MCP_BASE + "/mcp"
CLIENT_NAME = "beangulp-plaid"
# The web flow's redirect lands on this app's public URL; the browser stays in
# the user's hands the whole time. Set TRUTHIFI_REDIRECT_URI to the instance's
# own URL + /truthifi/callback (a deployment always does); the default is the
# local development server.
PUBLIC_REDIRECT_URI = os.environ.get(
    "TRUTHIFI_REDIRECT_URI",
    "http://localhost:8899/truthifi/callback")


class TruthifiError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# credential storage (private config, gitignored)

def _cred_path():
    return config.CONFIG_DIR / "truthifi.json"


def load_cred() -> dict:
    path = _cred_path()
    if path.exists():
        try:
            return json.loads(path.read_text())
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def save_cred(cred: dict) -> None:
    path = _cred_path()
    path.write_text(json.dumps(cred, indent=2) + "\n")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def _pending_path():
    return config.CONFIG_DIR / "truthifi-pending.json"


# ---------------------------------------------------------------------------
# OAuth (authorization code + PKCE, public client)

def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(32)
    challenge = _b64url(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge


def _http_json(url: str, payload: dict, form: bool = False) -> dict:
    body = (parse.urlencode(payload).encode() if form
            else json.dumps(payload).encode())
    ctype = ("application/x-www-form-urlencoded" if form
             else "application/json")
    req = request.Request(url, data=body,
                          headers={"Content-Type": ctype})
    try:
        with request.urlopen(req, timeout=config.TIMEOUT) as resp:
            return json.loads(resp.read())
    except error.HTTPError as e:
        raise TruthifiError(
            f"Truthifi {url.split(MCP_BASE)[-1]} failed: "
            f"{e.code} {e.read().decode()[:200]}") from None


def _register_client(redirect_uri: str = PUBLIC_REDIRECT_URI) -> str:
    data = _http_json(MCP_BASE + "/oauth/register", {
        "client_name": CLIENT_NAME,
        "redirect_uris": [redirect_uri],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "scope": "offline_access",
    })
    return data["client_id"]


def _token_exchange(form: dict) -> dict:
    return _http_json(MCP_BASE + "/oauth/token", form, form=True)


def begin(redirect_uri: str = PUBLIC_REDIRECT_URI) -> str:
    """Start the PKCE flow; return the authorization URL.

    The PKCE verifier + state are stashed so ``finish`` can exchange the
    code when the user's browser comes back. ``redirect_uri`` must be
    one this client registered with.
    """
    cred = load_cred()
    if cred.get("client_id") and cred.get("redirect_uri") == redirect_uri:
        client_id = cred["client_id"]
    else:  # a client is bound to its registered redirect URI
        client_id = _register_client(redirect_uri)
    verifier, challenge = _pkce_pair()
    state = secrets.token_urlsafe(16)
    (config.CONFIG_DIR).mkdir(parents=True, exist_ok=True)
    _pending_path().write_text(json.dumps({
        "client_id": client_id, "verifier": verifier, "state": state,
        "redirect_uri": redirect_uri,
    }))
    return MCP_BASE + "/oauth/authorize?" + parse.urlencode({
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": "offline_access",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })


def finish(code: str, state: str) -> dict:
    """Exchange the authorization code for tokens (web callback path)."""
    pending_path = _pending_path()
    if not pending_path.exists():
        raise TruthifiError("no pending login — start the connection first")
    pending = json.loads(pending_path.read_text())
    if state != pending["state"]:
        raise TruthifiError("state mismatch — start the connection again")
    if not code:
        raise TruthifiError("no authorization code in the callback")
    return _finish_with_code(code, pending)


def login_finish(callback_url: str) -> dict:
    """CLI fallback: complete from the URL the browser ended on."""
    query = parse.urlparse(callback_url).query or callback_url
    q = parse.parse_qs(query)
    return finish(q.get("code", [""])[0], q.get("state", [""])[0])


def _finish_with_code(code: str, pending: dict) -> dict:
    pending_path = _pending_path()
    if pending_path.exists():
        pending_path.unlink()
    tokens = _token_exchange({
        "grant_type": "authorization_code",
        "code": code,
        "code_verifier": pending["verifier"],
        "client_id": pending["client_id"],
        "redirect_uri": pending.get("redirect_uri",
                                     PUBLIC_REDIRECT_URI),
    })
    cred = load_cred()
    cred.update({"client_id": pending["client_id"],
                 "redirect_uri": pending.get("redirect_uri",
                                             PUBLIC_REDIRECT_URI), **tokens})
    if tokens.get("expires_in") is not None:
        cred["expires_at"] = time.time() + float(tokens["expires_in"])
    save_cred(cred)
    return cred


def access_token() -> str:
    """A live access token, transparently refreshing near expiry."""
    cred = load_cred()
    if not cred.get("access_token"):
        raise TruthifiError("not logged in — run: "
                            "python3 -m beangulp_plaid truthifi-login")
    expires_at = cred.get("expires_at")
    if (expires_at is not None and time.time() > expires_at - 60
            and cred.get("refresh_token")):
        tokens = _token_exchange({
            "grant_type": "refresh_token",
            "refresh_token": cred["refresh_token"],
            "client_id": cred["client_id"],
        })
        cred.update(tokens)
        if tokens.get("expires_in") is not None:
            cred["expires_at"] = time.time() + float(tokens["expires_in"])
        save_cred(cred)
    return cred["access_token"]


# ---------------------------------------------------------------------------
# MCP (Streamable HTTP, protocol 2025-03-26)

class McpSession:
    """One MCP session: initialize once, then tools/list + tools/call."""

    def __init__(self) -> None:
        self.session_id: str | None = None
        self._next_id = 0

    def _post(self, payload: dict) -> dict | None:
        headers = {
            "Authorization": f"Bearer {access_token()}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        req = request.Request(MCP_URL, data=json.dumps(payload).encode(),
                              headers=headers, method="POST")
        try:
            resp = request.urlopen(req, timeout=config.TIMEOUT)
        except error.HTTPError as e:
            raise TruthifiError(
                f"MCP request failed: {e.code} {e.read().decode()[:200]}") \
                from None
        with resp:
            sid = resp.headers.get("Mcp-Session-Id")
            if sid:
                self.session_id = sid
            ctype = resp.headers.get("Content-Type", "")
            text = resp.read().decode()
        if not text.strip():
            return None  # notification ack (202, empty body)
        return self._parse_body(text, ctype)

    @staticmethod
    def _parse_body(text: str, ctype: str) -> dict:
        if "text/event-stream" in ctype:
            for line in text.splitlines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data:
                    continue
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if "result" in obj or "error" in obj:
                    return obj
            raise TruthifiError(
                f"no JSON-RPC message in SSE response: {text[:200]}")
        return json.loads(text)

    def _rpc(self, method: str, params: dict | None = None) -> dict:
        self._next_id += 1
        msg = self._post({"jsonrpc": "2.0", "id": self._next_id,
                          "method": method, "params": params or {}})
        if msg is None:
            raise TruthifiError(f"empty response to {method}")
        if "error" in msg:
            raise TruthifiError(f"MCP error on {method}: {msg['error']}")
        return msg["result"]

    def initialize(self) -> dict:
        result = self._rpc("initialize", {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": CLIENT_NAME, "version": "1.0"},
        })
        self._post({"jsonrpc": "2.0",
                    "method": "notifications/initialized"})
        return result

    def tools_list(self) -> list[dict]:
        return self._rpc("tools/list", {}).get("tools", [])

    def call_tool(self, name: str, arguments: dict | None = None):
        result = self._rpc("tools/call",
                           {"name": name, "arguments": arguments or {}})
        if result.get("isError"):
            raise TruthifiError(f"tool {name} failed: "
                                f"{json.dumps(result.get('content'))[:400]}")
        out = []
        for chunk in result.get("content", []):
            if chunk.get("type") != "text":
                continue
            try:
                out.append(json.loads(chunk["text"]))
            except json.JSONDecodeError:
                out.append(chunk["text"])
        if len(out) == 1:
            return out[0]
        return out


def open_session() -> McpSession:
    s = McpSession()
    s.initialize()
    return s
