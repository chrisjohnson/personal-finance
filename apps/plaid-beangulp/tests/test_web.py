"""Web server contract tests: status/headers over a live socket.

Only exercises endpoints that are pure (no config/state reads), so no
isolation is needed: / (static UI page) and /healthz (fixed payload).
"""

import http.client
import threading
import unittest
from http.server import ThreadingHTTPServer

from beangulp_plaid.web.server import Handler


class WebServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever,
                                      daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def _request(self, method, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path)
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        return resp.status, dict((k.lower(), v)
                                 for k, v in resp.getheaders()), body

    def test_get_index(self):
        status, headers, body = self._request("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "text/html; charset=utf-8")
        self.assertEqual(headers["content-length"], str(len(body)))
        self.assertTrue(body.startswith(b"<!doctype html>"))

    def test_head_index_matches_get_minus_body(self):
        g_status, g_headers, g_body = self._request("GET", "/")
        h_status, h_headers, h_body = self._request("HEAD", "/")
        self.assertEqual(h_status, g_status)
        # HEAD carries the GET Content-Length, an empty body.
        self.assertEqual(h_headers["content-length"], g_headers["content-length"])
        self.assertEqual(h_headers["content-length"], str(len(g_body)))
        self.assertEqual(h_body, b"")

    def test_head_healthz(self):
        status, headers, body = self._request("HEAD", "/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "application/json")
        self.assertGreater(int(headers["content-length"]), 0)
        self.assertEqual(body, b"")

    def test_head_unknown_path_404(self):
        status, headers, body = self._request("HEAD", "/no-such-thing")
        self.assertEqual(status, 404)
        self.assertEqual(body, b"")


class TransferEndpointsTests(unittest.TestCase):
    """/transfers/* contract tests against an ISOLATED data store.

    These endpoints write config/pairs.json and recompute, so (unlike
    the pure tests above) they need their own temp config/state/out —
    the app's real data stores are never touched (operating protocol,
    tier 3).
    """

    def setUp(self):
        import json as _json
        import tempfile
        from pathlib import Path
        from beangulp_plaid import config, pipeline, rawlog, state
        self.json = _json
        self._tmp = tempfile.TemporaryDirectory(prefix="pf-webx-")
        tmp = Path(self._tmp.name)
        self._old = (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR,
                     config.ACCOUNTS_MAP_FILE, config.RULES_FILE,
                     config.PAIRS_FILE)
        config.OUT_DIR = tmp / "out"
        config.STATE_DIR = tmp / "state"
        config.CONFIG_DIR = tmp / "config"
        config.ACCOUNTS_MAP_FILE = config.CONFIG_DIR / "accounts.json"
        config.RULES_FILE = config.CONFIG_DIR / "rules.json"
        config.PAIRS_FILE = config.CONFIG_DIR / "pairs.json"
        st = state._empty("sandbox")
        st["items"]["itemA"] = {
            "access_token": "t", "institution": "Test Bank",
            "accounts": {
                "acc1": {"name": "TB Checking", "type": "depository",
                         "subtype": "checking", "mask": "1111",
                         "balance": "1000.00", "currency": "USD"},
                "acc2": {"name": "TB Savings", "type": "depository",
                         "subtype": "savings", "mask": "2222",
                         "balance": "2000.00", "currency": "USD"},
            },
        }
        state.save_state("sandbox", st)
        config.save_account_map({
            "acc1": "Assets:Bank:test:checking",
            "acc2": "Assets:Bank:test:savings",
        })
        rawlog.append_batch("sandbox", "itemA", {
            "request_id": "r",
            "added": [
                {"transaction_id": "t1", "date": "2026-11-01",
                 "name": "FUNDS TRANSFER DB", "amount": "500.00",
                 "account_id": "acc1", "iso_currency_code": "USD"},
                {"transaction_id": "t2", "date": "2026-11-05",
                 "name": "FUNDS TRANSFER CR", "amount": "-500.00",
                 "account_id": "acc2", "iso_currency_code": "USD"},
                {"transaction_id": "t3", "date": "2026-11-02",
                 "name": "FUNDS TRANSFER DB", "amount": "400.00",
                 "account_id": "acc1", "iso_currency_code": "USD"},
                {"transaction_id": "t4", "date": "2026-11-02",
                 "name": "FUNDS TRANSFER CR", "amount": "-300.00",
                 "account_id": "acc2", "iso_currency_code": "USD"},
            ],
            "modified": [], "removed": [],
        }, endpoint="transactions/sync")
        pipeline.recompute("sandbox")
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        from beangulp_plaid import config
        (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR,
         config.ACCOUNTS_MAP_FILE, config.RULES_FILE,
         config.PAIRS_FILE) = self._old
        self.httpd.shutdown()
        self.httpd.server_close()
        self._tmp.cleanup()

    def _request(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        payload = self.json.dumps(body).encode() if body is not None else None
        conn.request(method, path, body=payload,
                     headers={"Content-Type": "application/json"}
                            if payload else {})
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp.status, (self.json.loads(raw) if raw else {})

    def test_unpaired_listed(self):
        status, d = self._request("GET", "/transfers?env=sandbox")
        self.assertEqual(status, 200)
        self.assertEqual(sorted(l["id"] for l in d["unpaired"]),
                         ["t1", "t2", "t3", "t4"])
        self.assertEqual(d["one_sided"], [])

    def test_pair_success_writes_config_and_recomputes(self):
        status, d = self._request("POST", "/transfers/pair",
                                  {"env": "sandbox", "a": "t1", "b": "t2"})
        self.assertEqual(status, 200)
        self.assertTrue(d["ok"])
        self.assertEqual(d["transfers_unpaired"], 2)  # t3, t4 left
        from beangulp_plaid import config
        pcfg = config.load_pairs()
        self.assertIn(["t1", "t2"], pcfg["manual_pairs"])

    def test_pair_rejects_unknown_id(self):
        status, d = self._request("POST", "/transfers/pair",
                                  {"env": "sandbox", "a": "t1", "b": "nope"})
        self.assertEqual(status, 400)

    def test_pair_rejects_imbalanced_legs(self):
        status, d = self._request("POST", "/transfers/pair",
                                  {"env": "sandbox", "a": "t1", "b": "t4"})
        self.assertEqual(status, 400)
        self.assertIn("balance", d["error"])

    def test_pair_rejects_same_direction(self):
        status, d = self._request("POST", "/transfers/pair",
                                  {"env": "sandbox", "a": "t1", "b": "t3"})
        self.assertEqual(status, 400)

    def test_onesided_then_unmark_roundtrip(self):
        status, d = self._request("POST", "/transfers/onesided",
                                  {"env": "sandbox", "id": "t3"})
        self.assertEqual(status, 200)
        self.assertEqual(d["transfers_unpaired"], 3)
        self.assertEqual(d["transfers_one_sided"], 1)
        status, d = self._request("POST", "/transfers/unmark",
                                  {"env": "sandbox", "id": "t3"})
        self.assertEqual(status, 200)
        self.assertEqual(d["transfers_unpaired"], 4)
        self.assertEqual(d["transfers_one_sided"], 0)
        # unmarking an unmarked id 404s
        status, d = self._request("POST", "/transfers/unmark",
                                  {"env": "sandbox", "id": "t3"})
        self.assertEqual(status, 404)

    def test_unpair_removes_manual_pair(self):
        self._request("POST", "/transfers/pair",
                      {"env": "sandbox", "a": "t1", "b": "t2"})
        status, d = self._request("POST", "/transfers/unpair",
                                  {"env": "sandbox", "a": "t2", "b": "t1"})
        self.assertEqual(status, 200)
        self.assertEqual(d["transfers_unpaired"], 4)
        status, d = self._request("POST", "/transfers/unpair",
                                  {"env": "sandbox", "a": "t1", "b": "t2"})
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
