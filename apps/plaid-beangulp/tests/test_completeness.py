"""Completeness: raw-log source coverage + the month×account matrix.

Synthetic throughout (Rule 1): invented banks, invented account ids,
names, dates and amounts. Every store-touching test runs against an
isolated temp OUT/STATE/CONFIG dir — the app's real data stores are
never touched (operating protocol, tier 3).
"""

import http.client
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from beangulp_plaid import config, rawlog, state, views
from beangulp_plaid.web.server import Handler


def _acct(aid, name, inst="Test Bank", typ="depository", path="",
          mapped=False):
    return {"id": aid, "name": name, "institution": inst, "type": typ,
            "path": path, "mapped": mapped}


def _tx(tid, account, date, amount="10.00", name="TEST ROW"):
    return {"transaction_id": tid, "account_id": account, "date": date,
            "amount": amount, "name": name, "iso_currency_code": "USD"}


def _inv_tx(iid, account, date, amount="-50.00"):
    return {"investment_transaction_id": iid, "account_id": account,
            "date": date, "amount": amount, "type": "deposit",
            "subtype": "contribution", "iso_currency_code": "USD"}


class SourceCoverageTests(unittest.TestCase):
    """rawlog.source_coverage: fold batch files into
    account_id -> item_id -> set(YYYY-MM), matching the replay fold."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pf-cov-")
        self._old_out = config.OUT_DIR
        config.OUT_DIR = Path(self._tmp.name) / "out"

    def tearDown(self):
        config.OUT_DIR = self._old_out
        self._tmp.cleanup()

    def _batch(self, item, added=(), modified=(), removed=(), inv=(),
               snapshots=()):
        rawlog.append_batch(
            "sandbox", item,
            {"request_id": "r", "added": list(added),
             "modified": list(modified), "removed": list(removed)},
            endpoint="transactions/sync",
            investment_transactions=list(inv),
            snapshots=list(snapshots))

    def test_months_from_added_modified_and_investments(self):
        self._batch("i1", added=[
            _tx("t1", "acc1", "2026-01-10"),
            _tx("t2", "acc2", "2026-02-01"),
        ], modified=[
            # a corrected row REPLACES its earlier version in the fold
            # (same transaction_id), so the month it moves out of is no
            # longer coverage — matching replay exactly
            _tx("t1", "acc1", "2026-03-05"),
        ], inv=[
            _inv_tx("v1", "acc3", "2026-04-01"),
        ])
        self.assertEqual(rawlog.source_coverage("sandbox"), {
            "acc1": {"i1": {"2026-03"}},
            "acc2": {"i1": {"2026-02"}},
            "acc3": {"i1": {"2026-04"}},
        })

    def test_per_item_keying(self):
        self._batch("iA", added=[_tx("a1", "acc1", "2026-01-10")])
        self._batch("iB", added=[_tx("b1", "acc1", "2026-02-10")])
        cov = rawlog.source_coverage("sandbox")
        self.assertEqual(cov["acc1"],
                         {"iA": {"2026-01"}, "iB": {"2026-02"}})

    def test_removed_rows_are_not_coverage(self):
        # a row the bank deleted is dropped by the replay fold, so the
        # month whose ONLY row was removed is not coverage either…
        self._batch("i1", added=[_tx("t1", "acc1", "2026-01-10")])
        self._batch("i1", removed=[{"transaction_id": "t1"}])
        self.assertEqual(rawlog.source_coverage("sandbox"), {})
        # …but a month keeps coverage while some surviving row lands in it
        self._batch("i1", added=[
            _tx("t2", "acc1", "2026-02-10"),
            _tx("t3", "acc1", "2026-02-20"),
        ])
        self._batch("i1", removed=[{"transaction_id": "t2"}])
        self.assertEqual(rawlog.source_coverage("sandbox"),
                         {"acc1": {"i1": {"2026-02"}}})

    def test_balance_snapshots_are_not_coverage(self):
        self._batch("i1", snapshots=[{
            "record_type": "balance_snapshot", "snapshot_id": "s1",
            "account_id": "acc1", "balance": "100.00", "currency": "USD",
            "fetched_at": "2026-01-15T09:00:00Z"}])
        self.assertEqual(rawlog.source_coverage("sandbox"), {})

    def test_malformed_dates_and_ids_skipped(self):
        self._batch("i1", added=[
            _tx("t1", "acc1", "not-a-date"),
            _tx("t2", "", "2026-01-05"),
            _tx("t3", "acc2", "2026-13-05"),  # month 13 is not a month
            _tx("t4", "acc2", "2026-02-05"),
        ])
        self.assertEqual(rawlog.source_coverage("sandbox"),
                         {"acc2": {"i1": {"2026-02"}}})

    def test_torn_batch_is_skipped(self):
        self._batch("i1", added=[_tx("t1", "acc1", "2026-01-10")])
        bad = rawlog.batch_files("sandbox")[0].parent / "sync-torn.jsonl"
        bad.write_text("this is { not json")
        self.assertEqual(rawlog.source_coverage("sandbox"),
                         {"acc1": {"i1": {"2026-01"}}})

    def test_missing_env_dir_is_empty(self):
        self.assertEqual(rawlog.source_coverage("production"), {})


class CompletenessViewTests(unittest.TestCase):
    """views.completeness_view: pure function, no store needed."""

    # months 2026-01..2026-04; current = 2026-04 (newest data month)
    ACCOUNTS = [
        _acct("acc1", "TB Checking", path="Assets:Bank:test:checking",
              mapped=True),
        _acct("acc2", "TB Savings"),
        _acct("stmtacc", "Old Statement Acct", inst="Old Broker",
              typ="investment"),
        _acct("nodata", "Fresh Account"),
    ]
    COVERAGE = {
        # live 01..04; statements 01..03 -> verified 01..03, current 04
        "acc1": {"live": {"2026-01", "2026-02", "2026-03", "2026-04"},
                 "csv": {"2026-01", "2026-02", "2026-03"}},
        # live 01 and 03 only -> gap at 02 (inside its span), none at 04
        "acc2": {"live": {"2026-01", "2026-03"}, "csv": set()},
        # statement-only: rows 01 and 03 -> the CSV span covers 02 too
        "stmtacc": {"live": set(), "csv": {"2026-01", "2026-03"}},
        # no coverage at all
        "nodata": {"live": set(), "csv": set()},
    }

    def _view(self):
        return views.completeness_view(self.ACCOUNTS, self.COVERAGE)

    def _cells(self, aid):
        return {a["id"]: a for a in self._view()["accounts"]}[aid]["cells"]

    def test_cell_statuses_cover_every_value(self):
        self.assertEqual(self._cells("acc1"), {
            "2026-01": "verified", "2026-02": "verified",
            "2026-03": "verified", "2026-04": "current"})
        self.assertEqual(self._cells("acc2"), {
            "2026-01": "live", "2026-02": "gap",
            "2026-03": "live", "2026-04": "none"})
        self.assertEqual(self._cells("stmtacc"), {
            "2026-01": "statement", "2026-02": "statement",
            "2026-03": "statement", "2026-04": "none"})
        self.assertEqual(self._cells("nodata"), {
            "2026-01": "none", "2026-02": "none",
            "2026-03": "none", "2026-04": "none"})

    def test_csv_span_backs_months_without_rows(self):
        # 2026-02 has no CSV row, but the statement span (01..03) covers
        # it: a statement month with no activity is still a statement
        self.assertEqual(self._cells("stmtacc")["2026-02"], "statement")

    def test_month_axis_and_current(self):
        v = self._view()
        self.assertEqual(v["months"],
                         ["2026-01", "2026-02", "2026-03", "2026-04"])
        self.assertEqual(v["current_month"], "2026-04")

    def test_per_account_verified_through(self):
        v = {a["id"]: a for a in self._view()["accounts"]}
        # acc1: 01..03 all verified, run reaches the month before current
        self.assertEqual(v["acc1"]["verified_through"], "2026-01")
        self.assertEqual(v["acc1"]["in_scope_months"], 3)
        self.assertEqual(v["acc1"]["verified_months"], 3)
        # acc2: the month before current (03) is live-only -> no run
        self.assertIsNone(v["acc2"]["verified_through"])
        self.assertIsNone(v["stmtacc"]["verified_through"])
        self.assertIsNone(v["nodata"]["verified_through"])
        self.assertEqual(v["nodata"]["in_scope_months"], 0)

    def test_verified_through_none_when_latest_in_scope_not_verified(self):
        # verified 01..02 but a live-only 03 right before the current
        # month (04) -> the run does not reach the present -> None
        v = views.completeness_view(
            [_acct("x", "X")],
            {"x": {"live": {"2026-01", "2026-02", "2026-03", "2026-04"},
                   "csv": {"2026-01", "2026-02"}}})
        self.assertIsNone(v["accounts"][0]["verified_through"])

    def test_month_axis_is_gap_filled(self):
        # data only in 01 and 06: every month between is on the axis, so
        # the empty middle is visible as gaps, not silently absent
        v = views.completeness_view(
            [_acct("f", "F")],
            {"f": {"live": {"2026-01", "2026-06"}, "csv": set()}})
        self.assertEqual(v["months"], ["2026-01", "2026-02", "2026-03",
                                       "2026-04", "2026-05", "2026-06"])
        self.assertEqual(v["current_month"], "2026-06")
        self.assertEqual(v["accounts"][0]["cells"]["2026-03"], "gap")

    def test_overall_verified_through_none_when_account_lacks_data(self):
        # every month before current has SOME account that is not
        # verified: 01/02 fail on acc2 (live) and stmtacc (statement),
        # 03 fails on acc2 (live) -> the household run is empty
        self.assertIsNone(self._view()["overall"]["verified_through"])

    def test_overall_verified_through_positive(self):
        v = views.completeness_view(
            [_acct("a", "A"), _acct("b", "B")],
            {"a": {"live": {"2026-01", "2026-02", "2026-03", "2026-04"},
                   "csv": {"2026-01", "2026-02", "2026-03"}},
             "b": {"live": {"2026-01", "2026-02", "2026-03", "2026-04"},
                   "csv": {"2026-01", "2026-02", "2026-03"}}})
        self.assertEqual(v["overall"]["verified_through"], "2026-01")
        self.assertEqual(v["overall"]["pct"], "100.00")
        self.assertEqual(v["goals"], [])

    def test_overall_ignores_accounts_with_no_data(self):
        # nodata has no coverage at all -> it cannot block the household
        # claim; the run is decided by the accounts that have data
        v = views.completeness_view(
            [_acct("a", "A"), _acct("nodata", "N")],
            {"a": {"live": {"2026-01", "2026-02", "2026-03"},
                   "csv": {"2026-01", "2026-02", "2026-03"}},
             "nodata": {"live": set(), "csv": set()}})
        self.assertEqual(v["overall"]["verified_through"], "2026-01")

    def test_goal_kinds_and_collapsing(self):
        # live 01..03 + 06 with a statement only at 01: the live run
        # 02..03 collapses to one range; the gap 04..05 collapses too
        v = views.completeness_view(
            [_acct("e", "Edge")],
            {"e": {"live": {"2026-01", "2026-02", "2026-03", "2026-06"},
                   "csv": {"2026-01"}}})
        goals = {(g["kind"], json.dumps(g["ranges"])): g["months"]
                 for g in v["goals"]}
        self.assertEqual(
            goals[('no-data', '[["2026-04", "2026-05"]]')], 2)
        self.assertEqual(
            goals[('statements-needed', '[["2026-02", "2026-03"]]')], 2)

    def test_goals_one_per_account_per_kind_sorted(self):
        v = self._view()
        # acc2: live 01 and 03 (two ranges, one goal) + gap 02 (no-data)
        self.assertEqual(
            [(g["name"], g["kind"], g["ranges"], g["months"])
             for g in v["goals"]],
            [("TB Savings", "no-data", [["2026-02", "2026-02"]], 1),
             ("TB Savings", "statements-needed",
              [["2026-01", "2026-01"], ["2026-03", "2026-03"]], 2)])

    def test_current_month_excluded_from_goals_and_progress(self):
        v = self._view()
        # acc1's 2026-04 is live-only-but-current: not a goal, not counted
        for g in v["goals"]:
            self.assertNotIn("2026-04", json.dumps(g["ranges"]))
        self.assertNotIn("acc1", [g["account_id"] for g in v["goals"]])
        o = v["overall"]
        self.assertEqual(o["total"], o["verified"] + o["live_only"]
                         + o["statement_only"] + o["gap"])

    def test_progress_counts_and_exact_decimal_pct(self):
        o = self._view()["overall"]
        # verified: acc1 01..03 = 3; live_only: acc2 01,03 = 2;
        # statement_only: stmtacc 01..03 = 3; gap: acc2 02 = 1
        self.assertEqual((o["verified"], o["live_only"],
                          o["statement_only"], o["gap"]), (3, 2, 3, 1))
        self.assertEqual(o["total"], 9)
        # 3/9 = 33.333… -> exact 2-decimal string, never a float repr
        self.assertEqual(o["pct"], "33.33")

    def test_pct_zero_when_nothing_in_scope(self):
        v = views.completeness_view([_acct("z", "Z")], {})
        self.assertEqual(v["overall"]["pct"], "0.00")
        self.assertEqual(v["overall"]["total"], 0)
        self.assertIsNone(v["overall"]["verified_through"])

    def test_empty_inputs(self):
        v = views.completeness_view([], {})
        self.assertEqual(v["months"], [])
        self.assertIsNone(v["current_month"])
        self.assertEqual(v["accounts"], [])
        self.assertEqual(v["goals"], [])
        self.assertEqual(v["overall"]["pct"], "0.00")

    def test_accounts_deduped_by_id(self):
        # the same account listed under two items (live + csv) renders
        # one heatmap row, keyed on the first occurrence
        v = views.completeness_view(
            [_acct("acc1", "TB Checking"), _acct("acc1", "TB Checking dup")],
            dict(self.COVERAGE))
        self.assertEqual([a["id"] for a in v["accounts"]], ["acc1"])
        self.assertEqual(v["accounts"][0]["name"], "TB Checking")

    def test_determinism_byte_stable(self):
        first = json.dumps(self._view())
        second = json.dumps(self._view())
        self.assertEqual(first, second)

    def test_output_is_json_serializable(self):
        json.dumps(self._view())  # must not raise (no sets in output)


class CompletenessStoreTests(unittest.TestCase):
    """Full stack over an isolated synthetic store: raw log -> coverage ->
    view -> /completeness handler, and the read-only guarantee."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pf-cmp-")
        self.tmp = Path(self._tmp.name)
        self._old = (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR,
                     config.ACCOUNTS_MAP_FILE, config.RULES_FILE,
                     config.PAIRS_FILE)
        config.OUT_DIR = self.tmp / "out"
        config.STATE_DIR = self.tmp / "state"
        config.CONFIG_DIR = self.tmp / "config"
        config.ACCOUNTS_MAP_FILE = config.CONFIG_DIR / "accounts.json"
        config.RULES_FILE = config.CONFIG_DIR / "rules.json"
        config.PAIRS_FILE = config.CONFIG_DIR / "pairs.json"
        # one live item with two accounts; one source=='csv' item whose
        # statements attest acc1 and cover a statement-only account
        st = state._empty("sandbox")
        st["items"]["itemA"] = {
            "access_token": "t", "institution": "Test Bank",
            "linked": "2026-01-01", "cursor": None,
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
                _tx("a1", "acc1", "2026-01-10"),
                _tx("a2", "acc1", "2026-02-10"),
                _tx("a3", "acc1", "2026-03-10"),
                _tx("a4", "acc1", "2026-04-05"),
                _tx("b1", "acc2", "2026-01-15"),
                _tx("b2", "acc2", "2026-03-15"),
            ],
            "modified": [], "removed": [],
        }, endpoint="transactions/sync")
        rawlog.append_batch("sandbox", "itemCSV", {
            "request_id": "r",
            "added": [
                _tx("c1", "acc1", "2026-01-20"),
                _tx("c2", "acc1", "2026-02-20"),
                _tx("c3", "acc1", "2026-03-20"),
                _tx("d1", "stmtacc", "2026-01-05"),
                _tx("d2", "stmtacc", "2026-03-25"),
            ],
            "modified": [], "removed": [],
        }, endpoint="transactions/sync")
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        from beangulp_plaid import config as c
        (c.OUT_DIR, c.STATE_DIR, c.CONFIG_DIR,
         c.ACCOUNTS_MAP_FILE, c.RULES_FILE,
         c.PAIRS_FILE) = self._old
        self.httpd.shutdown()
        self.httpd.server_close()
        self._tmp.cleanup()

    def _listing(self):
        # out/server.log is the HTTP server's own access log (the harness
        # logs every request) — it is not a data store. Everything the
        # app owns — raw log, state, config — must be byte-identical.
        return sorted(
            (str(p.relative_to(self.tmp)), p.stat().st_size,
             p.stat().st_mtime_ns)
            for p in self.tmp.rglob("*")
            if p.is_file() and p.name != "server.log")

    def _get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", path)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp.status, raw

    def _handler_view(self):
        """The endpoint's own computation, called in-process the same way
        the handler does it (state + raw log, no API)."""
        st = state.load_state("sandbox")
        mappings = config.load_account_map()
        item_kind = {iid: ("csv" if it.get("source") == "csv" else "live")
                     for iid, it in st["items"].items()}
        accounts = []
        for item_id, item in sorted(st["items"].items()):
            for acct_id, brief in sorted((item.get("accounts") or {}).items()):
                accounts.append({"id": acct_id, "item_id": item_id,
                                 "institution": item.get("institution"),
                                 **brief,
                                 "path": mappings.get(acct_id),
                                 "mapped": acct_id in mappings})
        coverage = {}
        for acct_id, per_item in rawlog.source_coverage("sandbox").items():
            merged = {"live": set(), "csv": set()}
            for item_id, months in per_item.items():
                merged[item_kind.get(item_id, "live")] |= months
            coverage[acct_id] = merged
        return views.completeness_view(accounts, coverage)

    def test_store_view_statuses(self):
        v = self._handler_view()
        cells = {a["id"]: a["cells"] for a in v["accounts"]}
        self.assertEqual(cells["acc1"], {
            "2026-01": "verified", "2026-02": "verified",
            "2026-03": "verified", "2026-04": "current"})
        self.assertEqual(cells["acc2"], {
            "2026-01": "live", "2026-02": "gap",
            "2026-03": "live", "2026-04": "none"})
        self.assertEqual(cells["stmtacc"], {
            "2026-01": "statement", "2026-02": "statement",
            "2026-03": "statement", "2026-04": "none"})

    def test_endpoint_matches_pure_view(self):
        status, raw = self._get("/completeness?env=sandbox")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw), self._handler_view())

    def test_read_only_store_unchanged(self):
        before = self._listing()
        self._handler_view()
        status, _ = self._get("/completeness?env=sandbox")
        self.assertEqual(status, 200)
        # view + handler invocation wrote nothing: same files, same
        # sizes, same mtimes (no state save, no derived file, no log)
        self.assertEqual(self._listing(), before)


if __name__ == "__main__":
    unittest.main()
