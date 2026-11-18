"""Web endpoints for the Import tab over a live socket: /sources, the CSV
wizard (/import/preview, /import/mapping, /import), the fetch-only contract
(/fetch/artifact), and /orders. All against throwaway stores — the real
data directories are never touched (operating protocol, tier 3)."""

import http.client
import importlib.util
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from beangulp_plaid import config
from beangulp_plaid.web.server import Handler

SOURCES = {
    "version": 1,
    "sources": [
        {
            "id": "community-bank",
            "name": "Example Community Bank",
            "role": "bank",
            "access": "csv",
            "accounts": {
                "checking": {"name": "Everyday Checking",
                             "type": "depository",
                             "path": "Assets:Bank:Example-Community-Bank:Checking"},
            },
        },
        {
            "id": "grocer",
            "name": "Example Grocer",
            "role": "grocer",
            "access": "fetch",
            "accounts": {},
        },
        {
            "id": "national-bank",
            "name": "Example National Bank",
            "role": "bank",
            "access": "plaid",
            "accounts": {
                "checking": {"name": "Everyday Checking",
                             "type": "depository",
                             "path": "Assets:Bank:Example-National-Bank:Checking"},
            },
        },
    ],
}

CSV = b"Date,Description,Amount\n11/01/2026,Test Groceries,12.34\n11/03/2026,Test Cafe,-4.50\n"

KROGER = json.dumps({
    "data": {"postOrderSearch": {"data": [
        {"createdDateTime": {"value": "2026-11-02T13:04:05"},
         "total": "USD 16.98",
         "receiptKey": "111~222~20261102~333~4444"}]}}
}).encode()

BOUNDARY = "----pfwebboundary"


def _multipart(parts: list[tuple[str, str | None, bytes]]) -> tuple[str, bytes]:
    out = []
    for name, filename, data in parts:
        out.append(f"--{BOUNDARY}".encode())
        disp = f'form-data; name="{name}"'
        if filename is not None:
            disp += f'; filename="{filename}"'
        out.append(f"Content-Disposition: {disp}\r\n\r\n".encode() + data + b"\r\n")
    out.append(f"--{BOUNDARY}--\r\n".encode())
    return f"multipart/form-data; boundary={BOUNDARY}", b"".join(out)


class WebImportTests(unittest.TestCase):
    # Per-test stores: the endpoints under test WRITE (raw log, mappings),
    # so each test gets a fresh temp dir and its own server — the order
    # in which the tests run must not matter.

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pf-webimp-")
        tmp = Path(self._tmp.name)
        self._old = (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR,
                     config.ACCOUNTS_MAP_FILE, config.RULES_FILE)
        config.OUT_DIR = tmp / "out"
        config.STATE_DIR = tmp / "state"
        config.CONFIG_DIR = tmp / "config"
        config.ACCOUNTS_MAP_FILE = config.CONFIG_DIR / "accounts.json"
        config.RULES_FILE = config.CONFIG_DIR / "rules.json"
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        (config.CONFIG_DIR / "sources.json").write_text(json.dumps(SOURCES))
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR,
         config.ACCOUNTS_MAP_FILE, config.RULES_FILE) = self._old
        self.httpd.shutdown()
        self.httpd.server_close()
        self._tmp.cleanup()

    def _request(self, method, path, body=None, ctype="application/json"):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Content-Type": ctype} if body is not None else {}
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        conn.close()
        return resp.status, json.loads(data) if data else {}

    def test_sources_lists_registry_with_stats(self):
        status, d = self._request("GET", "/sources?env=sandbox")
        self.assertEqual(status, 200)
        self.assertTrue(d["configured"])
        ids = [s["id"] for s in d["sources"]]
        self.assertEqual(ids, ["community-bank", "grocer", "national-bank"])
        cu = d["sources"][0]
        self.assertEqual(cu["item"], "csv-community-bank")
        self.assertEqual(cu["stats"], {"batches": 0, "rows": 0, "last": None})
        self.assertGreater(len(cu["guide"]), 0)
        self.assertFalse(cu["mapping"]["checking"])

    def test_csv_wizard_full_flow(self):
        # 1. preview: no mapping yet, the shape is suggested
        ctype, body = _multipart([("env", None, b"sandbox"),
                                  ("source", None, b"community-bank"),
                                  ("account", None, b"checking"),
                                  ("file", "export.csv", CSV)])
        status, d = self._request("POST", "/import/preview", body, ctype)
        self.assertEqual(status, 200, d)
        self.assertFalse(d["mapping_exists"])
        self.assertEqual(d["preview"]["headers"], ["Date", "Description", "Amount"])
        sug = d["preview"]["suggested"]
        self.assertEqual(sug["columns"]["date"], "Date")
        self.assertEqual(sug["columns"]["description"], "Description")
        self.assertEqual(sug["columns"]["amount"], "Amount")
        self.assertIn("type_constant", sug)  # the file has no type column

        # 2. confirm the mapping
        status, d = self._request("POST", "/import/mapping", json.dumps({
            "env": "sandbox", "source": "community-bank",
            "account": "checking",
            "mapping": sug,
        }).encode())
        self.assertEqual(status, 200, d)
        self.assertTrue(d["ok"])

        # 3. import the file (with a reported balance)
        ctype, body = _multipart([("env", None, b"sandbox"),
                                  ("source", None, b"community-bank"),
                                  ("account", None, b"checking"),
                                  ("balance", None, b"1000.00"),
                                  ("file", "export.csv", CSV)])
        status, d = self._request("POST", "/import", body, ctype)
        self.assertEqual(status, 200, d)
        self.assertEqual(d["rows"], 2)
        self.assertEqual(d["recompute"]["rows"], 2)
        self.assertTrue(d["recompute"]["changed"])

        # 4. the raw log holds the rows + the balance snapshot
        from beangulp_plaid import rawlog
        rows = rawlog.replay("sandbox")
        self.assertEqual(len(rows), 2)
        snaps = rawlog.replay_snapshots("sandbox")
        self.assertEqual(str(snaps["checking"]["balance"]), "1000.00")

        # 5. /sources now shows the stats and the saved mapping
        status, d = self._request("GET", "/sources?env=sandbox")
        cu = d["sources"][0]
        self.assertTrue(cu["mapping"]["checking"])
        self.assertEqual(cu["stats"]["rows"], 3)  # 2 rows + 1 snapshot

    def test_import_without_mapping_is_a_loud_400(self):
        ctype, body = _multipart([("env", None, b"sandbox"),
                                  ("source", None, b"community-bank"),
                                  ("account", None, b"checking"),
                                  ("file", "x.csv", b"Date\n11/01/2026\n")])
        status, d = self._request("POST", "/import", body, ctype)
        self.assertEqual(status, 400)
        self.assertIn("mapping", d["error"])

    def test_fetch_artifact_and_orders(self):
        ctype, body = _multipart([("env", None, b"sandbox"),
                                  ("source", None, b"grocer"),
                                  ("kind", None, b"kroger-receipts"),
                                  ("files", "receipts.json", KROGER)])
        status, d = self._request("POST", "/fetch/artifact", body, ctype)
        self.assertEqual(status, 200, d)
        self.assertEqual(d["artifacts"], 1)
        self.assertEqual(d["receipts"], 1)
        self.assertEqual(d["orders"], 0)

        status, d = self._request("GET", "/orders?env=sandbox")
        self.assertEqual(status, 200)
        self.assertEqual(len(d["receipts"]), 1)
        rc = d["receipts"][0]
        self.assertEqual(rc["receipt_id"], "111~222~20261102~333~4444")
        self.assertEqual(rc["total"], "16.98")

    def test_fetch_artifact_unknown_source(self):
        ctype, body = _multipart([("env", None, b"sandbox"),
                                  ("source", None, b"nope"),
                                  ("kind", None, b"raw"),
                                  ("files", "x", b"x")])
        status, d = self._request("POST", "/fetch/artifact", body, ctype)
        self.assertEqual(status, 400)

    def test_malformed_multipart_is_400(self):
        status, d = self._request("POST", "/import", b"not multipart at all",
                                   "multipart/form-data; boundary=zz")
        self.assertEqual(status, 400)

    @unittest.skipUnless(importlib.util.find_spec("pdfplumber"),
                         "pdfplumber not installed")
    def test_statement_pdf_full_flow(self):
        from test_statements import ALLY_LAYOUT, ally_statement
        pdf = ally_statement()

        # 1. preview: a bank table, no layout on file yet
        ctype, body = _multipart([("env", None, b"sandbox"),
                                  ("source", None, b"national-bank"),
                                  ("account", None, b"checking"),
                                  ("file", "stmt-2023-03.pdf", pdf)])
        status, d = self._request("POST", "/import/preview", body, ctype)
        self.assertEqual(status, 200, d)
        self.assertFalse(d["layout_exists"])
        self.assertEqual(d["preview"]["kind"], "bank-table")
        self.assertTrue(d["preview"]["needs_layout"])
        self.assertIn("Date", d["preview"]["header_words"])

        # 2. save the (confirmed) layout
        status, d = self._request("POST", "/import/statement/layout",
                                  json.dumps({"env": "sandbox",
                                              "source": "national-bank",
                                              "account": "checking",
                                              "layout": ALLY_LAYOUT}).encode())
        self.assertEqual(status, 200, d)
        self.assertTrue(d["ok"])

        # 3. preview again: the table parses against the saved layout
        ctype, body = _multipart([("env", None, b"sandbox"),
                                  ("source", None, b"national-bank"),
                                  ("account", None, b"checking"),
                                  ("file", "stmt-2023-03.pdf", pdf)])
        status, d = self._request("POST", "/import/preview", body, ctype)
        self.assertEqual(status, 200, d)
        self.assertTrue(d["layout_exists"])
        self.assertFalse(d["preview"]["needs_layout"])
        self.assertEqual(d["preview"]["transactions"], 3)
        self.assertEqual(d["preview"]["closing"], "2887.16")

        # 4. import
        ctype, body = _multipart([("env", None, b"sandbox"),
                                  ("source", None, b"national-bank"),
                                  ("account", None, b"checking"),
                                  ("file", "stmt-2023-03.pdf", pdf)])
        status, d = self._request("POST", "/import", body, ctype)
        self.assertEqual(status, 200, d)
        self.assertEqual(d["transactions"], 3)
        self.assertEqual(d["balances"], 1)
        self.assertEqual(d["period_end"], "2023-03-31")

        # 5. the raw log holds the rows + the statement balance
        from beangulp_plaid import rawlog
        rows = rawlog.replay("sandbox")
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(t.startswith("stmt-") for t in rows))
        bal = rawlog.replay_statement_balances("sandbox")
        self.assertEqual(bal[("checking", "2023-03-31")]["balance"],
                         "2887.16")

        # 6. /sources now shows the layout and the statement stats
        status, d = self._request("GET", "/sources?env=sandbox")
        nb = [s for s in d["sources"] if s["id"] == "national-bank"][0]
        self.assertTrue(nb["layouts"]["checking"])
        self.assertGreater(nb["statement_stats"]["rows"], 0)
        self.assertGreater(len(nb["statement_guide"]), 0)

    @unittest.skipUnless(importlib.util.find_spec("pdfplumber"),
                         "pdfplumber not installed")
    def test_statement_pdf_invalid_layout_is_400(self):
        status, d = self._request("POST", "/import/statement/layout",
                                  json.dumps({"env": "sandbox",
                                              "source": "national-bank",
                                              "account": "checking",
                                              "layout": {"format": "nope"}})
                                  .encode())
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
