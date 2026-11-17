"""Dashboard month navigation: the /dashboard contract and the page wiring.

Two halves. The static half asserts the month selector exists in the served
PAGE and that the guards the browser depends on are really in the script.
The contract half points the app at a throwaway store of synthetic rows
(operating protocol, tier 3 — the real config/state/out are never touched)
and asserts what /dashboard promises the selector: a continuous month range
bounded by the data, one cash-flow entry per month that has rows, and a
partial-month record naming the newest month.

A second contract class covers the budget-lite pace field the same payload
carries: the projection of the partial month and its two history baselines.

Everything here is invented. No real payee, account or amount appears in
this file (Rule 1).
"""

import http.client
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from beangulp_plaid import config, pipeline, rawlog, state
from beangulp_plaid.web import ui
from beangulp_plaid.web.server import Handler, _month_span


class MonthSpanTests(unittest.TestCase):
    """The navigation range is the data's range, gap-filled."""

    def test_inclusive_and_gap_filled(self):
        self.assertEqual(_month_span(["2026-11", "2026-08"]),
                         ["2026-08", "2026-09", "2026-10", "2026-11"])

    def test_year_boundary(self):
        self.assertEqual(_month_span(["2026-01", "2025-11"]),
                         ["2025-11", "2025-12", "2026-01"])

    def test_single_month(self):
        self.assertEqual(_month_span(["2026-05"]), ["2026-05"])

    def test_empty_and_junk(self):
        self.assertEqual(_month_span([]), [])
        self.assertEqual(_month_span(["", "nope", "2026-13", "2026-1"]), [])

    def test_input_order_irrelevant(self):
        self.assertEqual(_month_span(["2026-10", "2026-08", "2026-09"]),
                         ["2026-08", "2026-09", "2026-10"])


class DashboardPageMonthNavTests(unittest.TestCase):
    """Static assertions on the served single-page UI."""

    def test_selector_markup_present(self):
        for el in ("dashMonthPrev", "dashMonthLabel", "dashMonthNext"):
            self.assertIn(f'id="{el}"', ui.PAGE, f"missing #{el}")

    def test_selector_sits_above_the_kpi_row(self):
        self.assertLess(ui.PAGE.index('id="dashMonthNav"'),
                        ui.PAGE.index('<div class="kpis">'),
                        "the month selector must render above the KPI row")

    def test_selector_handlers_wired(self):
        self.assertIn("$('dashMonthPrev').onclick = () => dashStep(-1);",
                      ui.PAGE)
        self.assertIn("$('dashMonthNext').onclick = () => dashStep(1);",
                      ui.PAGE)

    def test_bounds_guard_present(self):
        # next is dead at the newest month (cannot pass the data's latest),
        # prev is dead at the oldest month in the payload
        self.assertIn("$('dashMonthPrev').disabled = i <= 0;", ui.PAGE)
        self.assertIn("$('dashMonthNext').disabled = i >= ms.length - 1;",
                      ui.PAGE)

    def test_defaults_to_the_newest_month(self):
        self.assertIn("DASH_MONTH = ms[ms.length - 1]", ui.PAGE)

    def test_step_is_clamped_to_the_range(self):
        self.assertIn("Math.max(0, Math.min(ms.length - 1, from + delta))",
                      ui.PAGE)

    def test_partial_month_comparison_preserved(self):
        # the newest month keeps its day-for-day comparison, unchanged
        self.assertIn("day ${part.day} of ${part.days}", ui.PAGE)
        self.assertIn("pace, not final", ui.PAGE)
        self.assertIn("same days in", ui.PAGE)

    def test_full_month_comparison_and_gap_honesty(self):
        self.assertIn("`vs $${fmtMoney(Number(prev.expense_total))} in ${fmtYM(prevYm)}`",
                      ui.PAGE)
        self.assertIn("`no data in ${fmtYM(prevYm)}`", ui.PAGE)

    def test_pace_clause_wired_into_the_spent_kpi(self):
        # the pace note is appended to the Spent caption only, and only
        # while the partial month is the one on screen
        self.assertIn("dashPaceNote(d.pace, sel)", ui.PAGE)
        # the projection is labelled as a projection, in the words
        self.assertIn("projected ~$", ui.PAGE)
        self.assertIn("-month average", ui.PAGE)
        self.assertIn("(same month last year)", ui.PAGE)
        # and an honest fallback when there is nothing to compare against
        self.assertIn("no prior history to compare", ui.PAGE)
        # a payload without `pace` must render the old text unchanged
        self.assertIn("if (!pace || pace.month !== sel) return '';", ui.PAGE)

    def test_donut_and_cashflow_follow_the_selection(self):
        self.assertIn("entry.expenses", ui.PAGE)
        self.assertIn("no spending recorded in", ui.PAGE)
        # the rolling 6M/1Y/All frame is gone: the donut is single-month now
        self.assertNotIn("dashCatToggle", ui.PAGE)
        self.assertNotIn("/spending?env=${ENV}&investments=0&months=", ui.PAGE)

    def test_empty_month_range_wording(self):
        # A store whose rows are all pending yields no month range at all
        # (cashflow empty, so months empty and the selection null). The
        # month-driven views must say so in words, never format a null
        # month into "undefined null".
        self.assertIn("no categorized spending yet", ui.PAGE)
        self.assertIn("no categorized activity yet", ui.PAGE)
        # the donut guards on the null selection before it formats a month
        donut = ui.PAGE.split("function renderDashDonut(){", 1)[1]
        donut = donut.split("\n}", 1)[0]
        self.assertIn("if (!sel){", donut)
        self.assertLess(donut.index("if (!sel){"), donut.index("fmtYM(sel)"),
                        "the empty-range guard must run before any month is formatted")
        # and the server really does hand back an empty range for no months
        self.assertEqual(_month_span([]), [])


class DashboardMonthContractTests(unittest.TestCase):
    """/dashboard over an ISOLATED store of synthetic rows.

    The rows span 2026-08, 2026-09 and 2026-11 and deliberately skip
    October, so the test can tell "gap-filled range" from "months that have
    rows".
    """

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="pf-dashmonth-")
        tmp = Path(cls._tmp.name)
        cls._old = (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR,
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
            },
        }
        state.save_state("sandbox", st)
        config.save_account_map({"acc1": "Assets:Bank:test:checking"})
        # invented payees, so the donut has more than the default bucket
        config.save_rules([
            {"name": "synthetic-groceries", "match": "FAKE GROCER",
             "account": "Expenses:Groceries"},
            {"name": "synthetic-fuel", "match": "FAKE FUEL",
             "account": "Expenses:Auto"},
            {"name": "synthetic-pay", "match": "FAKE PAYROLL",
             "account": "Income:Salary"},
        ])
        rawlog.append_batch("sandbox", "itemA", {
            "request_id": "r",
            "added": [
                {"transaction_id": "m1", "date": "2026-08-05",
                 "name": "FAKE GROCER MARKET", "amount": "100.00",
                 "account_id": "acc1", "iso_currency_code": "USD"},
                {"transaction_id": "m2", "date": "2026-08-20",
                 "name": "FAKE FUEL STATION", "amount": "50.00",
                 "account_id": "acc1", "iso_currency_code": "USD"},
                {"transaction_id": "m3", "date": "2026-09-10",
                 "name": "FAKE GROCER MARKET", "amount": "75.50",
                 "account_id": "acc1", "iso_currency_code": "USD"},
                {"transaction_id": "m4", "date": "2026-11-02",
                 "name": "FAKE PAYROLL DIRECT DEPOSIT", "amount": "-2000.00",
                 "account_id": "acc1", "iso_currency_code": "USD"},
                {"transaction_id": "m5", "date": "2026-11-05",
                 "name": "FAKE GROCER MARKET", "amount": "20.00",
                 "account_id": "acc1", "iso_currency_code": "USD"},
            ],
            "modified": [], "removed": [],
        }, endpoint="transactions/sync")
        pipeline.recompute("sandbox")
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever,
                                      daemon=True)
        cls.thread.start()
        cls.payload = cls._get()

    @classmethod
    def tearDownClass(cls):
        (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR,
         config.ACCOUNTS_MAP_FILE, config.RULES_FILE,
         config.PAIRS_FILE) = cls._old
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls._tmp.cleanup()

    @classmethod
    def _get(cls):
        conn = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=10)
        conn.request("GET", "/dashboard?env=sandbox")
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        assert resp.status == 200, resp.status
        return json.loads(body)

    def test_months_is_the_inclusive_range(self):
        self.assertEqual(self.payload["months"],
                         ["2026-08", "2026-09", "2026-10", "2026-11"])

    def test_cashflow_has_one_entry_per_month_with_rows(self):
        self.assertEqual(sorted(self.payload["cashflow"]),
                         ["2026-08", "2026-09", "2026-11"])
        # October is navigable but has no entry: the client renders honest
        # zeros rather than the selector refusing to land on it
        self.assertNotIn("2026-10", self.payload["cashflow"])
        for ym, m in self.payload["cashflow"].items():
            self.assertEqual({"income", "expense_total", "net", "expenses"},
                             set(m))

    def test_month_figures_are_the_synthetic_rows(self):
        cf = self.payload["cashflow"]
        self.assertEqual(cf["2026-08"]["expense_total"], "150.00")
        self.assertEqual(cf["2026-08"]["income"], "0")
        self.assertEqual(cf["2026-08"]["net"], "-150.00")
        self.assertEqual(cf["2026-08"]["expenses"],
                         {"Groceries": "100.00", "Auto": "50.00"})
        self.assertEqual(cf["2026-09"]["expense_total"], "75.50")
        self.assertEqual(cf["2026-11"]["income"], "2000.00")
        self.assertEqual(cf["2026-11"]["expense_total"], "20.00")
        self.assertEqual(cf["2026-11"]["net"], "1980.00")

    def test_partial_month_is_the_newest_month(self):
        part = self.payload["partial"]
        self.assertEqual(part["month"], self.payload["months"][-1])
        self.assertEqual(part["month"], "2026-11")
        self.assertEqual(part["day"], 5)
        self.assertEqual(part["days"], 30)

    def test_months_are_bounded_by_the_data_not_the_clock(self):
        # nothing in the range may depend on today's date: the newest month
        # is the newest month with rows, whenever this test runs
        self.assertEqual(self.payload["months"][-1], "2026-11")
        self.assertEqual(self.payload["months"][0], "2026-08")

    def test_payload_is_a_pure_function_of_the_rows(self):
        again = self._get()
        self.assertEqual(again, self.payload)
        # and a recompute over unchanged raw data reproduces it exactly
        pipeline.recompute("sandbox")
        self.assertEqual(self._get(), self.payload)


def _pace_tx(tid, date, name, amount, pending=False):
    """One synthetic Plaid transaction record for the pace store."""
    return {"transaction_id": tid, "date": date, "name": name,
            "amount": amount, "account_id": "acc1",
            "iso_currency_code": "USD", "pending": pending}


#: The full history the signal wants: the same month last year, all three
#: calendar months before the current one, and a partial current month
#: (through the 10th) plus a pending charge dated after it.
PACE_ADDED = [
    _pace_tx("p1", "2025-11-20", "FAKE GROCER MARKET", "500.00"),
    _pace_tx("p2", "2026-08-05", "FAKE GROCER MARKET", "300.00"),
    _pace_tx("p3", "2026-09-05", "FAKE FUEL STATION", "400.00"),
    _pace_tx("p4", "2026-10-05", "FAKE GROCER MARKET", "500.00"),
    _pace_tx("p5", "2026-11-04", "FAKE GROCER MARKET", "100.00"),
    _pace_tx("p6", "2026-11-10", "FAKE FUEL STATION", "200.00"),
    # pending: dated after the 10th, so counting it would move the day
    # count and add spending the institution has not posted
    _pace_tx("p7", "2026-11-28", "FAKE GROCER MARKET", "900.00",
             pending=True),
]


class _PaceStoreCase(unittest.TestCase):
    """Shared boilerplate: an isolated synthetic store and a live server.

    Subclasses set ``ADDED`` and, optionally, ``REMOVED`` (transaction ids
    a later batch deletes, which turns that month into a data gap). Tier
    3 of the operating protocol: the app is pointed at a throwaway
    directory — the real config, state and out are never touched.
    """

    ADDED: list[dict] = []
    REMOVED: list[str] = []

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory(prefix="pf-dashpace-")
        tmp = Path(cls._tmp.name)
        cls._old = (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR,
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
            },
        }
        state.save_state("sandbox", st)
        config.save_account_map({"acc1": "Assets:Bank:test:checking"})
        config.save_rules([
            {"name": "synthetic-groceries", "match": "FAKE GROCER",
             "account": "Expenses:Groceries"},
            {"name": "synthetic-fuel", "match": "FAKE FUEL",
             "account": "Expenses:Auto"},
        ])
        rawlog.append_batch("sandbox", "itemA", {
            "request_id": "r", "added": list(cls.ADDED),
            "modified": [], "removed": [],
        }, endpoint="transactions/sync")
        if cls.REMOVED:
            rawlog.append_batch("sandbox", "itemA", {
                "request_id": "r2", "added": [], "modified": [],
                "removed": list(cls.REMOVED),
            }, endpoint="transactions/sync")
        pipeline.recompute("sandbox")
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.port = cls.httpd.server_address[1]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever,
                                      daemon=True)
        cls.thread.start()
        cls.payload = cls._get()

    @classmethod
    def tearDownClass(cls):
        (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR,
         config.ACCOUNTS_MAP_FILE, config.RULES_FILE,
         config.PAIRS_FILE) = cls._old
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls._tmp.cleanup()

    @classmethod
    def _get(cls):
        conn = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=10)
        conn.request("GET", "/dashboard?env=sandbox")
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        assert resp.status == 200, resp.status
        return json.loads(body)


class DashboardPaceContractTests(_PaceStoreCase):
    """/dashboard's ``pace`` field, on a store with a complete history.

    Hand arithmetic for every number asserted below. The current month is
    2026-11 through the 10th: 100.00 + 200.00 = 300.00 spent, so the
    projection is 300.00 * 30 / 10 = 900.00. The three prior months total
    300.00 + 400.00 + 500.00 = 1200.00, a mean of 400.00, and 900.00 is
    125.0% above it. Last November spent 500.00, and 900.00 is 80.0% above
    that. All invented (Rule 1) — no real payee, account or amount.
    """

    ADDED = PACE_ADDED

    def test_pace_names_the_partial_month_and_projects_it(self):
        pace = self.payload["pace"]
        self.assertIsNotNone(pace)
        self.assertEqual(pace["month"], self.payload["months"][-1])
        self.assertEqual(pace["month"], "2026-11")
        self.assertEqual(pace["day"], 10)      # the pending 28th is ignored
        self.assertEqual(pace["days"], 30)
        self.assertEqual(pace["spent"], "300.00")
        self.assertEqual(pace["projected"], "900.00")
        # the same source of truth as the partial-month record beside it
        part = self.payload["partial"]
        for k in ("month", "day", "days", "spent"):
            self.assertEqual(pace[k], part[k])

    def test_pace_three_month_average_baseline(self):
        avg3 = self.payload["pace"]["avg3"]
        self.assertEqual(avg3["months"], ["2026-08", "2026-09", "2026-10"])
        self.assertEqual(avg3["months_used"],
                         ["2026-08", "2026-09", "2026-10"])
        self.assertEqual(avg3["average"], "400.00")
        self.assertEqual(avg3["delta_pct"], "125.0")
        self.assertEqual(avg3["direction"], "above")

    def test_pace_year_over_year_baseline(self):
        yoy = self.payload["pace"]["yoy"]
        self.assertEqual(yoy["month"], "2025-11")
        self.assertEqual(yoy["total"], "500.00")
        self.assertEqual(yoy["delta_pct"], "80.0")
        self.assertEqual(yoy["direction"], "above")

    def test_pace_amounts_are_strings_not_floats(self):
        # Rule 2: money is an exact decimal end to end, and the payload
        # keeps it that way rather than rounding through a float
        pace = self.payload["pace"]
        for v in (pace["spent"], pace["projected"],
                  pace["avg3"]["average"], pace["avg3"]["delta_pct"],
                  pace["yoy"]["total"], pace["yoy"]["delta_pct"]):
            self.assertIsInstance(v, str)

    def test_pace_is_a_pure_function_of_the_rows(self):
        self.assertEqual(self._get(), self.payload)
        # and a recompute over unchanged raw data reproduces it exactly
        pipeline.recompute("sandbox")
        self.assertEqual(self._get()["pace"], self.payload["pace"])


class DashboardPaceGapContractTests(_PaceStoreCase):
    """A prior month with no rows is a gap, not a $0 month.

    Same store as DashboardPaceContractTests minus August, so the three
    calendar months considered are 2026-08 (no rows), 2026-09 (400.00) and
    2026-10 (500.00): the mean is (400.00 + 500.00) / 2 = 450.00, and
    900.00 projects 100.0% above it. Zero-filling the gap instead would
    have divided (0.00 + 400.00 + 500.00) by 3 for a 300.00 mean, and
    reported the month 200.0% over pace — a false alarm raised by nothing
    but a hole in the data.
    """

    ADDED = PACE_ADDED
    REMOVED = ["p2"]

    def test_gap_month_is_excluded_from_the_payload_average(self):
        avg3 = self.payload["pace"]["avg3"]
        self.assertEqual(avg3["months"], ["2026-08", "2026-09", "2026-10"])
        self.assertEqual(avg3["months_used"], ["2026-09", "2026-10"])
        self.assertEqual(avg3["average"], "450.00")
        self.assertEqual(avg3["delta_pct"], "100.0")
        self.assertEqual(avg3["direction"], "above")
        # August is still navigable in the month range: the gap is visible,
        # not silently dropped from the calendar
        self.assertIn("2026-08", self.payload["months"])
        self.assertNotIn("2026-08", self.payload["cashflow"])


class DashboardPaceNoHistoryContractTests(_PaceStoreCase):
    """The first month ever synced: a projection with nothing to compare to.

    Only the partial current month has rows, so both baselines are absent
    and the payload says so with ``None`` rather than inventing a zero
    baseline the data never supported.
    """

    ADDED = [t for t in PACE_ADDED if str(t["date"]).startswith("2026-11")]

    def test_no_history_yields_projection_without_baselines(self):
        pace = self.payload["pace"]
        self.assertEqual(pace["month"], "2026-11")
        self.assertEqual(pace["projected"], "900.00")
        self.assertIsNone(pace["yoy"])
        self.assertIsNone(pace["avg3"])


if __name__ == "__main__":
    unittest.main()
