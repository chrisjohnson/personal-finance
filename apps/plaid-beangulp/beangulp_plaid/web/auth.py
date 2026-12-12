"""Optional single-user login for the web app.

Off by default (the standing home-network setup has no login). Turn it on with environment variables:

    BEANGULP_AUTH_USER       the one user name for this instance (unset = no login)
    BEANGULP_AUTH_PASSWORD   that user's password (required when the user is set: the server refuses to start without it)
    BEANGULP_SESSION_SECRET  optional key for signing session cookies; default derives it from the password, so changing the
                             password signs everyone out
    BEANGULP_SESSION_HOURS   session lifetime, default 12
    BEANGULP_COOKIE_SECURE   "1" forces the Secure cookie flag (it is also set when the request says X-Forwarded-Proto: https)

Browsers get a login page and a signed, HttpOnly, SameSite=Lax session cookie. Scripts and agents can send the same credentials
as HTTP Basic auth instead. /healthz stays open (it reveals nothing). Failed logins are slowed down and, after a few in a row,
refused for a minute.

Why SameSite=Lax and not Strict: the Truthifi OAuth callback is a top-level navigation from another site; a Strict cookie would
not be sent with it and the callback would land on the login page.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import os
import threading
import time
from typing import Mapping
from urllib import parse

COOKIE = "bg_session"
OPEN_PATHS = {"/healthz", "/login"}  # /login is handled by the login flow itself
FAIL_LIMIT = 5          # consecutive failures before a lockout
LOCKOUT_SECONDS = 60
FAIL_DELAY = 0.7        # seconds slept on every failed attempt


class AuthConfigError(SystemExit):
    pass


class Auth:
    def __init__(self, user: str, password: str, secret: str = "", hours: float = 12.0, *, clock=time.time):
        if not user or not password:
            raise AuthConfigError("BEANGULP_AUTH_USER is set but BEANGULP_AUTH_PASSWORD is empty: refusing to start with a "
                                  "login that anyone could pass")
        self.user = user
        self._password = password
        key_material = secret or ("beangulp-session|" + password)
        self._key = hashlib.sha256(key_material.encode()).digest()
        self.ttl = int(hours * 3600)
        self._clock = clock
        self._lock = threading.Lock()
        self._failures = 0
        self._locked_until = 0.0

    # -- credentials -------------------------------------------------------------

    def check_credentials(self, user: str, password: str) -> bool:
        # compare both fields every time, in constant time
        ok_user = hmac.compare_digest(user.encode(), self.user.encode())
        ok_pass = hmac.compare_digest(password.encode(), self._password.encode())
        return ok_user and ok_pass

    def check_basic(self, header: str) -> bool:
        if not header or not header.lower().startswith("basic "):
            return False
        try:
            raw = base64.b64decode(header[6:].strip(), validate=True).decode()
        except Exception:
            return False
        user, sep, password = raw.partition(":")
        return bool(sep) and self.check_credentials(user, password)

    # -- sessions ----------------------------------------------------------------

    def _sign(self, payload: str) -> str:
        return hmac.new(self._key, payload.encode(), hashlib.sha256).hexdigest()

    def new_session(self) -> str:
        expiry = str(int(self._clock()) + self.ttl)
        return f"v1.{expiry}.{self._sign('v1.' + expiry)}"

    def check_session(self, token: str) -> bool:
        try:
            version, expiry, sig = token.split(".")
        except ValueError:
            return False
        if version != "v1" or not expiry.isdigit():
            return False
        if not hmac.compare_digest(sig, self._sign(f"{version}.{expiry}")):
            return False
        return int(expiry) > self._clock()

    def session_from_cookie_header(self, cookie_header: str) -> bool:
        for part in (cookie_header or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE:
                return self.check_session(value)
        return False

    # -- brute-force slowdown ----------------------------------------------------

    def locked_for(self) -> int:
        with self._lock:
            remaining = self._locked_until - self._clock()
            return int(remaining) + 1 if remaining > 0 else 0

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._failures >= FAIL_LIMIT:
                self._locked_until = self._clock() + LOCKOUT_SECONDS
                self._failures = 0

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._locked_until = 0.0

    # -- request decisions -------------------------------------------------------

    def is_authorized(self, headers: Mapping[str, str]) -> bool:
        return (self.session_from_cookie_header(headers.get("Cookie", ""))
                or self.check_basic(headers.get("Authorization", "")))

    def cookie_header(self, token: str, secure: bool, *, clear: bool = False) -> str:
        parts = [f"{COOKIE}={'' if clear else token}", "Path=/", "HttpOnly", "SameSite=Lax",
                 "Max-Age=0" if clear else f"Max-Age={self.ttl}"]
        if secure:
            parts.append("Secure")
        return "; ".join(parts)


def from_env(environ: Mapping[str, str] | None = None) -> Auth | None:
    env = os.environ if environ is None else environ
    user = env.get("BEANGULP_AUTH_USER", "")
    if not user:
        return None
    return Auth(user, env.get("BEANGULP_AUTH_PASSWORD", ""), env.get("BEANGULP_SESSION_SECRET", ""),
                float(env.get("BEANGULP_SESSION_HOURS") or 12))


def safe_next(value: str) -> str:
    """Only same-site paths (no scheme, no //host) are valid post-login destinations."""
    value = parse.unquote(value or "/")
    return value if value.startswith("/") and not value.startswith("//") and "\\" not in value else "/"


def origin_ok(headers: Mapping[str, str]) -> bool:
    """CSRF guard for cookie-authenticated writes: a cross-site Origin is refused."""
    origin = headers.get("Origin")
    if not origin or origin == "null":
        return origin is None
    host = headers.get("X-Forwarded-Host") or headers.get("Host") or ""
    return parse.urlparse(origin).netloc == host


def login_page(next_path: str = "/", error: str = "") -> str:
    err = f'<p class="err">{html.escape(error)}</p>' if error else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sign in</title><style>
body{{font:16px system-ui,sans-serif;background:#0f1115;color:#e8eaed;display:grid;place-items:center;min-height:100vh;margin:0}}
form{{background:#1a1d24;border:1px solid #2a2d35;border-radius:12px;padding:28px;width:min(340px,90vw)}}
h1{{font-size:20px;margin:0 0 18px}}label{{display:block;font-size:13px;color:#9aa0a8;margin:12px 0 4px}}
input{{width:100%;box-sizing:border-box;padding:10px;border-radius:8px;border:1px solid #333;background:#0f1115;color:inherit;font-size:16px}}
button{{margin-top:18px;width:100%;padding:11px;border:0;border-radius:8px;background:#557da1;color:#fff;font-size:16px;cursor:pointer}}
.err{{color:#ff8a80;margin:0 0 8px}}</style></head><body>
<form method="post" action="/login"><h1>personal-finance</h1>{err}
<input type="hidden" name="next" value="{html.escape(next_path, quote=True)}">
<label for="u">User</label><input id="u" name="user" autocomplete="username" autofocus required>
<label for="p">Password</label><input id="p" name="password" type="password" autocomplete="current-password" required>
<button type="submit">Sign in</button></form></body></html>"""
