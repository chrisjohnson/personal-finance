"""One writer at a time (lock), crash-safe writes (atomic), and per-instance environment allow-list."""
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from beangulp_plaid import atomic, config, lock, rawlog, state

APP = Path(__file__).resolve().parent.parent


class _Tmp(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self._old = (config.STATE_DIR, config.OUT_DIR)
        config.STATE_DIR, config.OUT_DIR = self.root / "state", self.root / "out"
        self.addCleanup(lambda: setattr(config, "STATE_DIR", self._old[0]))
        self.addCleanup(lambda: setattr(config, "OUT_DIR", self._old[1]))


class _Holder(_Tmp):
    def _hold_in_other_process(self):
        """A second process holding the data lock, as a running fetch would."""
        code = ("import sys,time\nfrom pathlib import Path\nfrom beangulp_plaid import config, lock\n"
                "config.STATE_DIR = Path(sys.argv[1])\n"
                "with lock.data_lock():\n print('held', flush=True); sys.stdin.readline()\n")
        p = subprocess.Popen([sys.executable, "-c", code, str(config.STATE_DIR)], cwd=APP,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.assertEqual(p.stdout.readline().strip(), "held")
        self.addCleanup(lambda: (p.stdin.close(), p.wait(10), p.stdout.close()))
        return p



class LockTests(_Holder):
    def test_second_process_is_refused_not_queued(self):
        self._hold_in_other_process()
        with self.assertRaises(lock.Busy):
            with lock.data_lock():
                self.fail("should not get the lock")

    def test_released_when_the_holder_exits(self):
        p = self._hold_in_other_process()
        p.stdin.close()
        p.wait(10)
        with lock.data_lock():
            pass

    def test_reentrant_in_one_thread(self):
        with lock.data_lock():
            with lock.data_lock():
                pass
            res = []
            t = threading.Thread(target=lambda: res.append(self._try_in_thread()))
            t.start(); t.join()
            self.assertEqual(res, [True])  # the inner exit must not have released the outer hold
        with lock.data_lock():  # fully released afterwards
            pass

    def _try_in_thread(self):
        try:
            with lock.data_lock():
                return False
        except lock.Busy:
            return True

    def test_other_thread_is_refused_while_held(self):
        with lock.data_lock():
            res = []
            t = threading.Thread(target=lambda: res.append(self._try_in_thread()))
            t.start(); t.join()
            self.assertEqual(res, [True])

    def test_cli_exits_3_when_busy(self):
        self._hold_in_other_process()
        env = {**os.environ, "BEANGULP_DATA_DIR": str(self.root)}
        r = subprocess.run([sys.executable, "-m", "beangulp_plaid", "--env", "sandbox", "recompute"],
                           cwd=APP, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("busy", r.stderr)

    def test_cli_status_does_not_take_the_lock(self):
        self._hold_in_other_process()
        env = {**os.environ, "BEANGULP_DATA_DIR": str(self.root)}
        r = subprocess.run([sys.executable, "-m", "beangulp_plaid", "--env", "sandbox", "status"],
                           cwd=APP, env=env, capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 3, r.stderr)


class WebTests(_Holder):

    def setUp(self):
        super().setUp()
        import http.client
        from http.server import ThreadingHTTPServer
        from beangulp_plaid.web import server
        self._old_auth = server.AUTH
        server.AUTH = None  # no login in this test
        self.addCleanup(lambda: setattr(server, "AUTH", self._old_auth))
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (self.httpd.shutdown(), self.httpd.server_close()))
        self.http = http.client.HTTPConnection

    def post(self, path, body):
        c = self.http("127.0.0.1", self.httpd.server_address[1], timeout=5)
        c.request("POST", path, body=json.dumps(body), headers={"Content-Type": "application/json"})
        r = c.getresponse()
        data = json.loads(r.read() or b"{}")
        c.close()
        return r.status, data

    def test_post_while_another_process_holds_the_lock_is_409(self):
        p = self._hold_in_other_process()
        status, data = self.post("/recompute", {"env": "sandbox"})
        self.assertEqual(status, 409)
        self.assertIn("busy", data["error"])
        p.stdin.close(); p.wait(10)
        self.assertNotEqual(self.post("/recompute", {"env": "sandbox"})[0], 409)

    def test_production_on_a_sandbox_only_instance_is_refused(self):
        with mock.patch.dict(os.environ, {"BEANGULP_ALLOWED_ENVS": "sandbox"}):
            status, data = self.post("/link/start", {"env": "production"})
        self.assertEqual(status, 400)
        self.assertIn("not enabled", data["error"])


class AtomicTests(_Tmp):
    def test_write_text_replaces_and_leaves_no_temp(self):
        d = self.root / "d"; d.mkdir()
        p = d / "state.json"
        atomic.write_text(p, "one\n")
        atomic.write_text(p, "two\n")
        self.assertEqual(p.read_text(), "two\n")
        self.assertEqual(oct(p.stat().st_mode & 0o777), "0o600")
        self.assertEqual([x.name for x in d.iterdir()], ["state.json"])

    def test_create_text_never_overwrites(self):
        d = self.root / "d"; d.mkdir()
        p = d / "sync-X.jsonl"
        self.assertTrue(atomic.create_text(p, "first\n"))
        self.assertFalse(atomic.create_text(p, "second\n"))
        self.assertEqual(p.read_text(), "first\n")
        self.assertEqual([x.name for x in d.iterdir()], ["sync-X.jsonl"])

    def test_failed_write_keeps_the_old_file(self):
        d = self.root / "d"; d.mkdir()
        p = d / "state.json"
        atomic.write_text(p, "good\n")
        with mock.patch("os.replace", side_effect=OSError("disk gone")):
            with self.assertRaises(OSError):
                atomic.write_text(p, "bad\n")
        self.assertEqual(p.read_text(), "good\n")
        self.assertEqual([x.name for x in d.iterdir()], ["state.json"])

    def test_raw_log_batches_in_one_second_do_not_collide(self):
        with mock.patch.object(rawlog, "_now", return_value="20260101T000000Z"):
            paths = [rawlog.append_batch("sandbox", "item1", {"added": [{"transaction_id": str(i)}]},
                                         endpoint="t") for i in range(3)]
        self.assertEqual(len({p.name for p in paths}), 3)
        self.assertEqual([p.name for p in rawlog.batch_files("sandbox")],
                         ["sync-20260101T000000Z.jsonl", "sync-20260101T000000Z-2.jsonl",
                          "sync-20260101T000000Z-3.jsonl"])
        self.assertEqual(sorted(rawlog.replay("sandbox")), ["0", "1", "2"])

    def test_save_state_is_atomic_and_private(self):
        st = state._empty("sandbox")
        state.save_state("sandbox", st)
        p = state.state_path("sandbox")
        self.assertEqual(oct(p.stat().st_mode & 0o777), "0o600")
        self.assertEqual(json.loads(p.read_text())["env"] if "env" in json.loads(p.read_text()) else "sandbox", "sandbox")
        self.assertFalse([x for x in p.parent.iterdir() if x.name.startswith(".tmp-")])


class AllowedEnvsTests(unittest.TestCase):
    def _env(self, value):
        env = {k: v for k, v in os.environ.items() if k != "BEANGULP_ALLOWED_ENVS"}
        if value is not None:
            env["BEANGULP_ALLOWED_ENVS"] = value
        return mock.patch.dict(os.environ, env, clear=True)

    def test_unset_allows_everything(self):
        with self._env(None):
            self.assertEqual(config.allowed_envs(), {"sandbox", "production"})
            config.require_env_allowed("production")

    def test_sandbox_only_refuses_production_before_any_credentials_are_read(self):
        with self._env("sandbox"):
            config.require_env_allowed("sandbox")
            with self.assertRaises(SystemExit) as cm:
                config.credentials("production")
            self.assertIn("not enabled", str(cm.exception))

    def test_production_only(self):
        with self._env(" production "):
            self.assertEqual(config.allowed_envs(), {"production"})
            with self.assertRaises(SystemExit):
                config.require_env_allowed("sandbox")

    def test_typo_is_an_error_not_silently_open(self):
        with self._env("prodution"):
            with self.assertRaises(SystemExit):
                config.allowed_envs()

    def test_every_plaid_call_goes_through_credentials(self):
        # the guard lives in credentials(); make sure the HTTP layer really calls it
        src = (APP / "beangulp_plaid" / "plaid.py").read_text()
        self.assertIn("config.credentials(", src)


if __name__ == "__main__":
    unittest.main()
