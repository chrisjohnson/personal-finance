"""Truthifi MCP client against a mock OAuth + MCP server (synthetic only)."""

import importlib
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib import parse

from beangulp_plaid import config
from beangulp_plaid import truthifi_mcp as tm


class MockTruthifi(BaseHTTPRequestHandler):
    """OAuth server + MCP endpoint in one. State in class attributes."""

    accounts = [
        {"id": "acc-1", "name": "Mock 401k", "institution": "Mockbroker",
         "balance": "10000.00"},
        {"id": "acc-2", "name": "Mock HSA", "institution": "Mockbroker",
         "balance": "2500.00"},
    ]
    transactions = [
        {"id": "tx-1", "date": "2026-10-01", "name": "Payroll Deferral",
         "amount": "-269.00", "account_id": "acc-1"},
        {"id": "tx-2", "date": "2026-10-05", "name": "Mock Index Fund",
         "amount": "1500.00", "account_id": "acc-1"},
        {"id": "tx-3", "date": "2026-11-01", "name": "Dividend",
         "amount": "-12.50", "account_id": "acc-1"},
    ]

    def log_message(self, *args):
        pass

    def _json(self, obj, status=200, headers=None):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        if self.path == "/oauth/register":
            self._json({"client_id": "mock-client"})
        elif self.path == "/oauth/token":
            form = dict(parse.parse_qs(raw.decode()))
            grant = form.get("grant_type", [""])[0]
            if grant == "authorization_code":
                if form.get("code", [""])[0] != "mock-code":
                    self._json({"error": "invalid_code"}, 400)
                    return
                self._json({"access_token": "at-1", "refresh_token": "rt-1",
                            "expires_in": 3600, "token_type": "bearer"})
            elif grant == "refresh_token":
                if form.get("refresh_token", [""])[0] != "rt-1":
                    self._json({"error": "invalid_grant"}, 400)
                    return
                self._json({"access_token": "at-2",
                            "expires_in": 3600, "token_type": "bearer"})
            else:
                self._json({"error": "unsupported_grant_type"}, 400)
        elif self.path == "/mcp":
            self._mcp(raw)
        else:
            self._json({"error": "not found"}, 404)

    def _mcp(self, raw: bytes):
        msg = json.loads(raw)
        method = msg.get("method")
        if "id" not in msg:  # notification
            self.send_response(202)
            self.end_headers()
            return
        if method == "initialize":
            self._json({"jsonrpc": "2.0", "id": msg["id"], "result": {
                "protocolVersion": "2025-03-26", "capabilities": {},
                "serverInfo": {"name": "mock", "version": "0"}}},
                headers={"Mcp-Session-Id": "sess-1"})
        elif method == "tools/list":
            self._json({"jsonrpc": "2.0", "id": msg["id"], "result": {
                "tools": [
                    {"name": "get_accounts",
                     "inputSchema": {"type": "object"}},
                    {"name": "get_transactions",
                     "inputSchema": {"type": "object"}},
                    {"name": "sse_tool", "inputSchema": {"type": "object"}},
                    {"name": "failing_tool",
                     "inputSchema": {"type": "object"}},
                ]}})
        elif method == "tools/call":
            name = msg["params"]["name"]
            args = msg["params"].get("arguments") or {}
            if name == "get_accounts":
                result = {"accounts": self.accounts}
            elif name == "get_transactions":
                cursor = args.get("cursor")
                if cursor:
                    payload = {"transactions": self.transactions[2:],
                               "next_cursor": None}
                else:
                    payload = {"transactions": self.transactions[:2],
                               "next_cursor": "c2"}
                result = payload
            elif name == "sse_tool":
                payload = {"jsonrpc": "2.0", "id": msg["id"], "result": {
                    "content": [{"type": "text",
                                 "text": json.dumps({"via": "sse"})}]}}
                body = (f"event: message\ndata: {json.dumps(payload)}\n\n"
                        ).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            elif name == "failing_tool":
                self._json({"jsonrpc": "2.0", "id": msg["id"], "result": {
                    "isError": True,
                    "content": [{"type": "text",
                                 "text": "quota exceeded"}]}})
                return
            else:
                self._json({"jsonrpc": "2.0", "id": msg["id"],
                            "error": {"code": -32601,
                                      "message": f"unknown {name}"}}, 200)
                return
            self._json({"jsonrpc": "2.0", "id": msg["id"], "result": {
                "content": [{"type": "text", "text": json.dumps(result)}]}})


class TruthifiMcpTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pf-tf-")
        self.tmp = Path(self._tmp.name)
        self._old_cfg = (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR,
                         config.ACCOUNTS_MAP_FILE, config.RULES_FILE)
        config.OUT_DIR = self.tmp / "out"
        config.STATE_DIR = self.tmp / "state"
        config.CONFIG_DIR = self.tmp / "config"
        config.CONFIG_DIR.mkdir(parents=True)
        config.ACCOUNTS_MAP_FILE = config.CONFIG_DIR / "accounts.json"
        config.RULES_FILE = config.CONFIG_DIR / "rules.json"

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), MockTruthifi)
        self._thread = threading.Thread(target=self.server.serve_forever,
                                        daemon=True)
        self._thread.start()
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self._old_env = os.environ.get("TRUTHIFI_BASE_URL")
        os.environ["TRUTHIFI_BASE_URL"] = base
        importlib.reload(tm)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        if self._old_env is None:
            os.environ.pop("TRUTHIFI_BASE_URL", None)
        else:
            os.environ["TRUTHIFI_BASE_URL"] = self._old_env
        importlib.reload(tm)
        (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR,
         config.ACCOUNTS_MAP_FILE, config.RULES_FILE) = self._old_cfg
        self._tmp.cleanup()

    # -- OAuth two-step flow ------------------------------------------------

    def test_login_two_step(self):
        url = tm.begin()
        q = parse.parse_qs(parse.urlparse(url).query)
        self.assertEqual(q["client_id"], ["mock-client"])
        self.assertEqual(q["code_challenge_method"], ["S256"])
        self.assertIn("code_challenge", q)
        self.assertIn("state", q)
        state = q["state"][0]

        cred = tm.finish("mock-code", state)
        self.assertEqual(cred["access_token"], "at-1")
        self.assertEqual(cred["refresh_token"], "rt-1")
        self.assertEqual(tm.access_token(), "at-1")

    def test_finish_rejects_state_mismatch(self):
        url = tm.begin()
        state = parse.parse_qs(parse.urlparse(url).query)["state"][0]
        with self.assertRaises(tm.TruthifiError):
            tm.finish("mock-code", state + "WRONG")

    def _login(self):
        url = tm.begin()
        state = parse.parse_qs(parse.urlparse(url).query)["state"][0]
        return tm.finish("mock-code", state)

    def test_refresh_near_expiry(self):
        self._login()
        cred = tm.load_cred()
        cred["expires_at"] = 0.0  # force the refresh path
        tm.save_cred(cred)
        self.assertEqual(tm.access_token(), "at-2")
        self.assertEqual(tm.load_cred()["access_token"], "at-2")

    # -- MCP transport ------------------------------------------------------

    def test_session_tools_and_call(self):
        self._login()
        session = tm.open_session()
        tools = session.tools_list()
        self.assertEqual([t["name"] for t in tools][:2],
                         ["get_accounts", "get_transactions"])
        data = session.call_tool("get_accounts")
        self.assertEqual(len(data["accounts"]), 2)
        page = session.call_tool("get_transactions")
        self.assertEqual(len(page["transactions"]), 2)
        self.assertEqual(page["next_cursor"], "c2")
        page2 = session.call_tool("get_transactions", {"cursor": "c2"})
        self.assertEqual(len(page2["transactions"]), 1)
        self.assertIsNone(page2["next_cursor"])

    def test_sse_response_parsing(self):
        self._login()
        session = tm.open_session()
        data = session.call_tool("sse_tool")
        self.assertEqual(data, {"via": "sse"})

    def test_tool_is_error_raises(self):
        self._login()
        session = tm.open_session()
        with self.assertRaises(tm.TruthifiError):
            session.call_tool("failing_tool")

    def test_not_logged_in_raises(self):
        with self.assertRaises(tm.TruthifiError):
            tm.access_token()


if __name__ == "__main__":
    unittest.main()
