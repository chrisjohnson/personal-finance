"""Truthifi source sync against a mock MCP server (synthetic only).

The mock emulates the live server's behaviors that the sync relies on:
get_accounts with maxAvailableDateRange, and get_transactions returning
newest-first pages of 20 with no continuation cursor (date-chunk
pagination) plus a quota error after N calls.
"""

import importlib
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from beangulp_plaid import config
from beangulp_plaid import truthifi_mcp as tm
from beangulp_plaid import truthifi_source as tfs


def _mk_txs():
    """45 synthetic transactions: 20 retirement, 25 depository,
    spanning 2026-01-01 .. 2026-06-30 (oldest first here)."""
    txs = []
    day = 1
    # retirement: buys (10), deposits (5), sells (3), dividends (2)
    for i in range(10):
        txs.append({
            "quantity": 10 + i, "price": 100 + i,
            "amount": -(10 + i) * (100 + i),
            "date": f"2026-0{1 + i % 6}-{10 + i:02d}",
            "accountId": "acc-ret",
            "description": "Mock Index Fund",
            "security": {"securityId": f"sec-{i}",
                         "handle": {"symbol": "MOCK",
                                    "securityName": "Mock Index Fund"}},
            "transactionType": "buy",
            "budgetFlowType": "outflow",
        })
    for i in range(5):
        txs.append({
            "amount": 250.0, "date": f"2026-0{i + 1}-01",
            "accountId": "acc-ret", "description": "Payroll Deferral",
            "transactionType": "cash_deposit",
            "budgetFlowType": "inflow",
        })
    for i in range(3):
        txs.append({
            "quantity": 5, "price": 110, "amount": 550.0,
            "date": f"2026-0{i + 3}-20", "accountId": "acc-ret",
            "description": "Mock Index Fund",
            "security": {"securityId": "sec-s",
                         "handle": {"symbol": "MOCK",
                                    "securityName": "Mock Index Fund"}},
            "transactionType": "sell", "budgetFlowType": "inflow",
        })
    for i in range(2):
        txs.append({
            "amount": 12.5, "date": f"2026-0{i + 2}-15",
            "accountId": "acc-ret", "description": "Dividend",
            "transactionType": "dividend_payment",
            "budgetFlowType": "inflow",
        })
    # depository (HSA-like): 25 cash legs
    for i in range(25):
        m, d = (1 + i // 25, 1 + (i % 28))
        txs.append({
            "amount": 50.0 + i, "date": f"2026-{m:02d}-{min(d, 28):02d}",
            "accountId": "acc-bank", "description": "HSA Contribution",
            "transactionType": "cash_deposit",
            "budgetFlowType": "inflow",
        })
    return txs


ACCOUNTS = [
    {"accountId": "acc-ret", "providerName": "Mockbroker",
     "name": "Mock Retirement Plan", "type": "Retirement",
     "subType": "401k",
     "maxAvailableDateRange": {"from": "2026-01-01", "to": "2026-06-30"}},
    {"accountId": "acc-bank", "providerName": "Mockbroker",
     "name": "Mock HSA", "type": "Banking", "subType": "hsa",
     "maxAvailableDateRange": {"from": "2026-01-01", "to": "2026-06-30"}},
]


class MockMcp(BaseHTTPRequestHandler):
    ALL_TXS = _mk_txs()
    quota_calls = 100  # get_transactions calls allowed before a quota error
    tx_calls = 0  # get_transactions calls made (assert windowing)
    quota_on_accounts = False  # emulate monthly-credit exhaustion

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
            self._json({"access_token": "at-1", "refresh_token": "rt-1",
                        "expires_in": 3600, "token_type": "bearer"})
        elif self.path == "/mcp":
            self._mcp(raw)
        else:
            self._json({"error": "not found"}, 404)

    def _mcp(self, raw: bytes):
        msg = json.loads(raw)
        method = msg.get("method")
        if "id" not in msg:
            self.send_response(202)
            self.end_headers()
            return
        if method == "initialize":
            self._json({"jsonrpc": "2.0", "id": msg["id"], "result": {
                "protocolVersion": "2025-03-26", "capabilities": {},
                "serverInfo": {"name": "mock", "version": "0"}}},
                headers={"Mcp-Session-Id": "sess-1"})
        elif method == "tools/list":
            self._json({"jsonrpc": "2.0", "id": msg["id"],
                        "result": {"tools": []}})
        elif method == "tools/call":
            name = msg["params"]["name"]
            args = msg["params"].get("arguments") or {}
            if name == "get_accounts":
                if MockMcp.quota_on_accounts:
                    self._json({"jsonrpc": "2.0", "id": msg["id"],
                                "result": {"isError": True,
                                           "content": [{"type": "text",
                                                        "text":
                                                        "monthly credit "
                                                        "quota "
                                                        "exhausted"}]}})
                    return
                self._json({"jsonrpc": "2.0", "id": msg["id"], "result": {
                    "content": [{"type": "text",
                                 "text": json.dumps(ACCOUNTS)}]}})
            elif name == "get_balance_history":
                MockMcp.quota_calls -= 1
                if MockMcp.quota_calls < 0:
                    self._json({"jsonrpc": "2.0", "id": msg["id"],
                                "result": {"isError": True,
                                           "content": [{"type": "text",
                                                        "text":
                                                        "daily credit "
                                                        "quota "
                                                        "exceeded"}]}})
                    return
                self._json({"jsonrpc": "2.0", "id": msg["id"], "result": {
                    "content": [{"type": "text", "text": json.dumps([
                        {"accountId": "acc-ret",
                         "initialBalance": 100.0, "endingBalance": 12345.67},
                        {"accountId": "acc-bank",
                         "initialBalance": 50.0, "endingBalance": 987.65},
                    ])}]}})
            elif name == "get_transactions":
                MockMcp.tx_calls += 1
                MockMcp.quota_calls -= 1
                if MockMcp.quota_calls < 0:
                    self._json({"jsonrpc": "2.0", "id": msg["id"],
                                "result": {"isError": True,
                                           "content": [{"type": "text",
                                                        "text":
                                                        "daily credit "
                                                        "quota "
                                                        "exceeded"}]}})
                    return
                dr = args.get("dateRange") or {}
                lo, hi = dr.get("from", "1970-01-01"), dr.get("to", "9999-12-31")
                page = [t for t in self.ALL_TXS
                        if lo <= t["date"] <= hi]
                page.sort(key=lambda t: t["date"], reverse=True)
                self._json({"jsonrpc": "2.0", "id": msg["id"], "result": {
                    "content": [{"type": "text",
                                 "text": json.dumps(page[:20])}]}})
            else:
                self._json({"jsonrpc": "2.0", "id": msg["id"],
                            "error": {"code": -32601,
                                      "message": f"unknown {name}"}})


class TruthifiSourceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pf-tfs-")
        self.tmp = Path(self._tmp.name)
        self._old_cfg = (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR,
                         config.ACCOUNTS_MAP_FILE, config.RULES_FILE)
        config.OUT_DIR = self.tmp / "out"
        config.STATE_DIR = self.tmp / "state"
        config.CONFIG_DIR = self.tmp / "config"
        config.CONFIG_DIR.mkdir(parents=True)
        config.ACCOUNTS_MAP_FILE = config.CONFIG_DIR / "accounts.json"
        config.RULES_FILE = config.CONFIG_DIR / "rules.json"
        config.save_account_map({
            "acc-ret": "Assets:Retirement:Mockbroker:401k",
            "acc-bank": "Assets:Bank:Mockbroker:HSA",
        })

        MockMcp.quota_calls = 100
        MockMcp.tx_calls = 0
        MockMcp.ALL_TXS = _mk_txs()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), MockMcp)
        threading.Thread(target=self.server.serve_forever,
                         daemon=True).start()
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self._old_env = os.environ.get("TRUTHIFI_BASE_URL")
        os.environ["TRUTHIFI_BASE_URL"] = base
        importlib.reload(tm)
        importlib.reload(tfs)
        url = tm.begin()
        state = __import__("urllib.parse", fromlist=["parse_qs"]).parse_qs(
            __import__("urllib.parse", fromlist=["urlparse"])
            .urlparse(url).query)["state"][0]
        tm.finish("mock-code", state)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        if self._old_env is None:
            os.environ.pop("TRUTHIFI_BASE_URL", None)
        else:
            os.environ["TRUTHIFI_BASE_URL"] = self._old_env
        importlib.reload(tfs)
        importlib.reload(tm)
        (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR,
         config.ACCOUNTS_MAP_FILE, config.RULES_FILE) = self._old_cfg
        self._tmp.cleanup()

    def test_quota_exhausted_is_a_clean_noop(self):
        # the monthly allowance is spent before the first fetch: the
        # sync must report, not raise, and must touch nothing
        MockMcp.quota_on_accounts = True
        r = tfs.sync("sandbox")
        self.assertTrue(r["quota_exhausted"])
        self.assertEqual(r["rows_fetched"], 0)
        self.assertFalse(r["changed"])
        self.assertIsNone(r["hash"])
        MockMcp.quota_on_accounts = False

    def test_sync_full_history(self):
        r = tfs.sync("sandbox")
        self.assertEqual(r["accounts"], 2)
        self.assertEqual(r["rows_fetched"], 45)
        self.assertEqual(r["depository"], 25)
        self.assertEqual(r["investment"], 20)
        self.assertFalse(r["stopped_early"])
        # positions booked from the buys
        led = (config.OUT_DIR / "derived" / "sandbox" / "ledger.bean")
        text = led.read_text()
        self.assertIn("Assets:Retirement:Mockbroker:401k", text)
        self.assertIn("10 MOCK @ 100 USD", text)

    def test_sync_idempotent(self):
        r1 = tfs.sync("sandbox")
        r2 = tfs.sync("sandbox")
        self.assertEqual(r1["hash"], r2["hash"])
        self.assertFalse(r2["changed"])

    def test_unknown_type_fails_loud(self):
        bad = dict(MockMcp.ALL_TXS[0])
        bad["transactionType"] = "mystery_type"
        MockMcp.ALL_TXS = MockMcp.ALL_TXS + [bad]
        with self.assertRaises(tm.TruthifiError):
            tfs.sync("sandbox")

    def test_quota_stop_resumes_below_floor(self):
        MockMcp.quota_calls = 1  # first page only
        r1 = tfs.sync("sandbox")
        self.assertTrue(r1["stopped_early"])
        self.assertEqual(r1["rows_fetched"], 20)
        self.assertFalse(r1["history_complete"])
        # the continuation must not re-read the loaded top page:
        # 25 remaining rows = 2 chunks, not the full 3-chunk walk
        MockMcp.quota_calls = 100
        MockMcp.tx_calls = 0
        r2 = tfs.sync("sandbox")
        self.assertFalse(r2["stopped_early"])
        self.assertEqual(MockMcp.tx_calls, 2)
        self.assertTrue(r2["history_complete"])
        # converges to the full-history ledger
        full = tfs.sync("sandbox")
        self.assertEqual(r2["hash"], full["hash"])

    def test_ongoing_window_after_history_loaded(self):
        r1 = tfs.sync("sandbox")
        self.assertTrue(r1["history_complete"])
        full_hash = r1["hash"]
        # a new transaction lands inside the recent window
        new_tx = {
            "amount": 75.0, "date": "2026-06-29", "accountId": "acc-bank",
            "description": "Late HSA Contribution",
            "transactionType": "cash_deposit",
            "budgetFlowType": "inflow",
        }
        MockMcp.ALL_TXS = MockMcp.ALL_TXS + [new_tx]
        MockMcp.tx_calls = 0
        r2 = tfs.sync("sandbox")
        # steady state costs one page, not the full-history walk
        self.assertEqual(MockMcp.tx_calls, 1)
        self.assertTrue(r2["changed"])
        self.assertNotEqual(r2["hash"], full_hash)

    def test_window_excludes_floor_date(self):
        # regression: an inclusive upper bound re-read the boundary date
        # forever — the live backfill pinned its floor at 2025-11-10 for
        # days because the API kept returning the two boundary rows,
        # which deduped to no-ops and never advanced the floor
        lo, hi = tfs._window("2025-08-01", "2026-11-14", "2025-11-10")
        self.assertEqual(lo, "2025-08-01")
        self.assertEqual(hi, "2025-11-09")
        # floor one day above the bottom: the window collapses to the
        # bottom day, not an inverted range
        lo, hi = tfs._window("2025-08-01", "2026-11-14", "2025-08-02")
        self.assertEqual((lo, hi), ("2025-08-01", "2025-08-01"))
        # floor at the bottom: history complete, recent window only
        lo, hi = tfs._window("2025-08-01", "2026-11-14", "2025-08-01")
        self.assertGreater(hi, "2025-08-01")
        self.assertLessEqual(lo, hi)

    def test_balance_snapshots_feed_openings(self):
        r = tfs.sync("sandbox", with_balances=True)
        self.assertEqual(r["balances"], 2)
        # the snapshot reconciles the mapped accounts: the derived
        # opening makes each account's ledger total equal the reported
        # balance
        openings = {o["path"]: o for o in
                    (r.get("openings") or [])}
        self.assertIn("Assets:Retirement:Mockbroker:401k", openings)
        self.assertEqual(openings["Assets:Retirement:Mockbroker:401k"]
                         ["reported"], "12345.67")

    def test_balance_fetch_quota_failure_is_graceful(self):
        # spend the quota on transactions, then the balance call fails:
        # the sync must still succeed, just without snapshots
        MockMcp.quota_calls = 3  # 3 transaction pages exhaust it
        r = tfs.sync("sandbox", with_balances=True)
        self.assertEqual(r["balances"], 0)
        self.assertEqual(r["rows_fetched"], 45)
        self.assertFalse(r["stopped_early"])

    def test_sign_normalization(self):
        tfs.sync("sandbox")
        from beangulp_plaid import rawlog
        rows, inv, _s, _sec, _o, _r, _sb = rawlog._fold("sandbox")
        inv_by_desc = {}
        for r in inv.values():
            inv_by_desc.setdefault(r["name"], []).append(r)
        # sell (inflow) -> negative canonical amount
        sells = [r for r in inv_by_desc.get("Mock Index Fund", [])
                 if r.get("subtype") == "sell"]
        self.assertTrue(sells)
        self.assertTrue(all(float(r["amount"]) < 0 for r in sells))
        # buy (outflow) -> positive
        buys = [r for r in inv_by_desc.get("Mock Index Fund", [])
                if r.get("subtype") == "buy"]
        self.assertTrue(all(float(r["amount"]) > 0 for r in buys))
        # depository deposit (inflow) -> negative
        deps = [r for r in rows.values()
                if r.get("name") == "HSA Contribution"]
        self.assertTrue(all(float(r["amount"]) < 0 for r in deps))


if __name__ == "__main__":
    unittest.main()
