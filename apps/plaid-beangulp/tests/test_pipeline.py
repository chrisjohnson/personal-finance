"""The derived layer: recompute from raw log + config, determinism,
transfer pairing, credit-card semantics, the recompute-property."""

import tempfile
import unittest
from pathlib import Path

from beangulp_plaid import config, pipeline, rawlog, state


def _tx(tid, date, name, amount, acct):
    return {"transaction_id": tid, "date": date, "name": name,
            "amount": amount, "account_id": acct, "iso_currency_code": "USD"}


class PipelineIsolated(unittest.TestCase):
    """Every test runs against a throwaway OUT/STATE/CONFIG dir — the app's
    real data stores are never touched (operating protocol, tier 3)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pf-pipeline-")
        self.tmp = Path(self._tmp.name)
        # Isolate EVERY app data store — a test must never touch the real
        # config/state/out (operating protocol, tier 3).
        self._old = (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR,
                     config.ACCOUNTS_MAP_FILE, config.RULES_FILE)
        config.OUT_DIR = self.tmp / "out"
        config.STATE_DIR = self.tmp / "state"
        config.CONFIG_DIR = self.tmp / "config"
        config.ACCOUNTS_MAP_FILE = config.CONFIG_DIR / "accounts.json"
        config.RULES_FILE = config.CONFIG_DIR / "rules.json"

        st = state._empty("sandbox")
        st["items"]["itemA"] = {
            "access_token": "t", "institution": "Test Bank",
            "accounts": {
                "acc1": {"name": "Test Bank - Checking", "type": "depository",
                         "subtype": "checking", "mask": "1111",
                         "balance": "1000.00", "currency": "USD"},
                "acc2": {"name": "Test Bank - Savings", "type": "depository",
                         "subtype": "savings", "mask": "2222",
                         "balance": "2000.00", "currency": "USD"},
                "card1": {"name": "Test Bank - Card", "type": "credit",
                          "subtype": "credit_card", "mask": "3333",
                          "balance": "500.00", "currency": "USD"},
            },
        }
        state.save_state("sandbox", st)
        config.save_account_map({
            "acc1": "Assets:Bank:test:checking",
            "acc2": "Assets:Bank:test:savings",
            "card1": "Liabilities:CreditCard:test",
        })

    def tearDown(self):
        (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR,
         config.ACCOUNTS_MAP_FILE, config.RULES_FILE) = self._old
        self._tmp.cleanup()

    def _seed(self, *txs, user_rules=()):
        config.save_rules(list(user_rules))
        rawlog.append_batch("sandbox", "itemA",
                            {"request_id": "r", "added": list(txs),
                             "modified": [], "removed": []},
                            endpoint="transactions/sync")

    def _ledger(self):
        return (config.OUT_DIR / "derived" / "sandbox" / "ledger.bean").read_text()

    # --- the recompute property -------------------------------------------------

    def test_recompute_is_deterministic_and_noop_stable(self):
        self._seed(_tx("t1", "2026-11-01", "Kroger", "85.20", "acc1"))
        r1 = pipeline.recompute("sandbox")
        r2 = pipeline.recompute("sandbox")
        self.assertEqual(r1["hash"], r2["hash"])
        self.assertFalse(r2["changed"])

    def test_rule_change_recomputes_whole_history(self):
        self._seed(
            _tx("t1", "2026-11-01", "Kroger", "85.20", "acc1"),
            _tx("t2", "2026-11-02", "Kroger", "10.00", "acc1"),
        )
        r1 = pipeline.recompute("sandbox")
        # a user rule to a *different* account must reshape the whole ledger
        config.save_rules([{"name": "grocery", "match": "kroger",
                            "account": "Expenses:Custom"}])
        r2 = pipeline.recompute("sandbox")
        self.assertNotEqual(r1["hash"], r2["hash"])
        ledger = self._ledger()
        self.assertEqual(ledger.count("Expenses:Custom  "), 2)  # both rows

    def test_account_map_change_recomputes_whole_history(self):
        self._seed(_tx("t1", "2026-11-01", "Kroger", "85.20", "acc1"))
        pipeline.recompute("sandbox")
        m = config.load_account_map()
        m["acc1"] = "Assets:Bank:test:main"
        config.save_account_map(m)
        r = pipeline.recompute("sandbox")
        self.assertIn("Assets:Bank:test:main", self._ledger())
        self.assertTrue(r["changed"])

    # --- rules: priority, amount bounds, review queue -----------------------------

    def test_user_rule_shadows_default(self):
        self._seed(_tx("t1", "2026-11-01", "Kroger", "85.20", "acc1"),
                   user_rules=[{"name": "user-grocer", "match": "kroger",
                                "account": "Expenses:Custom"}])
        pipeline.recompute("sandbox")
        self.assertIn("Expenses:Custom", self._ledger())
        self.assertNotIn("Expenses:Groceries", self._ledger())

    def test_amount_bound_splits_one_merchant(self):
        self._seed(
            _tx("t1", "2026-11-01", "Marathon", "9.50", "acc1"),
            _tx("t2", "2026-11-02", "Marathon", "42.10", "acc1"),
        )
        pipeline.recompute("sandbox")
        ledger = self._ledger()
        self.assertIn("Expenses:Convenience  9.50", ledger)
        self.assertIn("Expenses:Gas  42.10", ledger)

    def test_unmatched_row_goes_to_review_not_silently_guessed(self):
        self._seed(_tx("t1", "2026-11-01", "Zelle: SOME PERSON", "75.00", "acc1"))
        r = pipeline.recompute("sandbox")
        self.assertEqual(r["review"], 1)
        self.assertIn("Expenses:Uncategorized", self._ledger())

    # --- transfers ------------------------------------------------------------------

    def test_transfer_pair_renders_directly_without_clearing(self):
        self._seed(
            _tx("t1", "2026-11-03", "FUNDS TRANSFER DB", "500.00", "acc1"),
            _tx("t2", "2026-11-03", "FUNDS TRANSFER CR", "-500.00", "acc2"),
        )
        r = pipeline.recompute("sandbox")
        self.assertEqual(r["transfers_paired"], 1)
        self.assertEqual(r["transfers_unpaired"], 0)
        ledger = self._ledger()
        self.assertIn("plaid-txn-pair", ledger)
        # the header comment may name the account; no posting may use it
        import re
        self.assertIsNone(re.search(r"^\s+Assets:InTransit", ledger, re.M))

    def test_unpaired_leg_goes_to_intransit_and_reported(self):
        self._seed(_tx("t1", "2026-11-03", "FUNDS TRANSFER DB", "500.00", "acc1"))
        r = pipeline.recompute("sandbox")
        self.assertEqual(r["transfers_unpaired"], 1)
        self.assertIn("Assets:InTransit", self._ledger())

    def test_unpairable_debit_does_not_block_group(self):
        # A $250 card payment from weeks earlier shares the amount group with
        # a same-day $250 internal transfer pair. The old greedy loop broke
        # the whole group on the card payment; the pair must still form.
        self._seed(
            _tx("t1", "2026-08-21", "CREDIT CARD AUTOPAY", "250.00", "acc1"),
            _tx("t2", "2026-09-09", "FUNDS TRANSFER DB", "250.00", "acc1"),
            _tx("t3", "2026-09-09", "FUNDS TRANSFER CR", "-250.00", "acc2"),
        )
        r = pipeline.recompute("sandbox")
        self.assertEqual(r["transfers_paired"], 1)
        self.assertEqual(r["transfers_unpaired"], 1)  # the card payment
        self.assertIn("Liabilities:CreditCard  250.00 USD", self._ledger())

    def test_pair_across_one_day_gap(self):
        self._seed(
            _tx("t1", "2026-11-03", "FUNDS TRANSFER DB", "500.00", "acc1"),
            _tx("t2", "2026-11-04", "FUNDS TRANSFER CR", "-500.00", "acc2"),
        )
        r = pipeline.recompute("sandbox")
        self.assertEqual(r["transfers_paired"], 1)

    # --- credit-card semantics --------------------------------------------------------

    def test_card_purchase_books_expense_against_card_liability(self):
        self._seed(_tx("t1", "2026-11-01", "Target", "50.00", "card1"),
                   user_rules=[{"name": "target", "match": "target",
                                "account": "Expenses:Shopping"}])
        pipeline.recompute("sandbox")
        ledger = self._ledger()
        self.assertIn("Expenses:Shopping  50.00 USD", ledger)
        self.assertIn("Liabilities:CreditCard:test  -50.00 USD", ledger)

    def test_card_payment_is_a_transfer_not_an_expense(self):
        # A payment from checking to the card: the generic default rule
        # targets Liabilities:CreditCard, so it renders as a transfer.
        self._seed(_tx("t1", "2026-11-05", "CREDIT CARD ONLINE PAYMENT",
                       "300.00", "acc1"))
        r = pipeline.recompute("sandbox")
        ledger = self._ledger()
        # the generic default rule targets the bare card account
        self.assertIn("Liabilities:CreditCard  300.00 USD", ledger)
        self.assertNotIn("Expenses:",
                         ledger.split("CREDIT CARD ONLINE PAYMENT")[1]
                         .split("\n\n")[0])
        self.assertEqual(r["review"], 0)

    # --- ledger integrity ----------------------------------------------------------------

    def test_every_transaction_nets_to_zero(self):
        import re
        from decimal import Decimal
        self._seed(
            _tx("t1", "2026-11-01", "Kroger", "85.20", "acc1"),
            _tx("t2", "2026-11-03", "FUNDS TRANSFER DB", "500.00", "acc1"),
            _tx("t3", "2026-11-03", "FUNDS TRANSFER CR", "-500.00", "acc2"),
            _tx("t4", "2026-11-04", "ACME CORP PAYROLL", "-2500.00", "acc1"),
        )
        pipeline.recompute("sandbox")
        blocks = [b for b in self._ledger().split("\n\n")
                  if re.search(r"^\d{4}-\d{2}-\d{2} \*", b, re.M)]
        self.assertTrue(blocks)
        for b in blocks:
            total = sum((Decimal(m) for m in re.findall(
                r"^\s+\S[^\s]*\s+(-?[\d.]+) USD$", b, re.M)), Decimal(0))
            self.assertEqual(total, Decimal("0"), f"unbalanced block:\n{b}")


if __name__ == "__main__":
    unittest.main()
