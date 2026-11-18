"""Web server contract tests: status/headers over a live socket.

The pure endpoints (/ static UI page, /healthz fixed payload) read no
stores, but the request logger writes out/server.log — so every class
here points the app's dirs at temp storage: the real data stores are
never touched (operating protocol, tier 3).
"""

import http.client
import threading
import unittest
from pathlib import Path
from http.server import ThreadingHTTPServer

from beangulp_plaid.web.server import Handler


class WebServerTests(unittest.TestCase):
    """Pure static/ping endpoints over a live socket.

    The endpoints themselves read no stores, but the request logger
    writes out/server.log — so even these tests point config.OUT_DIR at
    a temp dir: the app's real data stores are never touched
    (operating protocol, tier 3).
    """

    @classmethod
    def setUpClass(cls):
        import tempfile
        from beangulp_plaid import config
        cls._tmp = tempfile.TemporaryDirectory(prefix="pf-webpure-")
        cls._old_out = config.OUT_DIR
        config.OUT_DIR = Path(cls._tmp.name) / "out"
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever,
                                      daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        from beangulp_plaid import config
        config.OUT_DIR = cls._old_out
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls._tmp.cleanup()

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

    def test_index_has_the_year_over_year_trend_markers(self):
        """The YoY overlay ships in the served page, not just in ui.PAGE.

        The series name is what the legend and the tooltip key on, and
        the note element is where the coverage sentence lands; the
        deep-link hook is what makes a screenshot of one exact frame
        reproducible.
        """
        import beangulp_plaid.web.ui as ui
        self.assertIn("'Total (prior year)'", ui.PAGE)
        self.assertIn('id="trendYoyNote"', ui.PAGE)
        self.assertIn("URLSearchParams", ui.PAGE)
        status, headers, body = self._request("GET", "/?tab=spending&range=12")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "text/html; charset=utf-8")
        self.assertIn(b"Total (prior year)", body)
        self.assertIn(b"trendYoyNote", body)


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


class DashboardCreditCardTests(unittest.TestCase):
    """/dashboard's credit_cards contract, on an ISOLATED data store.

    Synthetic throughout (Rule 1): an invented bank, invented amounts,
    invented dates. One depository and one credit account, two credit
    balance snapshots on different days, one posted card payment and
    one card purchase — the minimum that exercises the direction, the
    dates, the days-since arithmetic and the payload shape together.
    """

    def setUp(self):
        import json as _json
        import tempfile
        from pathlib import Path
        from beangulp_plaid import config, pipeline, rawlog, state
        self.json = _json
        self._tmp = tempfile.TemporaryDirectory(prefix="pf-webcc-")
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
                "acc2": {"name": "TB Card", "type": "credit",
                         "subtype": "credit card", "mask": "2222",
                         "balance": "412.75", "currency": "USD"},
            },
        }
        state.save_state("sandbox", st)
        config.save_account_map({
            "acc1": "Assets:Bank:test:checking",
            "acc2": "Liabilities:CreditCard:test",
        })
        # the payment is a posted negative transfer on the liability
        # path; the purchase is a positive row (a review row unrulled)
        rawlog.append_batch("sandbox", "itemA", {
            "request_id": "r",
            "added": [
                {"transaction_id": "pay1", "date": "2026-11-02",
                 "name": "CARD PAYMENT", "amount": "-327.25",
                 "account_id": "acc2", "iso_currency_code": "USD"},
                {"transaction_id": "buy1", "date": "2026-11-05",
                 "name": "TEST STORE", "amount": "40.00",
                 "account_id": "acc2", "iso_currency_code": "USD"},
            ],
            "modified": [], "removed": [],
        }, endpoint="transactions/sync")
        rawlog.append_batch("sandbox", "itemA", {},
                            endpoint="accounts/get (balance snapshots)",
                            snapshots=[
                                {"record_type": "balance_snapshot",
                                 "snapshot_id": "s1", "account_id": "acc2",
                                 "balance": "740.00", "currency": "USD",
                                 "fetched_at": "2026-10-15T09:00:00Z"},
                                {"record_type": "balance_snapshot",
                                 "snapshot_id": "s2", "account_id": "acc2",
                                 "balance": "412.75", "currency": "USD",
                                 "fetched_at": "2026-11-14T09:00:00Z"},
                            ])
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

    def _get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", path)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp.status, raw

    def test_dashboard_credit_cards_field(self):
        status, raw = self._get("/dashboard?env=sandbox")
        self.assertEqual(status, 200)
        d = self.json.loads(raw)
        self.assertIn("credit_cards", d)
        self.assertEqual(len(d["credit_cards"]), 1)   # the card only
        e = d["credit_cards"][0]
        self.assertEqual(e["account_id"], "acc2")
        self.assertEqual(e["name"], "TB Card")
        self.assertEqual(e["institution"], "Test Bank")
        self.assertEqual(e["path"], "Liabilities:CreditCard:test")
        self.assertEqual(e["balance"], "412.75")
        self.assertEqual(e["as_of"], "2026-11-14")
        self.assertEqual(e["prev"], {"balance": "740.00",
                                     "as_of": "2026-10-15"})
        self.assertEqual(e["delta"], "-327.25")
        self.assertEqual(e["reading"], "paying_down")
        self.assertEqual(e["last_payment"], {"date": "2026-11-02",
                                             "days_since": 12})

    def test_dashboard_credit_cards_is_absent_when_no_credit_account(self):
        # the empty state is an empty list, not a missing field: the UI
        # hides the card rather than showing a placeholder
        from beangulp_plaid import config, pipeline, state
        st = state.load_state("sandbox")
        st["items"]["itemA"]["accounts"] = {
            k: v for k, v in st["items"]["itemA"]["accounts"].items()
            if v["type"] != "credit"}
        state.save_state("sandbox", st)
        config.save_account_map({"acc1": "Assets:Bank:test:checking"})
        pipeline.recompute("sandbox")
        status, raw = self._get("/dashboard?env=sandbox")
        self.assertEqual(status, 200)
        self.assertEqual(self.json.loads(raw)["credit_cards"], [])

    def test_served_page_has_the_credit_card_element(self):
        import beangulp_plaid.web.ui as ui
        self.assertIn('id="dashCredit"', ui.PAGE)
        self.assertIn("renderDashCredit", ui.PAGE)
        status, raw = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn(b'dashCredit', raw)


class CompletenessEndpointTests(unittest.TestCase):
    """GET /completeness contract on an ISOLATED synthetic store.

    One live item (two accounts) and one source=='csv' item whose
    statements attest the checking account and cover a statement-only
    account — the minimum that produces every cell status. The handler
    must be read-only: no Plaid calls (the fixture token would fail
    loudly), no state writes, no derived files.
    """

    def setUp(self):
        import json as _json
        import tempfile
        from pathlib import Path
        from beangulp_plaid import config, rawlog, state
        self.json = _json
        self._tmp = tempfile.TemporaryDirectory(prefix="pf-webcmp-")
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
                         "balance": "100.00", "currency": "USD"},
                "acc2": {"name": "TB Savings", "type": "depository",
                         "subtype": "savings", "mask": "2222",
                         "balance": "200.00", "currency": "USD"},
            },
        }
        st["items"]["itemCSV"] = {
            "access_token": None, "institution": "Old Broker",
            "linked": "csv-import", "cursor": None, "source": "csv",
            "accounts": {
                "stmtacc": {"name": "Old Statement Acct",
                            "type": "investment", "subtype": None,
                            "mask": None, "balance": None,
                            "currency": "USD"},
            },
        }
        state.save_state("sandbox", st)
        config.save_account_map({"acc1": "Assets:Bank:test:checking"})
        rawlog.append_batch("sandbox", "itemA", {
            "request_id": "r",
            "added": [
                {"transaction_id": "a1", "date": "2026-01-10",
                 "name": "PAYROLL", "amount": "-900.00",
                 "account_id": "acc1", "iso_currency_code": "USD"},
                {"transaction_id": "a2", "date": "2026-02-10",
                 "name": "PAYROLL", "amount": "-900.00",
                 "account_id": "acc1", "iso_currency_code": "USD"},
                {"transaction_id": "a3", "date": "2026-03-10",
                 "name": "PAYROLL", "amount": "-900.00",
                 "account_id": "acc1", "iso_currency_code": "USD"},
                {"transaction_id": "a4", "date": "2026-04-05",
                 "name": "PAYROLL", "amount": "-900.00",
                 "account_id": "acc1", "iso_currency_code": "USD"},
                {"transaction_id": "b1", "date": "2026-01-15",
                 "name": "TRANSFER IN", "amount": "-50.00",
                 "account_id": "acc2", "iso_currency_code": "USD"},
                {"transaction_id": "b2", "date": "2026-03-15",
                 "name": "TRANSFER IN", "amount": "-50.00",
                 "account_id": "acc2", "iso_currency_code": "USD"},
            ],
            "modified": [], "removed": [],
        }, endpoint="transactions/sync")
        rawlog.append_batch("sandbox", "itemCSV", {
            "request_id": "r",
            "added": [
                {"transaction_id": "c1", "date": "2026-01-20",
                 "name": "STATEMENT ROW", "amount": "10.00",
                 "account_id": "acc1", "iso_currency_code": "USD"},
                {"transaction_id": "c2", "date": "2026-02-20",
                 "name": "STATEMENT ROW", "amount": "10.00",
                 "account_id": "acc1", "iso_currency_code": "USD"},
                {"transaction_id": "c3", "date": "2026-03-20",
                 "name": "STATEMENT ROW", "amount": "10.00",
                 "account_id": "acc1", "iso_currency_code": "USD"},
                {"transaction_id": "d1", "date": "2026-01-05",
                 "name": "STATEMENT ROW", "amount": "10.00",
                 "account_id": "stmtacc", "iso_currency_code": "USD"},
                {"transaction_id": "d2", "date": "2026-03-25",
                 "name": "STATEMENT ROW", "amount": "10.00",
                 "account_id": "stmtacc", "iso_currency_code": "USD"},
            ],
            "modified": [], "removed": [],
        }, endpoint="transactions/sync")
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

    def _get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", path)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp.status, raw

    def test_completeness_payload_contract(self):
        status, raw = self._get("/completeness?env=sandbox")
        self.assertEqual(status, 200)
        d = self.json.loads(raw)
        for key in ("months", "current_month", "accounts", "goals",
                    "overall"):
            self.assertIn(key, d)
        self.assertEqual(d["months"], ["2026-01", "2026-02", "2026-03",
                                       "2026-04"])
        self.assertEqual(d["current_month"], "2026-04")
        by_id = {a["id"]: a for a in d["accounts"]}
        self.assertEqual(by_id["acc1"]["cells"]["2026-01"], "verified")
        self.assertEqual(by_id["acc1"]["cells"]["2026-04"], "current")
        self.assertEqual(by_id["acc2"]["cells"]["2026-02"], "gap")
        self.assertEqual(by_id["stmtacc"]["cells"]["2026-02"], "statement")
        self.assertIn("verified_through", d["overall"])
        self.assertIn("pct", d["overall"])

    def test_index_has_the_completeness_tab_marker(self):
        status, raw = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn(b'data-tab="completeness"', raw)
        self.assertIn(b'id="tab-completeness"', raw)


if __name__ == "__main__":
    unittest.main()
