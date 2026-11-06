"""Render tests: self-contained output, provenance, assertions, reporting.

All data synthetic (Rule 1).
"""

import unittest

from beangulp_plaid import render


def tx(txn_id, amount, date="2026-11-03", **kw):
    base = {
        "transaction_id": txn_id, "date": date, "amount": amount,
        "name": "Some Store", "account_id": "A1",
        "iso_currency_code": "USD",
    }
    base.update(kw)
    return base


BRIEFS = {"A1": {"name": "Checking", "mask": "1234", "type": "depository",
                 "subtype": "checking", "balance": "1000.00", "currency": "USD"},
          "A2": {"name": "Card", "mask": "5678", "type": "credit",
                 "subtype": "credit card", "balance": "-50.00", "currency": "USD"}}

META = {
    "endpoint": "transactions/sync", "item_id": "ITEM1", "env": "sandbox",
    "start": "2026-11-03", "end": "2026-11-05",
    "fetched_at": "2026-11-05T00:00:00Z", "request_id": "req-1",
    "cursor_before": "c1", "cursor_after": "c2",
}

RULES = [{"name": "grocery", "match": "market", "account": "Expenses:Groceries"}]


class RenderTests(unittest.TestCase):
    def render(self, transactions, balances=None, mappings=None):
        return render.render_bean(
            transactions, BRIEFS, mappings or {}, RULES,
            balances if balances is not None else
            {"A1": ("Assets:Bank:Checking", "1000.00", "USD")},
            META,
        )

    def test_opens_cover_every_account_used(self):
        text, _ = self.render([
            tx("T1", "84.12", name="Corner Market"),
            tx("T2", "-100.00", account_id="A2"),
        ], mappings={"A1": "Assets:Bank:Checking", "A2": "Liabilities:CreditCard"})
        for acct in ("Assets:Bank:Checking", "Expenses:Groceries",
                     "Liabilities:CreditCard", "Assets:Clearing:Plaid"):
            self.assertIn(f"open {acct}", text, f"missing open for {acct}")

    def test_provenance_key_and_link(self):
        text, _ = self.render([tx("abc-123.X_y", "10.00")])
        self.assertIn('plaid-txn-id: "abc-123.X_y"', text)
        self.assertIn("^plaid-abc-123.X_y", text)

    def test_unsafe_link_id_gets_key_only(self):
        text, _ = self.render([tx("has:colon", "10.00")])
        self.assertIn('plaid-txn-id: "has:colon"', text)
        self.assertNotIn("^plaid-has", text)

    def test_pending_rows_excluded_and_counted(self):
        text, report = self.render([
            tx("T1", "10.00"),
            tx("T2", "20.00", pending=True),
        ])
        self.assertIn("T1", text)
        self.assertNotIn("T2", text)
        self.assertEqual(report.pending, 1)
        self.assertEqual(report.posted, 1)

    def test_balance_comment_by_default_no_assertion(self):
        # Partial slice: balance shown as a comment, no assertion directive.
        text, _ = self.render([tx("T1", "10.00")],
                              balances={"A1": ("Assets:Bank:Checking", "1000.00", "USD")})
        self.assertIn("; bank balance", text)
        self.assertIn("Assets:Bank:Checking 1000.00 USD", text)
        self.assertNotIn(" balance Assets:Bank:Checking 1000.00 USD", text)

    def test_balance_assertion_when_opted_in(self):
        meta = dict(META, assert_balances=True)
        text, _ = render.render_bean(
            [tx("T1", "10.00")], BRIEFS, {}, RULES,
            {"A1": ("Assets:Bank:Checking", "1000.00", "USD")}, meta)
        self.assertIn(" balance Assets:Bank:Checking 1000.00 USD", text)

    def test_matched_transfers_not_flagged(self):
        t_out = tx("T1", "500.00", transaction_type="TRANSFER",
                   payments=[{"payment_reference_number": "WR1"}])
        t_in = tx("T2", "-500.00", account_id="A2", transaction_type="TRANSFER",
                  payments=[{"payment_reference_number": "WR1"}])
        _, report = self.render([t_out, t_in],
                                mappings={"A1": "Assets:Bank:Checking",
                                          "A2": "Assets:Bank:Savings"})
        self.assertEqual(report.one_sided_transfers, [])

    def test_one_sided_transfer_flagged(self):
        t_out = tx("T1", "500.00", transaction_type="TRANSFER",
                   payments=[{"payment_reference_number": "WR1"}])
        _, report = self.render([t_out], mappings={"A1": "Assets:Bank:Checking"})
        self.assertEqual(report.one_sided_transfers, ["Assets:InTransit:WR1"])

    def test_unruled_payee_reported(self):
        _, report = self.render([tx("T1", "10.00", name="Mystery Vendor")])
        self.assertEqual(report.unrulled, ["Mystery Vendor"])

    def test_rulled_payee_not_reported(self):
        _, report = self.render([tx("T1", "10.00", name="Corner Market")])
        self.assertEqual(report.unrulled, [])

    def test_no_post_kind_skipped_and_reported(self):
        t = tx("T1", "0", type="cancel", account_id="A3",
               investments=[{"symbol": "AIXF"}])
        briefs = dict(BRIEFS, A3={"name": "Brokerage", "mask": "9999",
                                  "type": "investment", "subtype": "brokerage",
                                  "balance": "5.00", "currency": "USD"})
        text, report = render.render_bean(
            [t], briefs, {"A3": "Assets:Investments:B"}, RULES, {}, META)
        self.assertNotIn("T1", text.split("; sign-convention")[1])
        self.assertEqual(report.skipped_kinds, ["T1 (ignore)"])
        self.assertEqual(report.posted, 0)

    def test_bad_amount_raises(self):
        with self.assertRaises(ValueError):
            self.render([tx("T1", "not-a-number")])

    def test_exact_decimals_no_float_drift(self):
        text, _ = self.render([tx("T1", "0.1"), tx("T2", "0.2")])
        self.assertIn("-0.10 USD", text)
        self.assertIn("-0.20 USD", text)
        self.assertNotIn("0.100000", text)

    def test_header_carries_provenance(self):
        text, _ = self.render([tx("T1", "10.00")])
        for needle in ("item=ITEM1", "env=sandbox", "req-1",
                       "c1 -> c2", "transactions/sync"):
            self.assertIn(needle, text.splitlines()[1] + text.splitlines()[2] +
                          text.splitlines()[3])


if __name__ == "__main__":
    unittest.main()
