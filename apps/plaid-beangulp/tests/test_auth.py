"""Optional single-user login: the Auth class, and the whole flow over a live socket (no real data touched)."""
import base64
import http.client
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib import parse

from beangulp_plaid.web import auth as authmod
from beangulp_plaid.web import server


class AuthUnitTests(unittest.TestCase):
    def setUp(self):
        self.now = 1_000_000.0
        self.a = authmod.Auth("chris", "correct horse", hours=1, clock=lambda: self.now)

    def test_credentials(self):
        self.assertTrue(self.a.check_credentials("chris", "correct horse"))
        self.assertFalse(self.a.check_credentials("chris", "wrong"))
        self.assertFalse(self.a.check_credentials("other", "correct horse"))

    def test_basic(self):
        good = "Basic " + base64.b64encode(b"chris:correct horse").decode()
        self.assertTrue(self.a.check_basic(good))
        self.assertFalse(self.a.check_basic("Basic " + base64.b64encode(b"chris:nope").decode()))
        self.assertFalse(self.a.check_basic("Basic !!!not-base64"))
        self.assertFalse(self.a.check_basic(""))

    def test_session_expiry_and_tamper(self):
        tok = self.a.new_session()
        self.assertTrue(self.a.check_session(tok))
        self.assertFalse(self.a.check_session(tok[:-1] + ("0" if tok[-1] != "0" else "1")))
        self.assertFalse(self.a.check_session("v1.9999999999.deadbeef"))
        self.now += 3601
        self.assertFalse(self.a.check_session(tok))

    def test_password_change_invalidates_sessions(self):
        tok = self.a.new_session()
        other = authmod.Auth("chris", "different", hours=1, clock=lambda: self.now)
        self.assertFalse(other.check_session(tok))

    def test_lockout_after_repeated_failures(self):
        for _ in range(authmod.FAIL_LIMIT):
            self.a.record_failure()
        self.assertGreater(self.a.locked_for(), 0)
        self.now += authmod.LOCKOUT_SECONDS + 1
        self.assertEqual(self.a.locked_for(), 0)

    def test_empty_password_refuses_to_start(self):
        with self.assertRaises(SystemExit):
            authmod.from_env({"BEANGULP_AUTH_USER": "chris", "BEANGULP_AUTH_PASSWORD": ""})

    def test_off_when_no_user(self):
        self.assertIsNone(authmod.from_env({}))

    def test_next_must_be_a_local_path(self):
        self.assertEqual(authmod.safe_next("/accounts?x=1"), "/accounts?x=1")
        for bad in ("//evil.example", "https://evil.example", "\\\\evil", ""):
            self.assertEqual(authmod.safe_next(bad), "/")

    def test_origin_check(self):
        self.assertTrue(authmod.origin_ok({"Host": "pf.example"}))
        self.assertTrue(authmod.origin_ok({"Host": "pf.example", "Origin": "https://pf.example"}))
        self.assertFalse(authmod.origin_ok({"Host": "pf.example", "Origin": "https://evil.example"}))
        self.assertFalse(authmod.origin_ok({"Host": "pf.example", "Origin": "null"}))


class LoginFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from beangulp_plaid import config
        cls._tmp = tempfile.TemporaryDirectory(prefix="pf-auth-")
        cls._old_out, cls._old_auth, cls._old_delay = config.OUT_DIR, server.AUTH, authmod.FAIL_DELAY
        config.OUT_DIR = Path(cls._tmp.name) / "out"
        authmod.FAIL_DELAY = 0
        server.AUTH = authmod.Auth("chris", "correct horse", hours=1)
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        from beangulp_plaid import config
        cls.httpd.shutdown()
        cls.httpd.server_close()
        config.OUT_DIR, server.AUTH, authmod.FAIL_DELAY = cls._old_out, cls._old_auth, cls._old_delay
        cls._tmp.cleanup()

    def setUp(self):
        server.AUTH.record_success()

    def req(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, body=body, headers={"Host": "pf.example", **(headers or {})})
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, data

    def login(self, user="chris", password="correct horse", nxt="/"):
        form = parse.urlencode({"user": user, "password": password, "next": nxt})
        return self.req("POST", "/login", {"Content-Type": "application/x-www-form-urlencoded",
                                           "Origin": "https://pf.example"}, form)

    def test_unauthenticated_browser_is_redirected_to_login(self):
        status, h, _ = self.req("GET", "/", {"Accept": "text/html"})
        self.assertEqual(status, 302)
        self.assertTrue(h["location"].startswith("/login?next="))

    def test_unauthenticated_api_gets_401_and_no_data(self):
        status, _, body = self.req("GET", "/status?env=sandbox", {"Accept": "application/json"})
        self.assertEqual(status, 401)
        self.assertNotIn(b"items", body)
        status, _, _ = self.req("POST", "/recompute", {"Content-Type": "application/json"}, "{}")
        self.assertEqual(status, 401)

    def test_healthz_stays_open(self):
        self.assertEqual(self.req("GET", "/healthz")[0], 200)

    def test_wrong_password_rejected(self):
        status, h, _ = self.login(password="nope")
        self.assertEqual(status, 401)
        self.assertNotIn("set-cookie", h)

    def test_login_sets_httponly_lax_cookie_and_it_works(self):
        status, h, _ = self.login(nxt="/accounts")
        self.assertEqual(status, 303)
        self.assertEqual(h["location"], "/accounts")
        cookie = h["set-cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        pair = cookie.split(";")[0]
        status, _, body = self.req("GET", "/", {"Cookie": pair, "Accept": "text/html"})
        self.assertEqual(status, 200)

    def test_open_redirect_is_not_followed(self):
        _, h, _ = self.login(nxt="https://evil.example/")
        self.assertEqual(h["location"], "/")

    def test_basic_auth_works_for_scripts(self):
        tok = "Basic " + base64.b64encode(b"chris:correct horse").decode()
        self.assertEqual(self.req("GET", "/", {"Authorization": tok})[0], 200)
        bad = "Basic " + base64.b64encode(b"chris:wrong").decode()
        self.assertEqual(self.req("GET", "/", {"Authorization": bad})[0], 401)

    def test_cross_site_post_with_cookie_is_refused(self):
        _, h, _ = self.login()
        pair = h["set-cookie"].split(";")[0]
        status, _, _ = self.req("POST", "/recompute", {"Cookie": pair, "Origin": "https://evil.example",
                                                       "Content-Type": "application/json"}, "{}")
        self.assertEqual(status, 403)

    def test_login_form_cross_site_refused(self):
        form = parse.urlencode({"user": "chris", "password": "correct horse"})
        status, _, _ = self.req("POST", "/login", {"Origin": "https://evil.example",
                                                    "Content-Type": "application/x-www-form-urlencoded"}, form)
        self.assertEqual(status, 403)

    def test_logout_clears_cookie(self):
        status, h, _ = self.req("GET", "/logout")
        self.assertEqual(status, 302)
        self.assertIn("Max-Age=0", h["set-cookie"])

    def test_lockout_after_failures(self):
        for _ in range(authmod.FAIL_LIMIT):
            self.login(password="nope")
        status, h, _ = self.login()  # even the right password is refused during the lockout
        self.assertEqual(status, 429)
        self.assertIn("retry-after", h)


if __name__ == "__main__":
    unittest.main()
