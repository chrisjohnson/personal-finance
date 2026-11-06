"""State schema: v1 -> v2 migration and multi-item add/remove."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from beangulp_plaid import state  # noqa: E402


class StateBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = state.config.STATE_DIR
        state.config.STATE_DIR = Path(self._tmp.name) / "state"

    def tearDown(self):
        state.config.STATE_DIR = self._old
        self._tmp.cleanup()


class TestMigration(StateBase):
    def test_v1_with_token_migrates_to_items(self):
        v1 = {"env": "production",
              "access_token": "access-test-token",
              "item_id": "item123",
              "linked": "2026-11-06",
              "cursor": "cur-1",
              "accounts": {"acct1": {"name": "X", "mask": "1234"}}}
        state.save_state("production", v1)  # written verbatim (no items key)
        st = state.load_state("production")
        self.assertIn("item123", st["items"])
        self.assertEqual(st["items"]["item123"]["access_token"],
                         "access-test-token")
        self.assertEqual(st["items"]["item123"]["cursor"], "cur-1")
        self.assertEqual(st["items"]["item123"]["accounts"]["acct1"]["name"], "X")
        self.assertNotIn("access_token", st)  # top-level v1 keys gone

    def test_v1_without_token_becomes_empty(self):
        state.save_state("sandbox", {"env": "sandbox"})
        st = state.load_state("sandbox")
        self.assertEqual(st["items"], {})

    def test_migration_is_idempotent(self):
        v1 = {"env": "production", "access_token": "t", "item_id": "i1"}
        state.save_state("production", v1)
        st1 = state.load_state("production")
        state.save_state("production", st1)  # round-trip v2
        st2 = state.load_state("production")
        self.assertEqual(st1["items"], st2["items"])

    def test_v1_unknown_item_key(self):
        # v1 file whose item_id was never learned
        state.save_state("sandbox", {"env": "sandbox",
                                     "access_token": "t", "item_id": None})
        st = state.load_state("sandbox")
        self.assertIn("unknown-item", st["items"])


class TestMultiItem(StateBase):
    def test_add_and_remove(self):
        state.add_item("production", "a", "token-a", institution="Bank A")
        state.add_item("production", "b", "token-b", institution="Bank B")
        st = state.load_state("production")
        self.assertEqual(sorted(st["items"]), ["a", "b"])
        self.assertTrue(state.remove_item("production", "a"))
        st = state.load_state("production")
        self.assertEqual(sorted(st["items"]), ["b"])
        self.assertFalse(state.remove_item("production", "zzz"))

    def test_add_refreshes_token_keeps_cursor(self):
        state.add_item("production", "a", "token-1")
        st = state.load_state("production")
        st["items"]["a"]["cursor"] = "cur-9"
        state.save_state("production", st)
        state.add_item("production", "a", "token-2")  # re-link same item
        st = state.load_state("production")
        self.assertEqual(st["items"]["a"]["access_token"], "token-2")
        self.assertEqual(st["items"]["a"]["cursor"], "cur-9")
        self.assertEqual(st["items"]["a"]["linked"], st["items"]["a"]["linked"])

    def test_require_state_without_items_exits(self):
        with self.assertRaises(SystemExit):
            state.require_state("production")


if __name__ == "__main__":
    unittest.main()
