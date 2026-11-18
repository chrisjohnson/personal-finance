"""Tests for cross-source dedup: the same real event arriving from two
sources (live feed + backfilled statement/CSV) is one event."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from beangulp_plaid import config, pipeline, rawlog


def tx(tid: str, account: str, date: str, amount: str) -> dict:
    return {"transaction_id": tid, "account_id": account,
            "date": date, "amount": amount, "name": "x"}


class DedupSourceTests(unittest.TestCase):
    def test_live_feed_outranks_statement(self):
        rows = {
            "plaid-1": tx("plaid-1", "a", "2023-03-05", "100.50"),
            "stmt-abc": tx("stmt-abc", "a", "2023-03-05", "100.50"),
        }
        kept, drops = pipeline.dedup_sources(rows, {"plaid": 0, "csv": 1, "stmt": 2})
        self.assertEqual(set(kept), {"plaid-1"})
        self.assertEqual(len(drops), 1)
        self.assertEqual(drops[0]["id"], "stmt-abc")
        self.assertEqual(drops[0]["source"], "stmt")

    def test_multiset_keeps_every_real_event(self):
        # two distinct $5.00 purchases on one day: two events in every
        # source; a naive "one per key" would destroy one
        rows = {
            "plaid-1": tx("plaid-1", "a", "2023-03-05", "5.00"),
            "plaid-2": tx("plaid-2", "a", "2023-03-05", "5.00"),
            "stmt-1": tx("stmt-1", "a", "2023-03-05", "5.00"),
            "stmt-2": tx("stmt-2", "a", "2023-03-05", "5.00"),
        }
        kept, drops = pipeline.dedup_sources(rows, {"plaid": 0, "csv": 1, "stmt": 2})
        self.assertEqual(set(kept), {"plaid-1", "plaid-2"})
        self.assertEqual({d["id"] for d in drops}, {"stmt-1", "stmt-2"})

    def test_statement_only_row_is_kept(self):
        rows = {"stmt-1": tx("stmt-1", "a", "2020-01-02", "9.99")}
        kept, drops = pipeline.dedup_sources(rows, {"plaid": 0, "csv": 1, "stmt": 2})
        self.assertEqual(set(kept), {"stmt-1"})
        self.assertEqual(drops, [])

    def test_different_amounts_or_accounts_are_distinct(self):
        rows = {
            "plaid-1": tx("plaid-1", "a", "2023-03-05", "100.50"),
            "stmt-1": tx("stmt-1", "a", "2023-03-05", "100.51"),
            "stmt-2": tx("stmt-2", "b", "2023-03-05", "100.50"),
        }
        kept, drops = pipeline.dedup_sources(rows, {"plaid": 0, "csv": 1, "stmt": 2})
        self.assertEqual(len(kept), 3)
        self.assertEqual(drops, [])

    def test_precedence_is_configurable(self):
        rows = {
            "plaid-1": tx("plaid-1", "a", "2023-03-05", "100.50"),
            "stmt-1": tx("stmt-1", "a", "2023-03-05", "100.50"),
        }
        # a household that trusts its statements over the feed
        kept, drops = pipeline.dedup_sources(rows, {"plaid": 2, "csv": 1, "stmt": 0})
        self.assertEqual(set(kept), {"stmt-1"})


class DedupRecomputeTests(unittest.TestCase):
    """Dedup inside a real recompute: a backfilled statement overlapping
    the live feed must not double-book."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pf-dedup-")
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

    def tearDown(self):
        (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR,
         config.ACCOUNTS_MAP_FILE, config.RULES_FILE,
         config.PAIRS_FILE) = self._old
        self._tmp.cleanup()

    def test_overlapping_statement_row_is_dropped_and_reported(self):
        from beangulp_plaid import state
        st = state.load_state("sandbox")
        st["items"]["item-a"] = {"access_token": "t", "institution": "X",
                                 "linked": True, "cursor": None,
                                 "accounts": {"acct": {"name": "A",
                                                       "type": "depository"}}}
        state.save_state("sandbox", st)

        # the live feed has the March 5 purchase
        rawlog.append_batch("sandbox", "item-a", {
            "added": [tx("plaid-1", "acct", "2023-03-05", "100.50")],
        }, endpoint="transactions/sync")
        # the backfilled statement carries the same event (stmt- id)
        rawlog.append_batch("sandbox", "stmt-x", {
            "added": [tx("stmt-abc", "acct", "2023-03-05", "100.50"),
                      tx("stmt-def", "acct", "2023-02-20", "42.00")],
        }, endpoint="statement:x")

        r = pipeline.recompute("sandbox")
        # 3 raw rows - 1 duplicate = 2
        self.assertEqual(r["rows"], 2)
        self.assertEqual(r["dedup_dropped"], 1)

        import json
        cat = json.loads((config.OUT_DIR / "derived" / "sandbox"
                          / "categorized.json").read_text())
        self.assertEqual(cat["summary"]["dedup_dropped"], 1)
        self.assertEqual(cat["dedup_drops"][0]["id"], "stmt-abc")
        ids = {row["id"] for row in cat["rows"]}
        self.assertIn("plaid-1", ids)
        self.assertIn("stmt-def", ids)
        self.assertNotIn("stmt-abc", ids)


if __name__ == "__main__":
    unittest.main()
