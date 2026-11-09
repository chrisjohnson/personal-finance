"""Recipe tests: sign convention, offsets, rule matching, investment kinds.

All data synthetic (Rule 1). Investment cases use the shared reference map's
own kind ids.
"""

import unittest
from decimal import Decimal

from beangulp_plaid import recipes


def tx(amount, **kw):
    base = {
        "transaction_id": "T1", "date": "2026-11-03", "amount": amount,
        "name": "Some Store", "account_id": "A1",
        "iso_currency_code": "USD",
    }
    base.update(kw)
    return base


class DepositoryTests(unittest.TestCase):
    def test_outflow_asset_defaults_to_expense(self):
        b = recipes.recipe_depository(tx("84.12"), "Assets:Bank:Checking", [])
        self.assertEqual(b.postings[0].account, "Assets:Bank:Checking")
        self.assertEqual(b.postings[0].amount, Decimal("-84.12"))
        self.assertEqual(b.postings[1].account, "Expenses:Uncategorized")

    def test_inflow_asset_defaults_to_income(self):
        b = recipes.recipe_depository(tx("-2150.00"), "Assets:Bank:Checking", [])
        self.assertEqual(b.postings[0].amount, Decimal("2150.00"))
        self.assertEqual(b.postings[1].account, "Income:Uncategorized")

    def test_liability_payment_goes_to_clearing(self):
        # Card payment: plaid amount negative (debt down) -> primary positive.
        b = recipes.recipe_depository(tx("-100.00"), "Liabilities:CreditCard", [])
        self.assertEqual(b.postings[0].amount, Decimal("100.00"))
        self.assertEqual(b.postings[1].account, "Assets:Clearing:Plaid")

    def test_liability_accrual_goes_to_interest(self):
        b = recipes.recipe_depository(tx("3.50"), "Liabilities:CreditCard", [])
        self.assertEqual(b.postings[0].amount, Decimal("-3.50"))
        self.assertEqual(b.postings[1].account, "Expenses:Interest")

    def test_transfer_offsets_to_intransit(self):
        t = tx("500.00", transaction_type="TRANSFER",
               payments=[{"payment_reference_number": "WR123"}])
        b = recipes.recipe_depository(t, "Assets:Bank:Checking", [])
        self.assertEqual(b.intransit, "Assets:InTransit:WR123")
        self.assertEqual(b.postings[1].account, "Assets:InTransit:WR123")

    def test_transfer_without_reference_is_unmatched(self):
        t = tx("500.00", transaction_type="TRANSFER")
        b = recipes.recipe_depository(t, "Assets:Bank:Checking", [])
        self.assertEqual(b.intransit, "Assets:InTransit:Unmatched")

    def test_rule_match_wins_over_default(self):
        rules = [
            {"name": "first", "match": "nomatch", "account": "Expenses:A"},
            {"name": "grocery", "match": "market", "account": "Expenses:Groceries"},
        ]
        b = recipes.recipe_depository(tx("10.00", name="Corner Market"),
                                      "Assets:Bank:Checking", rules)
        self.assertEqual(b.rule, "grocery")
        self.assertEqual(b.postings[1].account, "Expenses:Groceries")

    def test_rule_match_is_case_insensitive(self):
        rules = [{"name": "r", "match": "payroll", "account": "Income:Payroll"}]
        b = recipes.recipe_depository(tx("-100.00", name="ACME PAYROLL"),
                                      "Assets:Bank:Checking", rules)
        self.assertEqual(b.postings[1].account, "Income:Payroll")

    def test_bad_regex_fails_loudly(self):
        with self.assertRaises(ValueError):
            recipes.recipe_depository(tx("1"), "Assets:X",
                                      [{"name": "bad", "match": "(", "account": "E"}])

    def test_every_block_nets_to_zero(self):
        for amount in ("84.12", "-2150.00", "-100.00", "3.50"):
            b = recipes.recipe_depository(tx(amount), "Assets:Bank:Checking", [])
            total = sum((p.amount or 0) for p in b.postings)
            self.assertEqual(total, Decimal("0"), f"amount {amount}")


class InvestmentTests(unittest.TestCase):
    ACCT = "Assets:Investments:B"

    def test_cash_dividend(self):
        t = tx("-25.00", type="cash", subtype="dividend",
               investments=[{"symbol": "AIXF"}])
        b = recipes.recipe_investment(t, self.ACCT, [])
        self.assertEqual(b.kind, "income-dividend")
        self.assertEqual(b.postings[0].amount, Decimal("25.00"))
        self.assertEqual(b.postings[1].account, "Income:Investments:Dividends")

    def test_fee(self):
        t = tx("12.00", type="fee", subtype="account fee",
               investments=[{"symbol": "AIXF"}])
        b = recipes.recipe_investment(t, self.ACCT, [])
        self.assertEqual(b.kind, "expense")
        self.assertEqual(b.postings[1].account, "Expenses:Investments:Fees")

    def test_purchase_books_position(self):
        t = tx("1500.00", type="buy", subtype="buy",
               investments=[{"symbol": "AIXF", "quantity": 10, "price": 150.0}])
        b = recipes.recipe_investment(t, self.ACCT, [])
        self.assertEqual(b.kind, "purchase")
        self.assertEqual(b.postings[0].amount, Decimal("-1500.00"))
        # positions live under the account path (positions + cash per
        # account, per the documented account tree)
        self.assertEqual(b.postings[1].account, "Assets:Investments:B:Positions:AIXF")
        self.assertEqual(b.postings[1].units, "10 AIXF @ 150 USD")

    def test_sale_books_negative_position(self):
        t = tx("-1600.00", type="sell", subtype="sell",
               investments=[{"symbol": "AIXF", "quantity": 10, "price": 160.0}])
        b = recipes.recipe_investment(t, self.ACCT, [])
        self.assertEqual(b.kind, "sale")
        self.assertEqual(b.postings[0].amount, Decimal("1600.00"))
        self.assertEqual(b.postings[1].units, "-10 AIXF @ 160 USD")

    def test_reinvested_dividend_has_no_cash_leg(self):
        t = tx("0", type="cash", subtype="dividend reinvestment",
               investments=[{"symbol": "AIXF", "quantity": 1, "price": 25.0}])
        b = recipes.recipe_investment(t, self.ACCT, [])
        self.assertEqual(b.kind, "income-dividend")
        accounts = [p.account for p in b.postings]
        self.assertNotIn(self.ACCT, accounts)  # no cash moved
        self.assertEqual(b.postings[1].account, "Income:Investments:Dividends")
        self.assertEqual(b.postings[1].amount, Decimal("-25.00"))
        self.assertEqual(b.postings[0].units, "1 AIXF @ 25 USD")

    def test_cancel_is_skipped_not_guessed(self):
        t = tx("0", type="cancel", subtype=None,
               investments=[{"symbol": "AIXF"}])
        b = recipes.recipe_investment(t, self.ACCT, [])
        self.assertTrue(b.skip)
        self.assertEqual(b.kind, "ignore")

    def test_dispatch_uses_account_type(self):
        t = tx("-25.00", type="cash", subtype="dividend",
               investments=[{"symbol": "AIXF"}])
        b = recipes.recipe_for(t, self.ACCT, "investment", [])
        self.assertEqual(b.kind, "income-dividend")
        b2 = recipes.recipe_for(tx("25.00"), "Assets:Bank:Checking",
                                "depository", [])
        self.assertIsNone(b2.kind)


class InvestmentLiveShapeTests(unittest.TestCase):
    """Live-verified Vanguard shapes (2026-11): sweeps and DRIPs."""
    ACCT = "Assets:Investments:V:Roth"

    def test_sweep_in_books_cash_to_position(self):
        # sweep in: cash out of the cash balance into the MMF position;
        # payload reports quantity 0, price 1, amount = cash
        t = tx("269.00", name="Sweep in", type="cash", subtype="withdrawal",
               investments=[{"symbol": "Fed-Money-Mkt-Fd",
                             "quantity": 0, "price": 1}])
        b = recipes.recipe_investment(t, self.ACCT, [])
        self.assertEqual(b.kind, "sweep-in")
        self.assertEqual(b.postings[0].account, self.ACCT)
        self.assertEqual(b.postings[0].amount, Decimal("-269.00"))
        self.assertEqual(b.postings[1].units, "269 FED_MONEY_MKT_FD @ 1 USD")

    def test_sweep_out_books_position_to_cash(self):
        t = tx("-539.12", name="Sweep out", type="cash", subtype="deposit",
               investments=[{"symbol": "Fed-Money-Mkt-Fd",
                             "quantity": 0, "price": 1}])
        b = recipes.recipe_investment(t, self.ACCT, [])
        self.assertEqual(b.kind, "sweep-out")
        self.assertEqual(b.postings[0].amount, Decimal("539.12"))
        self.assertEqual(b.postings[1].units,
                         "-539.12 FED_MONEY_MKT_FD @ 1 USD")

    def test_drip_books_no_cash_leg(self):
        # Vanguard reports a DRIP as buy/buy named "Reinvestment"; the quirk
        # remaps it to a reinvested dividend: position up, income leg, no
        # cash posting (no cash moved).
        t = tx("5.97", name="Reinvestment", type="buy", subtype="buy",
               investments=[{"symbol": "Vanguard-Total-Intl-Stk",
                             "quantity": 0.315, "price": 18.94}])
        b = recipes.recipe_investment(t, self.ACCT, [])
        self.assertEqual(b.kind, "income-dividend")
        accounts = [p.account for p in b.postings]
        self.assertNotIn(self.ACCT, accounts)
        self.assertEqual(b.postings[1].account, "Income:Investments:Dividends")
        self.assertEqual(b.postings[1].amount, Decimal("-5.97"))

    def test_conversion_in_out_go_to_clearing(self):
        tin = recipes.recipe_investment(
            tx("-538.65", name="Conversion (incoming)",
               type="cash", subtype="deposit",
               investments=[{"symbol": "X", "quantity": 0, "price": 1}]),
            self.ACCT, [])
        tout = recipes.recipe_investment(
            tx("538.65", name="Conversion (outgoing)",
               type="cash", subtype="withdrawal",
               investments=[{"symbol": "X", "quantity": 0, "price": 1}]),
            "Assets:Investments:V:Rollover", [])
        self.assertEqual(tin.kind, "contribution")
        self.assertEqual(tout.kind, "withdrawal")
        for b in (tin, tout):
            self.assertEqual(b.postings[1].account, "Assets:Clearing:Plaid")


if __name__ == "__main__":
    unittest.main()
