"""CSV import: synthetic item, row-hash identity, idempotency, sign
normalization, hard failure on unknown types, and the engine skipping
tokenless items. All against throwaway data stores."""

import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from beangulp_plaid import config, csvimport, engine, pipeline, rawlog, state

# Amounts use the institution's own sign convention (inflow_positive:
# positive = cash into the account): contributions out, purchases out,
# dividends in, sales in.
CSV = """Transaction Date,Type,Description,Amount,Units,Unit Price
11/01/2026,Contribution,Payroll Deferral,-269.00,,
11/05/2026,Purchase,Test Index Fund,-1500.00,10,150.00
11/15/2026,Dividend,Test Index Fund Dividend,12.50,,
11/20/2026,Sale,Test Index Fund,800.00,5.333,149.98
"""

MAPPING = {
    "source": "testbroker",
    "date_format": "%m/%d/%Y",
    "amount_sign": "inflow_positive",
    "columns": {
        "date": "Transaction Date",
        "type": "Type",
        "description": "Description",
        "amount": "Amount",
        "units": "Units",
        "price": "Unit Price",
    },
    "types": {
        "Contribution": {"type": "cash", "subtype": "contribution"},
        "Purchase": {"type": "buy", "subtype": "buy"},
        "Sale": {"type": "sell", "subtype": "sell"},
        "Dividend": {"type": "cash", "subtype": "dividend"},
    },
}


class CsvImportTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pf-csv-")
        self.tmp = Path(self._tmp.name)
        self._old = (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR,
                     config.ACCOUNTS_MAP_FILE, config.RULES_FILE)
        config.OUT_DIR = self.tmp / "out"
        config.STATE_DIR = self.tmp / "state"
        config.CONFIG_DIR = self.tmp / "config"
        config.ACCOUNTS_MAP_FILE = config.CONFIG_DIR / "accounts.json"
        config.RULES_FILE = config.CONFIG_DIR / "rules.json"
        self.csv = self.tmp / "export.csv"
        self.csv.write_text(CSV)
        self.map = self.tmp / "mapping.json"
        self.map.write_text(json.dumps(MAPPING))
        config.save_account_map({"inv1": "Assets:Investments:Test:Rollover"})

    def tearDown(self):
        (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR,
         config.ACCOUNTS_MAP_FILE, config.RULES_FILE) = self._old
        self._tmp.cleanup()

    def _import(self, **kw):
        mapping = csvimport.load_mapping(self.map)
        return csvimport.import_csv(
            "sandbox", self.csv, "csv-testbroker", "inv1",
            "Test 401k", "investment", mapping, **kw)

    def test_import_registers_synthetic_item_without_token(self):
        self._import()
        st = state.load_state("sandbox")
        item = st["items"]["csv-testbroker"]
        self.assertIsNone(item.get("access_token"))
        self.assertEqual(item["source"], "csv")
        self.assertEqual(item["accounts"]["inv1"]["type"], "investment")

    def test_rows_enter_raw_log_with_hash_ids(self):
        n = self._import()
        self.assertEqual(n, 4)
        inv = rawlog.replay_investments("sandbox")
        self.assertEqual(len(inv), 4)
        for iid, rec in inv.items():
            self.assertTrue(iid.startswith("csv-"))
            self.assertEqual(rec["account_id"], "inv1")

    def test_sign_normalization_inflow_to_outflow_positive(self):
        self._import()
        inv = rawlog.replay_investments("sandbox")
        by_key = {(r["date"], r["name"]): r["amount"] for r in inv.values()}
        # each file amount is negated (inflow -> outflow positive):
        # contribution -269 -> +269, purchase -1500 -> +1500,
        # dividend +12.50 -> -12.50, sale +800 -> -800
        self.assertEqual(by_key[("2026-11-01", "Payroll Deferral")], "269.00")
        self.assertEqual(by_key[("2026-11-05", "Test Index Fund")], "1500.00")
        self.assertEqual(by_key[("2026-11-15", "Test Index Fund Dividend")], "-12.50")
        self.assertEqual(by_key[("2026-11-20", "Test Index Fund")], "-800.00")

    def test_reimport_is_idempotent(self):
        self._import()
        self._import()  # same file, same rows
        inv = rawlog.replay_investments("sandbox")
        self.assertEqual(len(inv), 4)  # deduped by row hash
        r = pipeline.recompute("sandbox")
        self.assertEqual(r["posted"], 4)

    def test_recompute_books_positions_and_clearing(self):
        self._import(opening_balance=Decimal("1750.50"))
        r = pipeline.recompute("sandbox")
        led = (config.OUT_DIR / "derived" / "sandbox" / "ledger.bean").read_text()
        self.assertIn("Assets:Investments:Test:Rollover:Positions", led)
        self.assertIn("Assets:Clearing:Plaid", led)  # contribution leg
        self.assertIn("Equity:Opening-Balance", led)  # snapshot -> opening
        # purchase: 10 shares at effective price (1500/10 = 150)
        self.assertIn("10 TEST_INDEX_FUND @ 150 USD", led)
        # balances exactly (4 posted, no skips)
        self.assertEqual(r["posted"], 4)

    def test_unknown_type_fails_loud(self):
        bad = self.tmp / "bad.csv"
        bad.write_text(CSV + "12/01/2026,Loan Payment,401k Loan,-50.00,,\n")
        mapping = csvimport.load_mapping(self.map)
        with self.assertRaises(csvimport.CsvImportError) as cm:
            csvimport.parse_rows(bad, mapping)
        self.assertIn("Loan Payment", str(cm.exception))

    def test_depository_rows_take_transaction_shape(self):
        dep = self.tmp / "dep.csv"
        dep.write_text("Date,Type,Payee,Amount\n2026-11-01,Debit,Some Store,-42.10\n")
        m = self.tmp / "dep-map.json"
        m.write_text(json.dumps({
            "source": "testbank", "date_format": "%Y-%m-%d",
            "amount_sign": "outflow_positive",
            "columns": {"date": "Date", "type": "Type",
                        "description": "Payee", "amount": "Amount"},
            "types": {"Debit": {"type": "debit"}, "Credit": {"type": "credit"}},
        }))
        n = csvimport.import_csv("sandbox", dep, "csv-testbank", "d1",
                                 "Test Checking", "depository",
                                 csvimport.load_mapping(m))
        self.assertEqual(n, 1)
        rows = rawlog.replay("sandbox")
        self.assertEqual(len(rows), 1)
        rec = next(iter(rows.values()))
        self.assertTrue(rec["transaction_id"].startswith("csv-"))
        self.assertEqual(rec["name"], "Some Store")

    def test_engine_skips_tokenless_items(self):
        # A CSV-only environment: fetch must make zero Plaid API calls
        # (if a guard is missing, the monkeypatch below raises).
        self._import()

        calls = []

        def boom(*a, **k):
            calls.append(a)
            raise AssertionError("plaid API called for a test run")

        orig_sync = engine.plaid.transactions_sync
        orig_inv = engine.plaid.investments_transactions
        orig_inv_h = engine.plaid.investments_holdings
        engine.plaid.transactions_sync = boom
        engine.plaid.investments_transactions = boom
        engine.plaid.investments_holdings = boom
        try:
            r = engine.fetch("sandbox")
        finally:
            engine.plaid.transactions_sync = orig_sync
            engine.plaid.investments_transactions = orig_inv
            engine.plaid.investments_holdings = orig_inv_h
        self.assertEqual(calls, [])
        self.assertEqual(r["new"], 0)


if __name__ == "__main__":
    unittest.main()
