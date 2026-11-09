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


if __name__ == "__main__":
    unittest.main()
