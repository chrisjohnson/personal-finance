"""Phase 3 views: cash flow by month, net worth from balance snapshots."""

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
        self.assertEqual([p["total"] for p in pts], ["100", "300", "310"])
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

    def test_empty(self):
        self.assertEqual(views.networth_series([], {}), [])


if __name__ == "__main__":
    unittest.main()
