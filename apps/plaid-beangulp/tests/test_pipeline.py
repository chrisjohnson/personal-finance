"""The derived layer: recompute from raw log + config, determinism,
transfer pairing, credit-card semantics, the recompute-property."""

import json
import re
import tempfile
from decimal import Decimal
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
                     config.ACCOUNTS_MAP_FILE, config.RULES_FILE,
                     config.PAIRS_FILE)
        config.OUT_DIR = self.tmp / "out"
        config.STATE_DIR = self.tmp / "state"
        config.CONFIG_DIR = self.tmp / "config"
        config.ACCOUNTS_MAP_FILE = config.CONFIG_DIR / "accounts.json"
        config.RULES_FILE = config.CONFIG_DIR / "rules.json"
        config.PAIRS_FILE = config.CONFIG_DIR / "pairs.json"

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
         config.ACCOUNTS_MAP_FILE, config.RULES_FILE,
         config.PAIRS_FILE) = self._old
        self._tmp.cleanup()

    def _acct_total(self, path):
        """Algebraic sum of all postings to ``path`` in the ledger."""
        total = Decimal(0)
        for line in self._ledger().splitlines():
            m = re.match(rf"^\s+{re.escape(path)}\s+(-?[\d.]+) USD$", line)
            if m:
                total += Decimal(m.group(1))
        return total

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

    # --- manual transfer resolutions (config/pairs.json) ---------------------

    def test_manual_pair_bridges_date_gap(self):
        # 4-day gap: the automatic matcher (max 2) leaves both legs open
        self._seed(
            _tx("t1", "2026-11-01", "FUNDS TRANSFER DB", "500.00", "acc1"),
            _tx("t2", "2026-11-05", "FUNDS TRANSFER CR", "-500.00", "acc2"),
        )
        r1 = pipeline.recompute("sandbox")
        self.assertEqual(r1["transfers_unpaired"], 2)
        # the user judges them one transfer
        config.save_pairs({"manual_pairs": [["t1", "t2"]], "one_sided": []})
        r2 = pipeline.recompute("sandbox")
        self.assertEqual(r2["transfers_paired"], 1)
        self.assertEqual(r2["transfers_unpaired"], 0)
        self.assertIn("plaid-txn-pair", self._ledger())

    def test_manual_pair_order_independent(self):
        self._seed(
            _tx("t1", "2026-11-01", "FUNDS TRANSFER DB", "500.00", "acc1"),
            _tx("t2", "2026-11-05", "FUNDS TRANSFER CR", "-500.00", "acc2"),
        )
        pipeline.recompute("sandbox")
        config.save_pairs({"manual_pairs": [["t2", "t1"]], "one_sided": []})
        r = pipeline.recompute("sandbox")
        self.assertEqual(r["transfers_paired"], 1)
        # direction is normalized: the outflow leg is the debit
        self.assertIn('Assets:Bank:test:checking  -500.00 USD', self._ledger())

    def test_manual_pair_ignored_when_auto_matched(self):
        self._seed(
            _tx("t1", "2026-11-03", "FUNDS TRANSFER DB", "500.00", "acc1"),
            _tx("t2", "2026-11-03", "FUNDS TRANSFER CR", "-500.00", "acc2"),
        )
        config.save_pairs({"manual_pairs": [["t1", "t2"]], "one_sided": []})
        r = pipeline.recompute("sandbox")
        self.assertEqual(r["transfers_paired"], 1)
        self.assertEqual(r["transfers_unpaired"], 0)

    def test_one_sided_acknowledged_reported_separately(self):
        self._seed(_tx("t1", "2026-11-03", "FAMILY FUNDS TRANSFER",
                       "120.00", "acc1"))
        r1 = pipeline.recompute("sandbox")
        self.assertEqual(r1["transfers_unpaired"], 1)
        config.save_pairs({"manual_pairs": [], "one_sided": ["t1"]})
        r2 = pipeline.recompute("sandbox")
        self.assertEqual(r2["transfers_unpaired"], 0)
        self.assertEqual(r2["transfers_one_sided"], 1)
        doc = json.loads(
            (config.OUT_DIR / "derived" / "sandbox" / "categorized.json")
            .read_text())
        self.assertEqual([l["id"] for l in doc["one_sided_transfers"]],
                         ["t1"])
        self.assertNotIn("t1",
                         [l["id"] for l in doc["unpaired_transfers"]])
        # it still renders through InTransit — the ledger is unchanged
        self.assertIn("Assets:InTransit", self._ledger())

    def test_self_transfer_leg_is_not_unpaired(self):
        # a sweep rule pointing at the leg's own account: the leg nets to
        # zero by construction, so it is closed, not an open unpaired leg
        self._seed(
            _tx("t1", "2026-11-01", "MMF SWEEP PURCHASE", "100.00", "acc1"),
            user_rules=[{"name": "self-sweep", "match": "MMF SWEEP",
                         "account": "Assets:Bank:test:checking"}])
        r = pipeline.recompute("sandbox")
        self.assertEqual(r["transfers_unpaired"], 0)
        # still posted: −100/+100 on the same account in the ledger
        ledger = self._ledger()
        self.assertIn("Assets:Bank:test:checking  -100.00 USD", ledger)
        self.assertIn("Assets:Bank:test:checking  100.00 USD", ledger)

    def test_pairs_config_change_recomputes(self):
        self._seed(
            _tx("t1", "2026-11-01", "FUNDS TRANSFER DB", "500.00", "acc1"),
            _tx("t2", "2026-11-05", "FUNDS TRANSFER CR", "-500.00", "acc2"),
        )
        r1 = pipeline.recompute("sandbox")
        config.save_pairs({"manual_pairs": [["t1", "t2"]], "one_sided": []})
        r2 = pipeline.recompute("sandbox")
        self.assertNotEqual(r1["hash"], r2["hash"])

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

# --- opening balances (derived from raw balance snapshots) ------------------------


class OpeningBalanceTests(PipelineIsolated):
    """The opening-balance policy: for each mapped account with a raw
    balance snapshot, post the exact delta that reconciles the ledger to
    the reported balance. Pure function of raw data; a backfill
    re-derives it."""

    def _snap(self, acct, balance, ts="2026-11-05T00:00:00Z", sid=None):
        rawlog.append_batch("sandbox", "itemA", {},
                            endpoint="accounts/get (balance snapshots)",
                            snapshots=[{
                                "record_type": "balance_snapshot",
                                "snapshot_id": sid or f"snap-{acct}-{ts}",
                                "account_id": acct,
                                "balance": balance,
                                "currency": "USD",
                                "fetched_at": ts,
                            }])

    def test_opening_derived_and_reconciles_asset(self):
        self._seed(_tx("t1", "2026-11-01", "Kroger", "85.20", "acc1"),
                   _tx("t2", "2026-11-02", "ACME CORP PAYROLL", "-2500.00", "acc1"))
        # reported 1500.00; window activity net = -2414.80 -> opening = 3914.80
        self._snap("acc1", "1500.00")
        r = pipeline.recompute("sandbox")
        self.assertEqual(len(r["openings"]), 1)
        self.assertEqual(self._acct_total("Assets:Bank:test:checking"),
                         Decimal("1500.00"))
        led = self._ledger()
        self.assertIn('opening balance (derived) Assets:Bank:test:checking', led)
        self.assertIn("Equity:Opening-Balance", led)
        self.assertIn('balance-snapshot: "snap-acc1-2026-11-05T00:00:00Z"', led)
        # window-start date = first activity date
        self.assertIn("2026-11-01 * \"opening balance (derived)", led)
        # deterministic: recompute is byte-stable with snapshots present
        r2 = pipeline.recompute("sandbox")
        self.assertEqual(r["hash"], r2["hash"])
        self.assertFalse(r2["changed"])

    def test_opening_derived_for_liability(self):
        self._seed(_tx("c1", "2026-11-01", "Kroger Card", "100.00", "card1"),
                   _tx("c2", "2026-11-03", "CARD PAYMENT", "-300.00", "card1"))
        # reported 500.00 owed; window net = -200.00 -> opening = 700.00
        self._snap("card1", "500.00")
        pipeline.recompute("sandbox")
        # beancount algebraic balance of a liability = -amount owed
        self.assertEqual(self._acct_total("Liabilities:CreditCard:test"),
                         Decimal("-500.00"))

    def test_opening_rederives_on_backfill_shift(self):
        # window Aug..Nov, reported 1500 -> opening O1
        self._seed(_tx("t1", "2026-11-01", "Kroger", "85.20", "acc1"))
        self._snap("acc1", "1500.00")
        r1 = pipeline.recompute("sandbox")
        open1 = [o for o in r1["openings"] if o["path"] == "Assets:Bank:test:checking"]
        # now a CSV backfill extends the window with older activity
        rawlog.append_batch("sandbox", "itemA",
                            {"request_id": "r2",
                             "added": [_tx("t0", "2026-08-15", "Old Store", "500.00", "acc1")],
                             "modified": [], "removed": []},
                            endpoint="transactions/get")
        r2 = pipeline.recompute("sandbox")
        open2 = [o for o in r2["openings"] if o["path"] == "Assets:Bank:test:checking"]
        self.assertEqual(len(open2), 1)
        # the older outflow 500 now sits inside the window, so the
        # opening (pre-window state) grows by exactly 500
        self.assertEqual(Decimal(open2[0]["amount"]),
                         Decimal(open1[0]["amount"]) + Decimal("500.00"))
        # ...and the window start moves to the older date
        self.assertEqual(open2[0]["date"], "2026-08-15")
        # final reconciled balance is unchanged
        self.assertEqual(self._acct_total("Assets:Bank:test:checking"),
                         Decimal("1500.00"))

    def test_latest_snapshot_wins(self):
        self._seed(_tx("t1", "2026-11-01", "Kroger", "85.20", "acc1"))
        self._snap("acc1", "1500.00", ts="2026-11-05T00:00:00Z")
        self._snap("acc1", "1600.00", ts="2026-11-06T00:00:00Z")
        pipeline.recompute("sandbox")
        self.assertEqual(self._acct_total("Assets:Bank:test:checking"),
                         Decimal("1600.00"))

    def test_no_opening_when_already_reconciles(self):
        self._seed(_tx("t1", "2026-11-01", "Kroger", "85.20", "acc1"))
        self._snap("acc1", "-85.20")
        r = pipeline.recompute("sandbox")
        self.assertEqual(len(r["openings"]), 0)
        self.assertNotIn("opening balance (derived)", self._ledger())
        self.assertNotIn("  Equity:Opening-Balance  ", self._ledger())

    def test_sanity_warning_on_implausible_opening(self):
        self._seed(_tx("t1", "2026-11-01", "Kroger", "85.20", "acc1"))
        self._snap("acc1", "10000.00")  # ~117x the window activity
        r = pipeline.recompute("sandbox")
        self.assertEqual(len(r["opening_warnings"]), 1)
        self.assertIn("implausible opening", r["opening_warnings"][0])

    def test_unmapped_account_gets_no_opening(self):
        self._seed(_tx("t1", "2026-11-01", "Kroger", "85.20", "acc2"))
        # acc2 IS mapped in setUp; map it to nothing via a fresh unmapped id
        self._snap("acc2", "2000.00")
        # acc2 is mapped -> it gets an opening; an unmapped account must not.
        # Add a truly unmapped account snapshot:
        st = state.load_state("sandbox")
        st["items"]["itemA"]["accounts"]["accX"] = {
            "name": "X", "type": "depository", "subtype": "checking",
            "mask": "9999", "balance": "1.00", "currency": "USD"}
        state.save_state("sandbox", st)
        self._snap("accX", "123.00")
        r = pipeline.recompute("sandbox")
        paths = [o["path"] for o in r["openings"]]
        self.assertNotIn("Assets:Unmapped:9999", paths)


class LiabilityFallbackTests(PipelineIsolated):
    """Unmatched card activity: inflows are payment legs (transfers);
    outflows are purchases/fees -> review + Expenses:Uncategorized,
    never Expenses:Interest, never a transfer (no pairing pool)."""

    def test_card_purchase_goes_to_review_not_interest(self):
        self._seed(_tx("c1", "2026-11-01", "STARLINK INTERNET", "125.00", "card1"))
        pipeline.recompute("sandbox")
        doc = (config.OUT_DIR / "derived" / "sandbox" / "categorized.json").read_text()
        import json
        rows = {r["id"]: r for r in json.loads(doc)["rows"]}
        r = rows["c1"]
        self.assertEqual(r["kind"], "review")
        self.assertEqual(r["category"], "Expenses:Uncategorized")
        self.assertNotIn("Interest", self._ledger())
        self.assertIn("Expenses:Uncategorized", self._ledger())

    def test_card_payment_still_a_transfer_leg(self):
        self._seed(_tx("c2", "2026-11-03", "CARD PAYMENT", "-300.00", "card1"))
        pipeline.recompute("sandbox")
        import json
        doc = (config.OUT_DIR / "derived" / "sandbox" / "categorized.json").read_text()
        rows = {r["id"]: r for r in json.loads(doc)["rows"]}
        self.assertEqual(rows["c2"]["kind"], "transfer")
        # a bundled rule may name the destination (e.g. Liabilities:CreditCard);
        # either way it must be a transfer, never a purchase category
        self.assertTrue(rows["c2"]["category"].startswith(("Assets:", "Liabilities:")),
                        rows["c2"]["category"])

    def test_card_purchase_not_in_pairing_pool(self):
        # a 100.00 card purchase and a 100.00 deposit into checking must
        # NOT pair (the purchase is an expense, not a transfer leg)
        self._seed(_tx("c1", "2026-11-01", "CARD BUY", "100.00", "card1"),
                   _tx("b1", "2026-11-02", "DEPOSIT", "-100.00", "acc1"))
        r = pipeline.recompute("sandbox")
        self.assertEqual(r["transfers_paired"], 0)


class InvestmentPipelineTests(PipelineIsolated):
    """Raw /investments/transactions records -> canonical rows -> ledger.

    Positions book under the account path (positions + cash per account);
    cash movements book to their kind offset; unknown types fail hard."""

    def setUp(self):
        super().setUp()
        st = state.load_state("sandbox")
        st["items"]["itemA"]["accounts"]["inv1"] = {
            "name": "Test Broker - IRA", "type": "investment",
            "subtype": "roth", "mask": "4444",
            "balance": "10000.00", "currency": "USD"}
        state.save_state("sandbox", st)
        config.save_account_map({
            "acc1": "Assets:Bank:test:checking",
            "acc2": "Assets:Bank:test:savings",
            "card1": "Liabilities:CreditCard:test",
            "inv1": "Assets:Investments:Test:Roth",
        })

    def _inv(self, iid, date, type_, subtype=None, amount=0,
             quantity=None, price=None, security="sec1"):
        rawlog.append_batch("sandbox", "itemA", {},
                            endpoint="investments/transactions/get",
                            investment_transactions=[{
                                "investment_transaction_id": iid,
                                "account_id": "inv1",
                                "date": date,
                                "type": type_,
                                "subtype": subtype,
                                "amount": amount,
                                "quantity": quantity,
                                "price": price,
                                "iso_currency_code": "USD",
                                "security_id": security,
                            }])
        self._securities()

    def _securities(self):
        rawlog.append_batch("sandbox", "itemA", {},
                            endpoint="investments/holdings/get",
                            securities=[{
                                "security_id": "sec1",
                                "symbol": None,
                                "name": "Test Index Fund",
                            }])

    def test_purchase_books_position_under_account(self):
        self._inv("i1", "2026-10-01", "buy", "buy",
                  amount=1500.0, quantity=10, price=150.0)
        r = pipeline.recompute("sandbox")
        led = self._ledger()
        self.assertIn("Assets:Investments:Test:Roth:Positions:Test-Index-Fund", led)
        self.assertIn("10 TEST_INDEX_FUND @ 150 USD", led)
        # cash leg: 1500 out of the account
        self.assertEqual(self._acct_total("Assets:Investments:Test:Roth"),
                         Decimal("-1500.00"))
        # deterministic with investment rows present
        r2 = pipeline.recompute("sandbox")
        self.assertEqual(r["hash"], r2["hash"])

    def test_dividend_books_income(self):
        self._inv("i2", "2026-10-15", "cash", "dividend", amount=-50.0)
        pipeline.recompute("sandbox")
        led = self._ledger()
        self.assertIn("Income:Investments:Dividends", led)
        self.assertEqual(self._acct_total("Assets:Investments:Test:Roth"),
                         Decimal("50.00"))

    def test_contribution_goes_to_clearing(self):
        self._inv("i3", "2026-09-01", "cash", "deposit", amount=-1000.0)
        pipeline.recompute("sandbox")
        self.assertIn("Assets:Clearing:Plaid", self._ledger())

    def test_unknown_type_fails_hard(self):
        self._inv("i4", "2026-10-01", "wibble")
        from beangulp_plaid import kinds
        with self.assertRaises(kinds.UnknownTransaction):
            pipeline.recompute("sandbox")

    def test_nopost_kind_skipped_not_guessed(self):
        self._inv("i5", "2026-10-01", "transfer", "split")
        r = pipeline.recompute("sandbox")
        self.assertNotIn("AIXF", self._ledger())
        self.assertEqual(len(r.get("openings", [])), 0)  # no phantom activity

    def test_overlap_dedup(self):
        # the same record in two batches (overlapping date windows) must
        # not book twice
        self._inv("i6", "2026-10-01", "cash", "dividend", amount=-25.0)
        self._inv("i6", "2026-10-01", "cash", "dividend", amount=-25.0)
        pipeline.recompute("sandbox")
        self.assertEqual(self._acct_total("Assets:Investments:Test:Roth"),
                         Decimal("25.00"))
