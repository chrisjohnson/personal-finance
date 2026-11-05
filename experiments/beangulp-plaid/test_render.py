"""Offline tests for the Beancount renderer. Synthetic data only.

Run with:  python3 -m unittest -v   (or: python3 test_render.py)
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import plaid_beangulp as pb  # noqa: E402


SYNTHETIC_TXS = [
    {
        "transaction_id": "synthetic-txn-1",
        "account_id": "acct-1",
        "date": "2026-11-01",
        "amount": "-100.00",
        "name": "SYNTHETIC PAYCHECK DEPOSIT",
        "pending": False,
        "iso_currency_code": "USD",
    },
    {
        "transaction_id": "synthetic-txn-2",
        "account_id": "acct-1",
        "date": "2026-11-02",
        "amount": "42.10",
        "name": 'SYNTHETIC STORE "SALES"',
        "pending": False,
        "iso_currency_code": "USD",
    },
    {
        "transaction_id": "synthetic-txn-3",
        "account_id": "acct-1",
        "date": "2026-11-03",
        "amount": "5.00",
        "name": "SYNTHETIC PENDING",
        "pending": True,
        "iso_currency_code": "USD",
    },
]

BRIEFS = {
    "acct-1": {"name": "Synthetic Checking", "mask": "1234",
               "type": "depository", "subtype": "checking"},
}

META = {
    "endpoint": "transactions/get",
    "item_id": "synthetic-item",
    "env": "sandbox",
    "start": "2026-11-01",
    "end": "2026-11-05",
    "fetched_at": "2026-11-05T00:00:00Z",
    "request_id": "synthetic-request",
}


class RenderBeanTest(unittest.TestCase):
    def setUp(self):
        # Point the account map at a temp file so the test is hermetic.
        self._tmp = tempfile.TemporaryDirectory()
        self._saved_map = pb.ACCOUNTS_MAP_FILE
        pb.ACCOUNTS_MAP_FILE = Path(self._tmp.name) / "accounts.json"

    def tearDown(self):
        pb.ACCOUNTS_MAP_FILE = self._saved_map
        self._tmp.cleanup()

    def _render(self, txs=None, briefs=None):
        return pb.render_bean(txs or SYNTHETIC_TXS, briefs or BRIEFS, META)

    def test_deposit_flips_positive_on_asset(self):
        text, _ = self._render()
        self.assertIn('2026-11-01 * "SYNTHETIC PAYCHECK DEPOSIT"', text)
        self.assertIn("Assets:Unmapped:depository-1234  100.00 USD", text)
        self.assertIn("Income:Uncategorized", text)

    def test_withdrawal_flips_negative_on_asset(self):
        text, _ = self._render()
        self.assertIn("Assets:Unmapped:depository-1234  -42.10 USD", text)
        self.assertIn("Expenses:Uncategorized", text)

    def test_quotes_are_escaped(self):
        text, _ = self._render()
        self.assertIn('SYNTHETIC STORE \\"SALES\\"', text)

    def test_pending_rows_skipped_and_counted(self):
        _, skipped = self._render()
        self.assertEqual(skipped, 1)
        text, _ = self._render()
        self.assertNotIn("SYNTHETIC PENDING", text)

    def test_provenance_header(self):
        text, _ = self._render()
        for needle in ("source: plaid transactions/get", "item=synthetic-item",
                       "env=sandbox", "request-id: synthetic-request"):
            self.assertIn(needle, text)

    def test_links_carry_plaid_transaction_id(self):
        # The full id always lives in a key (link tokens cannot contain ':').
        text, _ = self._render()
        self.assertIn('plaid-txn-id: "synthetic-txn-1"', text)
        self.assertIn('plaid-txn-id: "synthetic-txn-2"', text)
        self.assertIn("^plaid-synthetic-txn-1", text)

    def test_key_and_link_precede_postings(self):
        # Beancount 3.x rejects keys/links after the first posting.
        text, _ = self._render()
        lines = text.split("\n")
        i = next(i for i, l in enumerate(lines) if l.startswith("2026-11-01 *"))
        self.assertIn("plaid-txn-id:", lines[i + 1])
        self.assertTrue(lines[i + 2].startswith("  ^plaid-"), lines[i + 2])
        self.assertIn("USD", lines[i + 3])

    def test_opens_declare_all_used_accounts(self):
        text, _ = self._render()
        lines = text.split("\n")
        opens = {l.split()[2] for l in lines if l.startswith("2026-11-01 open ")}
        self.assertIn("Assets:Unmapped:depository-1234", opens)
        self.assertIn("Income:Uncategorized", opens)
        self.assertIn("Expenses:Uncategorized", opens)

    def test_unsafe_id_still_kept_in_key(self):
        txs = [{**SYNTHETIC_TXS[0], "transaction_id": "weird:id/with:stuff"}]
        text, _ = self._render(txs=txs)
        self.assertIn('plaid-txn-id: "weird:id/with:stuff"', text)
        self.assertNotIn("^", text.split("\n\n", 1)[1])

    def test_account_map_wins_over_fallback(self):
        pb.ACCOUNTS_MAP_FILE.write_text(
            json.dumps({"acct-1": "Assets:Bank:Checking"}) + "\n")
        text, _ = self._render()
        self.assertIn("Assets:Bank:Checking  100.00 USD", text)
        self.assertNotIn("Assets:Unmapped", text)

    def test_zero_amount_is_expense_side(self):
        txs = [{**SYNTHETIC_TXS[1], "transaction_id": "synthetic-txn-4", "amount": "0.00"}]
        text, _ = self._render(txs=txs)
        self.assertIn("Assets:Unmapped:depository-1234  0.00 USD", text)
        self.assertIn("Expenses:Uncategorized", text)

    def _liability_tx(self, txn_id, amount):
        return {
            "transaction_id": txn_id,
            "account_id": "acct-liab",
            "date": "2026-11-04",
            "amount": amount,
            "name": "SYNTHETIC LOAN ROW",
            "pending": False,
            "iso_currency_code": "USD",
        }

    def _liability_body(self, amount):
        # Body only (skip the comment header, which mentions payee names).
        txs = [self._liability_tx("synthetic-liab-x", amount)]
        briefs = {"acct-liab": {"name": "Synth Loan", "mask": "3000",
                                "type": "loan", "subtype": "mortgage"}}
        pb.ACCOUNTS_MAP_FILE.write_text(json.dumps({"acct-liab": "Liabilities:Mortgage"}))
        text, _ = pb.render_bean(txs, briefs, META)
        return text.split("\n\n", 1)[1]

    def test_liability_payment_offsets_to_clearing(self):
        # Plaid: payment is negative (debt down). Beancount: liability gets a
        # positive (credit) posting, cash side parked in a clearing account.
        body = self._liability_body("-532.00")
        self.assertIn("Liabilities:Mortgage  532.00 USD", body)
        self.assertIn("Assets:Clearing:Plaid", body)
        self.assertNotIn("Expenses:Uncategorized", body)

    def test_liability_accrual_offsets_to_interest(self):
        # Plaid: interest charge is positive (debt up). Beancount: liability
        # gets a negative posting, expense side is interest.
        body = self._liability_body("23.00")
        self.assertIn("Liabilities:Mortgage  -23.00 USD", body)
        self.assertIn("Expenses:Interest", body)


if __name__ == "__main__":
    unittest.main()
