"""Phase 3 views: cash flow by month, net worth from balance snapshots."""

import json
import unittest

from beangulp_plaid import views


def row(date, amount, category, kind="expense", pending=False):
    return {"date": date, "amount": amount, "category": category,
            "kind": kind, "pending": pending}


class CashflowTests(unittest.TestCase):
    def test_buckets_expenses_and_income_by_month(self):
        rows = [
            row("2026-10-05", "100.00", "Expenses:Groceries"),
            row("2026-10-20", "50.00", "Expenses:Auto"),
            row("2026-11-01", "-2000.00", "Income:Salary", "income"),
            row("2026-11-03", "30.00", "Expenses:Groceries"),
        ]
        cf = views.cashflow_by_month(rows)
        self.assertEqual(cf["2026-10"]["expense_total"], "150.00")
        self.assertEqual(cf["2026-10"]["income"], "0")
        self.assertEqual(cf["2026-10"]["net"], "-150.00")
        self.assertEqual(cf["2026-11"]["income"], "2000.00")
        self.assertEqual(cf["2026-11"]["expense_total"], "30.00")
        self.assertEqual(cf["2026-11"]["net"], "1970.00")
        # top categories sorted by amount
        self.assertEqual(list(cf["2026-10"]["expenses"]), ["Groceries", "Auto"])

    def test_transfers_and_pending_excluded(self):
        rows = [
            row("2026-11-01", "500.00", "Assets:Clearing:Plaid", "transfer"),
            row("2026-11-02", "10.00", "Expenses:Groceries", "pending",
                pending=True),
            row("2026-11-03", "10.00", None, "review"),
        ]
        cf = views.cashflow_by_month(rows)
        self.assertEqual(cf["2026-11"]["expense_total"], "0")
        self.assertEqual(cf["2026-11"]["income"], "0")


class NetworthTests(unittest.TestCase):
    def test_series_carrues_latest_balances_forward(self):
        snaps = [
            {"account_id": "a1", "balance": "100",
             "fetched_at": "2026-11-01T00:00:00Z"},
            {"account_id": "a2", "balance": "200",
             "fetched_at": "2026-11-01T00:00:00Z"},
            {"account_id": "a1", "balance": "110",
             "fetched_at": "2026-11-02T00:00:00Z"},
        ]
        mappings = {"a1": "Assets:Bank:T:Checking",
                    "a2": "Assets:Bank:T:Savings"}
        pts = views.networth_series(snaps, mappings)
        # two days of history -> two points (same-day resyncs collapse)
        self.assertEqual([p["date"] for p in pts], ["2026-11-01", "2026-11-02"])
        self.assertEqual([p["total"] for p in pts], ["300", "310"])
        self.assertEqual(pts[-1]["accounts"], 2)

    def test_liability_subtracts(self):
        snaps = [
            {"account_id": "a1", "balance": "1000",
             "fetched_at": "2026-11-01T00:00:00Z"},
            {"account_id": "c1", "balance": "250",
             "fetched_at": "2026-11-01T00:00:01Z"},
        ]
        mappings = {"a1": "Assets:Bank:T:Checking",
                    "c1": "Liabilities:CreditCard:T"}
        pts = views.networth_series(snaps, mappings)
        self.assertEqual(pts[-1]["total"], "750")

    def test_unmapped_accounts_excluded(self):
        snaps = [
            {"account_id": "a1", "balance": "100",
             "fetched_at": "2026-11-01T00:00:00Z"},
            {"account_id": "x1", "balance": "9999",
             "fetched_at": "2026-11-01T00:00:01Z"},
        ]
        pts = views.networth_series(snaps, {"a1": "Assets:Bank:T:Checking"})
        self.assertEqual(len(pts), 1)  # only the mapped snapshot emits
        self.assertEqual(pts[0]["total"], "100")

    def test_same_day_resyncs_collapse_to_one_point(self):
        # four syncs in one day are one day of history, not four points
        snaps = [
            {"account_id": "a1", "balance": "100",
             "fetched_at": "2026-11-09T08:00:00Z"},
            {"account_id": "a1", "balance": "105",
             "fetched_at": "2026-11-09T12:00:00Z"},
            {"account_id": "a1", "balance": "105",
             "fetched_at": "2026-11-09T18:00:00Z"},
            {"account_id": "a1", "balance": "120",
             "fetched_at": "2026-11-10T08:00:00Z"},
        ]
        pts = views.networth_series(snaps, {"a1": "Assets:Bank:T:Checking"})
        self.assertEqual([p["date"] for p in pts], ["2026-11-09", "2026-11-10"])
        self.assertEqual([p["total"] for p in pts], ["105", "120"])

    def test_empty(self):
        self.assertEqual(views.networth_series([], {}), [])


if __name__ == "__main__":
    unittest.main()


class SpendingSummaryTests(unittest.TestCase):
    def _rows(self):
        return [
            row("2026-09-05", "100.00", "Expenses:Groceries"),
            row("2026-10-05", "50.00", "Expenses:Groceries"),
            row("2026-10-20", "80.00", "Expenses:Auto"),
            # sub-category (future Amazon source): buckets at the top
            row("2026-10-11", "40.00", "Expenses:Shopping:Amazon"),
            # income / transfers / review: never spending
            row("2026-10-01", "-500.00", "Income:Salary", "income"),
            row("2026-10-02", "75.00", None, "transfer"),
            row("2026-10-03", "60.00", None, "review"),
            # investment rows
            {"date": "2026-10-15", "amount": "1000.00",
             "category": None, "kind": "investment", "pending": False,
             "inv_kind": "purchase", "security": "Target 2055"},
            {"date": "2026-10-16", "amount": "-900.00",
             "category": None, "kind": "investment", "pending": False,
             "inv_kind": "sale", "security": "Target 2055"},
            {"date": "2026-10-17", "amount": "250.00",
             "category": None, "kind": "investment", "pending": False,
             "inv_kind": "contribution", "security": None},
            {"date": "2026-10-18", "amount": "12.50",
             "category": None, "kind": "investment", "pending": False,
             "inv_kind": "expense", "security": None},
        ]

    def test_expense_bucketing_and_subcategory_top_level(self):
        s = views.spending_summary(self._rows())
        names = [c["name"] for c in s["categories"]]
        self.assertEqual(names, ["Groceries", "Auto", "Shopping"])
        g = s["categories"][0]
        self.assertEqual(g["total"], "150.00")
        self.assertEqual(g["series"]["2026-09"], "100.00")
        self.assertEqual(g["series"]["2026-10"], "50.00")
        self.assertEqual(len(g["rows"]), 2)
        # the sub-category row keeps its full path in the detail
        sh = s["categories"][2]
        self.assertEqual(sh["rows"][0]["category"], "Expenses:Shopping:Amazon")

    def test_investment_toggle(self):
        s0 = views.spending_summary(self._rows())
        self.assertTrue(all(not c["name"].startswith("Investments:")
                            for c in s0["categories"]))
        s1 = views.spending_summary(self._rows(), include_investments=True)
        names = [c["name"] for c in s1["categories"]]
        # only purchase + fee are spending: sale and contribution excluded
        self.assertIn("Investments:Target 2055", names)
        self.assertIn("Investments:Unknown", names)
        inv = [c for c in s1["categories"]
               if c["name"] == "Investments:Target 2055"][0]
        self.assertEqual(inv["total"], "1000.00")

    def test_window_is_data_driven_and_zero_filled(self):
        s = views.spending_summary(self._rows(), months=3)
        self.assertEqual(s["months"], ["2026-08", "2026-09", "2026-10"])
        g = s["categories"][0]
        self.assertEqual(g["series"]["2026-08"], "0")

    def test_empty(self):
        s = views.spending_summary([])
        self.assertEqual(s, {"months": [], "categories": [],
                             "prior_year": {}})

    # --- the year-over-year overlay -------------------------------------
    #
    # The overlay exists so the monthly trend can answer "is this
    # November normal for me?" — and it can only do that honestly by
    # omitting months whose prior year has no data. A hole in the record
    # is not a $0 month (see the gap rule in spend_pace): zero-filling
    # the missing year would draw a line down to nothing and call it
    # history.

    def _two_years_with_a_gap(self):
        """Prior year Aug–Nov 2025, gap Dec 2025–Jun 2026, current Jul–Nov 2026.

        Shaped like the real record: a short first tail of months, a hole
        where nothing was synced, then dense recent data.
        """
        return [
            row("2025-08-10", "10.00", "Expenses:Groceries"),
            row("2025-09-05", "20.00", "Expenses:Auto"),
            row("2025-09-20", "5.00", "Expenses:Groceries"),
            row("2025-11-11", "1.00", "Expenses:Groceries"),
            # not spending: never counted, in the window or out of it
            row("2025-11-15", "-900.00", "Income:Salary", "income"),
            row("2025-11-16", "40.00", None, "transfer"),
            row("2025-11-17", "30.00", "Expenses:Auto", "pending",
                pending=True),
            # current year: Jul and Oct have rows, Dec–Jun has none
            row("2026-07-01", "30.00", "Expenses:Groceries"),
            row("2026-08-01", "40.00", "Expenses:Groceries"),
            row("2026-09-01", "50.00", "Expenses:Auto"),
            row("2026-10-01", "60.00", "Expenses:Auto"),
            row("2026-11-01", "70.00", "Expenses:Groceries"),
        ]

    def test_prior_year_covers_only_the_overlapping_months(self):
        s = views.spending_summary(self._two_years_with_a_gap(), months=12)
        # window is Dec 2025 – Nov 2026; last year exists for Aug, Sep
        # and Nov 2025 only, and each total is that month's expenses
        self.assertEqual(s["prior_year"], {
            "2026-08": {"total": "10.00"},
            "2026-09": {"total": "25.00"},
            "2026-11": {"total": "1.00"},
        })
        # window order, so the payload is byte-stable for a given input
        self.assertEqual(list(s["prior_year"]),
                         ["2026-08", "2026-09", "2026-11"])

    def test_prior_year_omits_gap_months_rather_than_zero_filling(self):
        s = views.spending_summary(self._two_years_with_a_gap(), months=12)
        # Oct 2026 has spending but Oct 2025 has none: the bucket
        # zero-fills its own series, the overlay says nothing at all
        self.assertIn("2026-10", s["months"])
        self.assertNotIn("2026-10", s["prior_year"])
        self.assertEqual([c["series"]["2026-10"] for c in s["categories"]],
                         ["0", "60.00"])
        # and the months inside the hole have no prior year either
        for ym in ("2025-12", "2026-01", "2026-06", "2026-07"):
            self.assertNotIn(ym, s["prior_year"])

    def test_prior_year_empty_when_history_is_shorter_than_a_year(self):
        self.assertEqual(views.spending_summary(self._rows())["prior_year"],
                         {})
        s = views.spending_summary(self._two_years_with_a_gap(), months=3)
        # window Sep–Nov 2026: Sep and Nov have prior-year data, Oct does not
        self.assertEqual(s["prior_year"], {"2026-09": {"total": "25.00"},
                                           "2026-11": {"total": "1.00"}})

    def test_prior_year_pairs_the_same_calendar_month_across_the_year(self):
        rows = [
            row("2024-12-31", "7.00", "Expenses:Groceries"),
            row("2025-01-05", "8.00", "Expenses:Groceries"),
            row("2025-12-31", "9.00", "Expenses:Auto"),
            row("2026-01-05", "11.00", "Expenses:Auto"),
        ]
        s = views.spending_summary(rows, months=3)
        self.assertEqual(s["months"], ["2025-11", "2025-12", "2026-01"])
        # Dec 2025 reaches back to Dec 2024, Jan 2026 to Jan 2025 — the
        # year decrements, the month does not shift
        self.assertEqual(s["prior_year"], {"2025-12": {"total": "7.00"},
                                           "2026-01": {"total": "8.00"}})

    def test_prior_year_follows_the_investment_toggle(self):
        rows = [
            {"date": "2025-10-15", "amount": "1000.00", "category": None,
             "kind": "investment", "pending": False, "inv_kind": "purchase",
             "security": "Target 2055"},
            {"date": "2025-10-16", "amount": "-900.00", "category": None,
             "kind": "investment", "pending": False, "inv_kind": "sale",
             "security": "Target 2055"},
            row("2025-10-20", "5.00", "Expenses:Groceries"),
            row("2026-10-20", "7.00", "Expenses:Groceries"),
        ]
        off = views.spending_summary(rows, months=12)
        self.assertEqual(off["prior_year"], {"2026-10": {"total": "5.00"}})
        on = views.spending_summary(rows, months=12,
                                    include_investments=True)
        # purchases count as spending when the toggle is on, sales never do
        self.assertEqual(on["prior_year"], {"2026-10": {"total": "1005.00"}})

    def test_prior_year_is_pure_and_byte_stable(self):
        rows = self._two_years_with_a_gap()
        a = json.dumps(views.spending_summary(rows, months=12), sort_keys=True)
        b = json.dumps(views.spending_summary(list(reversed(rows)),
                                              months=12), sort_keys=True)
        self.assertEqual(a, b)


class PartialMonthTests(unittest.TestCase):
    def test_same_period_comparison(self):
        rows = [
            # Oct 1-5
            {"date": "2026-10-03", "amount": "100.00", "kind": "expense",
             "category": "Expenses:Groceries"},
            {"date": "2026-10-20", "amount": "500.00", "kind": "expense",
             "category": "Expenses:Groceries"},  # after day 5: excluded
            {"date": "2026-10-04", "amount": "200.00", "kind": "income",
             "category": "Income:Salary"},
            # Nov 1-5
            {"date": "2026-11-02", "amount": "300.00", "kind": "expense",
             "category": "Expenses:Groceries"},
            {"date": "2026-11-05", "amount": "90.00", "kind": "expense",
             "category": "Expenses:Auto"},
            {"date": "2026-11-05", "amount": "1800.00", "kind": "income",
             "category": "Income:Salary"},
        ]
        p = views.partial_month(rows)
        self.assertEqual(p["month"], "2026-11")
        self.assertEqual(p["day"], 5)
        self.assertEqual(p["days"], 30)
        self.assertEqual(p["spent"], "390.00")
        self.assertEqual(p["income"], "1800.00")
        self.assertEqual(p["prev_spent"], "100.00")   # Oct through day 5 only
        self.assertEqual(p["prev_income"], "200.00")

    def test_year_boundary(self):
        rows = [
            {"date": "2025-12-01", "amount": "10.00", "kind": "expense",
             "category": "Expenses:Auto"},
            {"date": "2025-12-15", "amount": "99.00", "kind": "expense",
             "category": "Expenses:Auto"},  # after day 2: excluded
            {"date": "2026-01-02", "amount": "20.00", "kind": "expense",
             "category": "Expenses:Auto"},
        ]
        p = views.partial_month(rows)
        self.assertEqual(p["month"], "2026-01")
        self.assertEqual(p["day"], 2)
        self.assertEqual(p["prev_spent"], "10.00")  # Dec through day 2

    def test_empty(self):
        self.assertIsNone(views.partial_month([]))


class PortfolioAllocationTests(unittest.TestCase):
    def test_net_cost_per_security(self):
        rows = [
            {"date": "2026-09-01", "amount": "1000.00", "kind": "investment",
             "inv_kind": "purchase", "security": "Fund A"},
            {"date": "2026-10-01", "amount": "500.00", "kind": "investment",
             "inv_kind": "purchase", "security": "Fund B"},
            {"date": "2026-10-05", "amount": "-300.00", "kind": "investment",
             "inv_kind": "sale", "security": "Fund A"},
        ]
        out = views.portfolio_allocation(rows)
        self.assertEqual(out, [
            {"security": "Fund A", "net_cost": "700.00"},
            {"security": "Fund B", "net_cost": "500.00"},
        ])

    def test_excluded_kinds(self):
        rows = [
            {"date": "2026-09-01", "amount": "100.00", "kind": "investment",
             "inv_kind": "contribution", "security": None},
            {"date": "2026-09-02", "amount": "50.00", "kind": "investment",
             "inv_kind": "sweep-in", "security": "Money Market"},
            {"date": "2026-09-03", "amount": "10.00", "kind": "investment",
             "inv_kind": "expense", "security": None},
            {"date": "2026-09-04", "amount": "20.00", "kind": "expense",
             "inv_kind": None, "security": None},
        ]
        self.assertEqual(views.portfolio_allocation(rows), [])

    def test_zero_net_dropped(self):
        rows = [
            {"date": "2026-09-01", "amount": "100.00", "kind": "investment",
             "inv_kind": "purchase", "security": "Fund A"},
            {"date": "2026-10-01", "amount": "-100.00", "kind": "investment",
             "inv_kind": "sale", "security": "Fund A"},
        ]
        self.assertEqual(views.portfolio_allocation(rows), [])


# --- credit card status (synthetic fixtures only — Rule 1) -------------------
#
# "Test Bank" / "TB Card" are not institutions, and no figure below is
# copied from real data. Rule 1 bars amounts from this repository but
# scripts/leakcheck.py only matches identifier *shapes*, so a fixture
# number has to be checked against the raw log by hand: these match no
# balance and no transaction amount in it. They are kept artificial —
# round, or a made-up cent value — so a regression in the arithmetic
# reads as wrong rather than as merely plausible.

CARD_PATH = "Liabilities:CreditCard:test"


def cc_acct(id, name="Test Card", type="credit", institution="Test Bank",
            path=CARD_PATH, mapped=True):
    """An account brief in the shape engine.status() returns."""
    return {"id": id, "name": name, "type": type, "mask": "0000",
            "institution": institution, "path": path, "mapped": mapped}


def cc_snap(account_id, balance, fetched_at):
    """A raw balance-snapshot record (rawlog.all_snapshots shape)."""
    return {"account_id": account_id, "balance": balance,
            "fetched_at": fetched_at}


def cc_pay(account_id, date, amount="-250.00", kind="transfer",
           pending=False, path=CARD_PATH, id="pay1"):
    """A categorized derived row (categorized.json shape)."""
    return {"id": id, "date": date, "amount": amount, "kind": kind,
            "pending": pending, "account_id": account_id,
            "account_path": path, "category": None}


class CreditCardStatusTests(unittest.TestCase):
    def test_credit_card_paying_down_with_both_dates(self):
        snaps = [cc_snap("c1", "740.00", "2026-10-15T09:00:00Z"),
                 cc_snap("c1", "412.75", "2026-11-14T09:00:00Z")]
        rows = [cc_pay("c1", "2026-11-02", "-327.25")]
        out = views.credit_card_status([cc_acct("c1")], snaps, rows)
        self.assertEqual(len(out), 1)
        e = out[0]
        self.assertEqual(e["balance"], "412.75")
        self.assertEqual(e["as_of"], "2026-11-14")
        self.assertEqual(e["prev"], {"balance": "740.00",
                                     "as_of": "2026-10-15"})
        self.assertEqual(e["delta"], "-327.25")
        self.assertEqual(e["reading"], "paying_down")
        self.assertEqual(e["last_payment"], {"date": "2026-11-02",
                                             "days_since": 12})

    def test_credit_card_growing(self):
        snaps = [cc_snap("c1", "412.75", "2026-11-01T09:00:00Z"),
                 cc_snap("c1", "740.00", "2026-11-14T09:00:00Z")]
        e = views.credit_card_status([cc_acct("c1")], snaps, [])[0]
        self.assertEqual(e["delta"], "327.25")
        self.assertEqual(e["reading"], "growing")
        self.assertIsNone(e["last_payment"])

    def test_credit_card_unchanged(self):
        snaps = [cc_snap("c1", "412.75", "2026-11-01T09:00:00Z"),
                 cc_snap("c1", "412.75", "2026-11-14T09:00:00Z")]
        e = views.credit_card_status([cc_acct("c1")], snaps, [])[0]
        self.assertEqual(e["delta"], "0.00")
        self.assertEqual(e["reading"], "unchanged")

    def test_credit_card_same_day_resyncs_collapse_to_latest_per_day(self):
        # three syncs on the 14th are one day of history: the day's LAST
        # snapshot is "now", and the comparison day is the latest
        # snapshot strictly before it (the 9th, not the 14th)
        snaps = [cc_snap("c1", "600.00", "2026-11-09T08:00:00Z"),
                 cc_snap("c1", "560.00", "2026-11-14T07:00:00Z"),
                 cc_snap("c1", "540.00", "2026-11-14T12:00:00Z"),
                 cc_snap("c1", "520.00", "2026-11-14T18:00:00Z")]
        e = views.credit_card_status([cc_acct("c1")], snaps, [])[0]
        self.assertEqual(e["balance"], "520.00")
        self.assertEqual(e["as_of"], "2026-11-14")
        self.assertEqual(e["prev"], {"balance": "600.00",
                                     "as_of": "2026-11-09"})
        self.assertEqual(e["delta"], "-80.00")
        self.assertEqual(e["reading"], "paying_down")

    def test_credit_card_single_snapshot_day_has_no_prev_trend(self):
        # the honest empty state: one snapshot day means no comparison,
        # so no delta and no reading — never a fabricated trend
        snaps = [cc_snap("c1", "412.75", "2026-11-14T09:00:00Z"),
                 cc_snap("c1", "530.00", "2026-11-14T18:00:00Z")]
        e = views.credit_card_status([cc_acct("c1")], snaps, [])[0]
        self.assertEqual(e["balance"], "530.00")
        self.assertEqual(e["as_of"], "2026-11-14")
        self.assertIsNone(e["prev"])
        self.assertIsNone(e["delta"])
        self.assertIsNone(e["reading"])

    def test_credit_card_no_snapshots_yields_balance_none(self):
        # a credit account the balance feed has never reported on is
        # still represented, so the UI can say so
        out = views.credit_card_status([cc_acct("c1")], [], [])
        self.assertEqual(len(out), 1)
        e = out[0]
        self.assertIsNone(e["balance"])
        self.assertIsNone(e["as_of"])
        self.assertIsNone(e["prev"])
        self.assertIsNone(e["reading"])
        self.assertIsNone(e["last_payment"])

    def test_credit_card_snapshot_without_balance_is_not_read_as_zero(self):
        # a torn snapshot record (no balance field) carries no
        # information: the view falls back to the last record that
        # reported one rather than inventing a zero
        snaps = [cc_snap("c1", "412.75", "2026-11-14T09:00:00Z"),
                 {"account_id": "c1", "fetched_at": "2026-11-15T09:00:00Z"}]
        e = views.credit_card_status([cc_acct("c1")], snaps, [])[0]
        self.assertEqual(e["balance"], "412.75")
        self.assertEqual(e["as_of"], "2026-11-14")
        self.assertIsNone(e["prev"])
        # and a card whose only snapshot is torn has no balance at all
        torn = views.credit_card_status(
            [cc_acct("c1")],
            [{"account_id": "c1", "fetched_at": "2026-11-15T09:00:00Z"}], [])[0]
        self.assertIsNone(torn["balance"])
        self.assertIsNone(torn["as_of"])

    def test_credit_card_days_since_crosses_month_boundary(self):
        snaps = [cc_snap("c1", "100.00", "2026-11-02T09:00:00Z")]
        rows = [cc_pay("c1", "2026-10-20", "-100.00")]
        e = views.credit_card_status([cc_acct("c1")], snaps, rows)[0]
        self.assertEqual(e["last_payment"], {"date": "2026-10-20",
                                             "days_since": 13})

    def test_credit_card_days_since_same_day_is_zero(self):
        snaps = [cc_snap("c1", "100.00", "2026-11-14T09:00:00Z")]
        rows = [cc_pay("c1", "2026-11-14", "-100.00")]
        e = views.credit_card_status([cc_acct("c1")], snaps, rows)[0]
        self.assertEqual(e["last_payment"]["days_since"], 0)

    def test_credit_card_no_payment_rows_yields_last_payment_none(self):
        snaps = [cc_snap("c1", "100.00", "2026-11-14T09:00:00Z")]
        e = views.credit_card_status([cc_acct("c1")], snaps, [])[0]
        self.assertIsNone(e["last_payment"])

    def test_credit_card_pending_positive_and_expense_rows_are_not_payments(self):
        snaps = [cc_snap("c1", "100.00", "2026-11-14T09:00:00Z")]
        rows = [
            # pending: not posted yet
            cc_pay("c1", "2026-11-10", "-90.00", pending=True, id="p0"),
            # positive transfer: money OUT of the card (a charge routed
            # as a transfer), not a payment
            cc_pay("c1", "2026-11-09", "80.00", id="p1"),
            # negative but an expense: a rule-matched refund, excluded
            # by construction (kind is expense, not transfer)
            cc_pay("c1", "2026-11-08", "-70.00", kind="expense", id="p2"),
            # negative transfer on a non-liability path: not this card
            cc_pay("c1", "2026-11-07", "-60.00", id="p3",
                   path="Assets:Bank:test:checking"),
            # a row for a different account
            cc_pay("c9", "2026-11-13", "-50.00", id="p4"),
        ]
        e = views.credit_card_status([cc_acct("c1")], snaps, rows)[0]
        self.assertIsNone(e["last_payment"])
        # and the one row that DOES qualify wins over the noise
        rows.append(cc_pay("c1", "2026-11-05", "-40.00",
                           kind="transfer-paired", id="p5"))
        e = views.credit_card_status([cc_acct("c1")], snaps, rows)[0]
        self.assertEqual(e["last_payment"], {"date": "2026-11-05",
                                             "days_since": 9})

    def test_credit_card_newest_payment_wins_regardless_of_row_order(self):
        snaps = [cc_snap("c1", "100.00", "2026-11-14T09:00:00Z")]
        rows = [cc_pay("c1", "2026-11-11", "-20.00", id="older"),
                cc_pay("c1", "2026-11-12", "-30.00", id="newer")]
        forward = views.credit_card_status([cc_acct("c1")], snaps, rows)
        backward = views.credit_card_status([cc_acct("c1")], snaps,
                                            list(reversed(rows)))
        self.assertEqual(forward[0]["last_payment"]["date"], "2026-11-12")
        self.assertEqual(forward, backward)

    def test_credit_card_excludes_other_types_and_unmapped(self):
        accounts = [
            cc_acct("c1"),
            cc_acct("d1", name="Test Checking", type="depository",
                    path="Assets:Bank:test:checking"),
            cc_acct("i1", name="Test Brokerage", type="investment",
                    path="Assets:Investments:test:brokerage"),
            cc_acct("u1", name="Unmapped Card", mapped=False, path=None),
        ]
        snaps = [cc_snap(a["id"], "100.00", "2026-11-14T09:00:00Z")
                 for a in accounts]
        out = views.credit_card_status(accounts, snaps, [])
        self.assertEqual([e["account_id"] for e in out], ["c1"])

    def test_credit_card_sorted_by_balance_magnitude_then_name(self):
        accounts = [cc_acct("c1", name="Beta Card"),
                    cc_acct("c2", name="Alpha Card")]
        snaps = [cc_snap("c1", "120.00", "2026-11-14T09:00:00Z"),
                 cc_snap("c2", "900.00", "2026-11-14T09:00:00Z")]
        out = views.credit_card_status(accounts, snaps, [])
        self.assertEqual([e["account_id"] for e in out], ["c2", "c1"])
        # a card with no snapshot at all sorts last, not first
        out2 = views.credit_card_status(
            accounts + [cc_acct("c3", name="Zulu Card")], snaps, [])
        self.assertEqual([e["account_id"] for e in out2], ["c2", "c1", "c3"])

    def test_credit_card_is_byte_stable(self):
        accounts = [cc_acct("c1"), cc_acct("c2", name="Other Card")]
        snaps = [cc_snap("c1", "740.00", "2026-10-15T09:00:00Z"),
                 cc_snap("c1", "412.75", "2026-11-14T09:00:00Z"),
                 cc_snap("c2", "50.00", "2026-11-13T09:00:00Z")]
        rows = [cc_pay("c1", "2026-11-02", "-327.25")]
        a = json.dumps(views.credit_card_status(accounts, snaps, rows),
                       sort_keys=True)
        b = json.dumps(views.credit_card_status(accounts, snaps, rows),
                       sort_keys=True)
        self.assertEqual(a, b)

    def test_credit_card_empty_inputs(self):
        self.assertEqual(views.credit_card_status([], [], []), [])


def pace_rows(*pairs):
    """(date, amount) pairs -> categorized expense rows, one per pair."""
    return [row(d, a, "Expenses:Groceries") for d, a in pairs]


class PaceTests(unittest.TestCase):
    """spend_pace: the budget-lite projection and its two baselines.

    Synthetic throughout (Rule 1) — invented months, invented round
    amounts, nothing read out of ``out/`` or ``data/``.
    """

    # --- the projection itself -----------------------------------------

    def test_projection_scales_day_to_full_month(self):
        rows = pace_rows(("2026-11-04", "120.00"),
                         ("2026-11-10", "180.00"))
        p = views.spend_pace(rows)
        self.assertEqual(p["month"], "2026-11")
        self.assertEqual(p["day"], 10)
        self.assertEqual(p["days"], 30)
        self.assertEqual(p["spent"], "300.00")
        # 300.00 in 10 of 30 days projects to 900.00 at the same rate
        self.assertEqual(p["projected"], "900.00")

    def test_leap_year_february_projection(self):
        # 2028 is a leap year: day 10 of 29, not of 28
        rows = pace_rows(("2028-02-10", "100.00"))
        p = views.spend_pace(rows)
        self.assertEqual((p["day"], p["days"]), (10, 29))
        self.assertEqual(p["projected"], "290.00")   # 100.00 * 29 / 10
        # 2000 is a leap year (divisible by 400), 2100 is not (by 100 only)
        self.assertEqual(views.spend_pace(
            pace_rows(("2000-02-10", "100.00")))["days"], 29)
        self.assertEqual(views.spend_pace(
            pace_rows(("2100-02-10", "100.00")))["days"], 28)
        self.assertEqual(views.spend_pace(
            pace_rows(("2026-02-10", "100.00")))["projected"], "280.00")

    def test_full_month_projects_to_itself(self):
        # day == days: the projection is the month's own total, and it is
        # still labelled a projection rather than passed off as final
        rows = pace_rows(("2026-11-30", "300.00"))
        p = views.spend_pace(rows)
        self.assertEqual((p["day"], p["days"]), (30, 30))
        self.assertEqual(p["projected"], "300.00")

    def test_pending_rows_do_not_move_the_projection(self):
        rows = pace_rows(("2026-11-10", "300.00"))
        # a pending charge dated later would drag day 10 out to day 28 and
        # add 500.00 of spending if it were counted
        rows.append(row("2026-11-28", "500.00", "Expenses:Groceries",
                        "pending", pending=True))
        p = views.spend_pace(rows)
        self.assertEqual(p["day"], 10)
        self.assertEqual(p["spent"], "300.00")
        self.assertEqual(p["projected"], "900.00")

    # --- baselines: presence, gaps, and honest absence ------------------

    def test_year_boundary_baselines_cross_the_year(self):
        rows = pace_rows(
            ("2026-01-15", "300.00"),    # current partial month: day 15 of 31
            ("2025-01-20", "400.00"),    # the same month last year
            ("2025-10-05", "200.00"),    # the three months before January,
            ("2025-11-05", "300.00"),    # all of them in the prior year
            ("2025-12-05", "400.00"),
        )
        p = views.spend_pace(rows)
        self.assertEqual(p["month"], "2026-01")
        self.assertEqual(p["projected"], "620.00")   # 300.00 * 31 / 15
        self.assertEqual(p["yoy"]["month"], "2025-01")
        self.assertEqual(p["yoy"]["total"], "400.00")
        self.assertEqual(p["yoy"]["delta_pct"], "55.0")     # 620 vs 400
        self.assertEqual(p["yoy"]["direction"], "above")
        self.assertEqual(p["avg3"]["months"],
                         ["2025-10", "2025-11", "2025-12"])
        self.assertEqual(p["avg3"]["months_used"],
                         ["2025-10", "2025-11", "2025-12"])
        self.assertEqual(p["avg3"]["average"], "300.00")
        self.assertEqual(p["avg3"]["delta_pct"], "106.7")   # 620 vs 300
        self.assertEqual(p["avg3"]["direction"], "above")

    def test_no_history_month_still_projects(self):
        # the first month ever synced: there is nothing to compare against,
        # so the signal says so instead of fabricating a baseline
        rows = pace_rows(("2026-11-10", "300.00"))
        p = views.spend_pace(rows)
        self.assertEqual(p["projected"], "900.00")
        self.assertIsNone(p["yoy"])
        self.assertIsNone(p["avg3"])

    def test_all_zero_history_absent_months_are_not_averaged_as_zero(self):
        # the Dec-2025–Jun-2026 shape: the months before the current one
        # hold no rows at all. Averaging them as $0 would report a $0
        # baseline and call the current month a runaway.
        rows = pace_rows(("2026-07-10", "300.00"))
        p = views.spend_pace(rows)
        self.assertIsNone(p["avg3"])
        self.assertIsNone(p["yoy"])
        self.assertEqual(p["days"], 31)
        self.assertEqual(p["projected"], "930.00")   # 300.00 * 31 / 10

    def test_gap_month_is_excluded_from_the_average(self):
        rows = pace_rows(
            ("2026-11-10", "300.00"),    # projected 900.00
            ("2026-08-05", "200.00"),
            # September has no rows at all: a data gap, not a $0 month
            ("2026-10-05", "400.00"),
        )
        p = views.spend_pace(rows)
        self.assertEqual(p["avg3"]["months"],
                         ["2026-08", "2026-09", "2026-10"])
        self.assertEqual(p["avg3"]["months_used"], ["2026-08", "2026-10"])
        self.assertEqual(p["avg3"]["average"], "300.00")    # (200 + 400) / 2
        self.assertEqual(p["avg3"]["delta_pct"], "200.0")   # 900 vs 300
        self.assertEqual(p["avg3"]["direction"], "above")

    def test_month_with_rows_but_no_expense_is_a_real_zero(self):
        rows = pace_rows(("2026-11-10", "300.00"))
        # August has a payroll row and no spending: present in the data,
        # so it counts as a genuine $0 month rather than a gap
        rows.append(row("2026-08-01", "-1000.00", "Income:Salary", "income"))
        p = views.spend_pace(rows)
        self.assertEqual(p["avg3"]["months_used"], ["2026-08"])
        self.assertEqual(p["avg3"]["average"], "0.00")
        # zero baseline with a positive projection: above, no ratio to quote
        self.assertEqual(p["avg3"]["direction"], "above")
        self.assertIsNone(p["avg3"]["delta_pct"])

    def test_zero_projected_against_zero_baseline_is_in_line(self):
        rows = [row("2026-10-01", "-500.00", "Income:Salary", "income"),
                row("2026-11-10", "-5.00", "Income:Refunds", "income")]
        p = views.spend_pace(rows)
        self.assertEqual(p["spent"], "0")
        self.assertEqual(p["projected"], "0.00")
        self.assertEqual(p["avg3"]["average"], "0.00")
        self.assertIsNone(p["avg3"]["delta_pct"])
        self.assertEqual(p["avg3"]["direction"], "in_line")

    # --- the ±10% band -------------------------------------------------

    def test_direction_bands_around_ten_percent(self):
        # one prior month with data, 100.00 of spending, so the baseline is
        # exactly 100.00 and each percentage is readable by hand.
        # Current month: day 15 of 30, so projected = spent * 2.
        base = pace_rows(("2026-10-05", "100.00"))
        for spent, projected, pct, direction in [
            ("60.00", "120.00", "20.0", "above"),
            ("55.00", "110.00", "10.0", "in_line"),   # exactly +10 is in line
            ("50.00", "100.00", "0.0", "in_line"),
            ("45.00", "90.00", "-10.0", "in_line"),   # exactly -10 is in line
            ("44.00", "88.00", "-12.0", "below"),
        ]:
            with self.subTest(spent=spent):
                p = views.spend_pace(base + pace_rows(("2026-11-15", spent)))
                self.assertEqual(p["projected"], projected)
                self.assertEqual(p["avg3"]["average"], "100.00")
                self.assertEqual(p["avg3"]["delta_pct"], pct)
                self.assertEqual(p["avg3"]["direction"], direction)

    # --- purity ---------------------------------------------------------

    def test_pure_and_byte_stable(self):
        rows = pace_rows(("2026-11-10", "300.00"),
                         ("2026-10-05", "200.00"),
                         ("2026-09-05", "150.00"),
                         ("2025-11-05", "175.00"))
        a = json.dumps(views.spend_pace(rows), sort_keys=True)
        b = json.dumps(views.spend_pace(rows), sort_keys=True)
        c = json.dumps(views.spend_pace(list(reversed(rows))), sort_keys=True)
        self.assertEqual(a, b)
        self.assertEqual(a, c)

    def test_empty_input_returns_none(self):
        self.assertIsNone(views.spend_pace([]))
        # a store whose only rows are pending has no present to speak for
        self.assertIsNone(views.spend_pace(
            [row("2026-11-10", "50.00", "Expenses:Groceries", "pending",
                 pending=True)]))

    def test_malformed_date_declines_rather_than_raising(self):
        # partial_month tolerates a date that is not a real day of a real
        # month (it only compares and indexes), but the projection divides
        # by the day and asks monthrange for the month. Neither may turn
        # /dashboard into a 500 the neighbouring views survive.
        for bad in ("2026-11-00",   # day 00 -> would divide by zero
                    "2026-00-05"):  # month 00 -> monthrange would raise
            with self.subTest(date=bad):
                self.assertIsNotNone(views.partial_month(
                    [row(bad, "10.00", "Expenses:Groceries")]))
                self.assertIsNone(views.spend_pace(
                    [row(bad, "10.00", "Expenses:Groceries")]))
        # a malformed row that is not the newest does not blind the view:
        # the newest good date still decides the present (its day is <=
        # the newest day, so partial_month folds it in as it always has --
        # amount 0.00 here keeps this assertion about the guard alone)
        mixed = pace_rows(("2026-11-10", "300.00"))
        mixed.append(row("2026-11-00", "0.00", "Expenses:Groceries"))
        self.assertEqual(views.spend_pace(mixed)["projected"], "900.00")
