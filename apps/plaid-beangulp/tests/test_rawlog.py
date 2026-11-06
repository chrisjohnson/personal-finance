"""The raw layer: append-only log + deterministic replay."""

import json
import tempfile
import unittest
from pathlib import Path

from beangulp_plaid import config, rawlog


class RawLogTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pf-rawlog-")
        self.tmp = Path(self._tmp.name)
        self._old_out = config.OUT_DIR
        config.OUT_DIR = self.tmp / "out"

    def tearDown(self):
        config.OUT_DIR = self._old_out
        self._tmp.cleanup()

    def _batch(self, env="sandbox", item="i1", added=(), modified=(), removed=()):
        return rawlog.append_batch(
            env, item,
            {"request_id": "r", "added": list(added), "modified": list(modified),
             "removed": list(removed)},
            endpoint="transactions/sync")

    def test_replay_applies_added_modified_removed(self):
        self._batch(added=[
            {"transaction_id": "a", "amount": "1.00"},
            {"transaction_id": "b", "amount": "2.00"},
        ])
        self._batch(modified=[{"transaction_id": "b", "amount": "2.50"}],
                    removed=[{"transaction_id": "a"}])
        rows = rawlog.replay("sandbox")
        self.assertEqual(set(rows), {"b"})
        self.assertEqual(rows["b"]["amount"], "2.50")

    def test_batches_are_never_rewritten(self):
        p1 = self._batch(added=[{"transaction_id": "a"}])
        first = p1.read_bytes()
        self._batch(added=[{"transaction_id": "b"}])
        self.assertEqual(p1.read_bytes(), first)  # append-only

    def test_replay_order_is_deterministic(self):
        self._batch(item="i2", added=[{"transaction_id": "x"}])
        self._batch(item="i1", added=[{"transaction_id": "y"}])
        files = rawlog.batch_files("sandbox")
        self.assertEqual([f.parent.name for f in files], ["i1", "i2"])
        rows = rawlog.replay("sandbox")
        self.assertEqual(set(rows), {"x", "y"})

    def test_torn_write_is_skipped(self):
        p = self._batch(added=[{"transaction_id": "a"}])
        bad = p.parent / "sync-torn.jsonl"
        bad.write_text("this is { not json")
        rows = rawlog.replay("sandbox")
        self.assertEqual(set(rows), {"a"})

    def test_same_second_batches_get_distinct_names(self):
        import time
        time.sleep(1.1)  # force a timestamp collision
        p1 = self._batch(added=[{"transaction_id": "a"}])
        p2 = self._batch(added=[{"transaction_id": "b"}])
        self.assertNotEqual(p1.name, p2.name)

    def test_log_stats(self):
        self._batch(added=[{"transaction_id": "a"}, {"transaction_id": "b"}],
                    removed=[{"transaction_id": "a"}])
        st = rawlog.log_stats("sandbox")
        self.assertEqual(st["batches"], 1)
        self.assertEqual(st["raw_rows"], 3)
        self.assertEqual(st["current_rows"], 1)


if __name__ == "__main__":
    unittest.main()
