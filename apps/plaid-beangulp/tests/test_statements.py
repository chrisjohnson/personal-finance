"""Tests for statement-PDF extraction and import.

Every fixture here is a synthetic PDF built from scratch with positioned
text (tests/pdfbuild.py, ported from the reference pipeline's tests) — no
real institution document is used or redacted (AGENTS.md Rule 1). The
layouts imitate the structural shapes the research found: a running-
balance table with Beginning/Ending markers, a sectioned signed-amount
table with no balance column, the investment account-value anchor with its
per-fund decoys, and the consolidated per-account summary pages.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pdfbuild import build_pdf  # noqa: E402

# Statement parsing is the one app path that needs pdfplumber (see
# statements.py). Where it is not installed the rest of the suite must
# still run on stdlib + PyYAML, so these tests skip rather than fail.
_HAS_PDFPLUMBER = importlib.util.find_spec("pdfplumber") is not None

from beangulp_plaid import config, rawlog, sources, statements
from beangulp_plaid.statements import (
    BankTable,
    StatementFormatUnknown,
    StatementUnparsable,
    extract_statement,
    preview_statement,
    validate_layout,
)


# --- fixtures -------------------------------------------------------------------

def ally_statement() -> bytes:
    """A running-balance table: Date/Description/Credits/Debits/Balance,
    M/D dates, a statement-period line, Beginning/Ending markers."""
    cells = [
        (40, 100, "Statement period: 3/1/2023 - 3/31/2023"),
        (40, 130, "Date"), (110, 130, "Description"), (300, 130, "Credits"),
        (380, 130, "Debits"), (470, 130, "Balance"),
        (40, 160, "Beginning Balance"), (470, 160, "1,000.00"),
        (40, 190, "3/2"), (110, 190, "PAYROLL DEPOSIT"),
        (300, 190, "2,000.00"), (470, 190, "3,000.00"),
        (40, 220, "3/5"), (110, 220, "GROCERY STORE"),
        (380, 220, "100.50"), (470, 220, "2,899.50"),
        (40, 250, "3/9"), (110, 250, "CAFE"),
        (380, 250, "12.34"), (470, 250, "2,887.16"),
        (40, 280, "Ending Balance"), (470, 280, "2,887.16"),
    ]
    return build_pdf(cells)


ALLY_LAYOUT = {
    "format": "bank-table",
    "columns": {"date": "Date", "description": "Description",
                "credits": "Credits", "debits": "Debits",
                "balance": "Balance"},
    "amount_style": "credit_debit",
    "running_balance": True,
    "date_style": "md",
    "period_label": "Statement period",
    "beginning_marker": "Beginning Balance",
    "ending_marker": "Ending Balance",
}


def citi_statement() -> bytes:
    """A sectioned signed-amount table with no balance column: payments
    positive, purchases negative (inflow-positive convention)."""
    cells = [
        (40, 100, "Statement Period: 04/01/2023 - 04/30/2023"),
        (40, 130, "Date"), (110, 130, "Description"), (300, 130, "Amount"),
        (40, 160, "Payments, credits and adjustments"),
        (40, 190, "4/3"), (110, 190, "DIRECT DEPOSIT"), (300, 190, "1,500.00"),
        (40, 220, "Standard purchases"),
        (40, 250, "4/5"), (110, 250, "MERCHANT A"), (300, 250, "-75.25"),
        (40, 280, "4/6"), (110, 280, "MERCHANT B"), (300, 280, "-30.00"),
    ]
    return build_pdf(cells)


CITI_LAYOUT = {
    "format": "bank-table",
    "columns": {"date": "Date", "description": "Description",
                "amount": "Amount"},
    "amount_style": "signed",
    "amount_sign": "inflow_positive",
    "running_balance": False,
    "date_style": "md",
    "period_label": "Statement Period",
}


def overview_page(total="12,345.67", as_of="March 31, 2024") -> bytes:
    """An investment account-overview page: the anchor label, a Total row
    below it, and per-fund decoy rows that must not be mistaken for it."""
    cells = [
        (40, 100, "Example Brokerage Services"),
        (40, 170, "Account overview"),
        (40, 190, f"Total account value as of {as_of}"),
        (40, 260, "Symbol Name Fund and account Average price Total cost"),
        (40, 275, "EXTL Total Example Index Adm Shares 10.50 1,000.00"),
        (40, 300, "Total $1,111.11 $2,222.22"),
        (40, 330, "Tot Intl Bond Ix Admiral"),
        (40, 400, "Date Transaction Amount Share price Shares transacted "
                  "Shares owned Value"),
        (40, 420, "Beginning balance on 1/1/2024 $500.00 100 $600.00"),
        (40, 440, "1/15 DD-PAYROLL $200.00 10.50 19.048 119.048 $1,250.00"),
        (40, 460, "Ending balance on 3/31/2024 $2,222.22 119.048 $1,250.00"),
        (40, 210, f"Total ${total}"),
    ]
    return build_pdf(cells)


def fidelity_report() -> bytes:
    """A consolidated investment report: two per-account summary pages."""
    def account_page(ref: str, begin: str, add: str, sub: str,
                     change: str, end: str) -> list:
        return [
            (40, 120, "Account Summary"),
            (40, 140, f"Account # {ref}"),
            (40, 170, f"Beginning Account Value  {begin}"),
            (40, 190, f"Additions  {add}"),
            (40, 210, f"Subtractions  {sub}"),
            (40, 230, f"Change in Investment Value  {change}"),
            (40, 250, f"Ending Account Value  {end}"),
        ]
    page1 = [(40, 60, "CONSOLIDATED INVESTMENT REPORT"),
             (40, 80, "Jan 1, 2023 - Mar 31, 2023"), *account_page(
                 "AB-12345678", "5,000.00", "200.00", "0.00",
                 "150.25", "5,350.25")]
    page2 = account_page("CD-87654321", "1,000.00", "50.00",
                         "0.00", "10.00", "1,060.00")
    return build_pdf([page1, page2])


def bad_balance_statement() -> bytes:
    """A running-balance table whose row does not add up: the printed
    amount and the balance delta disagree by $10."""
    cells = [
        (40, 100, "Statement period: 3/1/2023 - 3/31/2023"),
        (40, 130, "Date"), (110, 130, "Description"), (300, 130, "Credits"),
        (380, 130, "Debits"), (470, 130, "Balance"),
        (40, 160, "Beginning Balance"), (470, 160, "1,000.00"),
        (40, 190, "3/2"), (110, 190, "GROCERY STORE"),
        (380, 190, "100.50"), (470, 190, "889.50"),  # delta is 110.50
    ]
    return build_pdf(cells)


SOURCE = {
    "id": "online-bank",
    "name": "Example Online Bank",
    "role": "bank",
    "access": "plaid",
    "portal": "",
    "formats": ["pdf"],
    "guide": [],
    "accounts": {
        "checking": {"name": "Everyday Checking", "type": "depository",
                     "path": "Assets:Bank:Example-Online-Bank:Checking"},
        "ira": {"name": "Example IRA", "type": "investment",
                "path": "Assets:Investment:Example-Ira"},
    },
}


# --- extraction: bank table -------------------------------------------------------


@unittest.skipUnless(_HAS_PDFPLUMBER, "pdfplumber not installed")
class BankTableTests(unittest.TestCase):
    def test_running_balance_table_parses_with_row_checks(self):
        result = extract_statement(ally_statement(), ALLY_LAYOUT)
        self.assertIsNotNone(result.table)
        t = result.table
        self.assertEqual(len(t.transactions), 3)
        self.assertEqual(t.period_start, "2023-03-01")
        self.assertEqual(t.period_end, "2023-03-31")
        self.assertEqual(t.opening_balance, Decimal("1000.00"))
        self.assertEqual(t.closing_balance, Decimal("2887.16"))
        self.assertEqual(t.arithmetic, "verified row-by-row")
        # signs from the balance delta: inflow negative, outflow positive
        self.assertEqual(t.transactions[0], {
            "date": "2023-03-02", "description": "PAYROLL DEPOSIT",
            "amount": "-2000.00", "balance": "3000.00"})
        self.assertEqual(t.transactions[1]["amount"], "100.50")
        self.assertEqual(t.transactions[1]["description"], "GROCERY STORE")
        self.assertEqual(t.transactions[2]["amount"], "12.34")
        self.assertEqual(t.transactions[2]["balance"], "2887.16")

    def test_sectioned_signed_table_without_balance(self):
        result = extract_statement(citi_statement(), CITI_LAYOUT)
        t = result.table
        self.assertIsNotNone(t)
        self.assertEqual(len(t.transactions), 3)
        self.assertEqual(t.period_end, "2023-04-30")
        self.assertIsNone(t.closing_balance)
        self.assertEqual(t.arithmetic, "absent")
        # inflow-positive printed convention -> outflow-positive pipeline
        self.assertEqual(t.transactions[0]["amount"], "-1500.00")
        self.assertEqual(t.transactions[1]["amount"], "75.25")
        self.assertEqual(t.transactions[2]["amount"], "30.00")

    def test_balance_delta_mismatch_is_refused(self):
        with self.assertRaises(StatementUnparsable):
            extract_statement(bad_balance_statement(), ALLY_LAYOUT)

    def test_header_not_found_is_format_unknown(self):
        # a configured layout that no longer matches the document is a
        # drift event (format unknown), not a one-file parse failure
        with self.assertRaises(StatementFormatUnknown):
            extract_statement(citi_statement(), ALLY_LAYOUT)


class LayoutValidationTests(unittest.TestCase):
    def test_missing_column_is_an_error(self):
        bad = dict(CITI_LAYOUT)
        bad["columns"] = {"date": "Date", "description": "Description"}
        with self.assertRaises(statements.StatementError):
            validate_layout(bad)

    def test_running_balance_needs_balance_column(self):
        bad = dict(CITI_LAYOUT)
        bad["running_balance"] = True
        with self.assertRaises(statements.StatementError):
            validate_layout(bad)

    def test_clean(self):
        self.assertEqual(validate_layout(ALLY_LAYOUT)["amount_style"],
                         "credit_debit")


# --- extraction: investment summaries ---------------------------------------------


@unittest.skipUnless(_HAS_PDFPLUMBER, "pdfplumber not installed")
class InvestmentSummaryTests(unittest.TestCase):
    def test_account_value_is_read_from_the_overview(self):
        result = extract_statement(overview_page())
        self.assertEqual(result.format_name, "investment-plan-value")
        self.assertIsNone(result.table)
        s = result.summaries[0]
        self.assertEqual(s.account_total, Decimal("12345.67"))
        self.assertEqual(s.as_of, "2024-03-31")
        # the per-fund decoys (500.00 / 600.00 / 2222.22) must not win
        self.assertNotIn(s.account_total,
                         (Decimal("500.00"), Decimal("600.00"),
                          Decimal("2222.22")))

    def test_negative_total_is_refused(self):
        with self.assertRaises(StatementUnparsable):
            extract_statement(overview_page(total="-500.00"))

    def test_consolidated_report_yields_one_summary_per_account(self):
        result = extract_statement(fidelity_report())
        self.assertEqual(result.format_name, "consolidated-investment-report")
        self.assertEqual(len(result.summaries), 2)
        totals = sorted(s.account_total for s in result.summaries)
        self.assertEqual(totals, [Decimal("1060.00"), Decimal("5350.25")])
        self.assertEqual(result.summaries[0].arithmetic, "verified")
        refs = sorted(s.account_ref for s in result.summaries)
        self.assertEqual(refs, ["4321", "5678"])
        self.assertEqual(result.summaries[0].as_of, "2023-03-31")

    def test_unknown_document_is_format_unknown(self):
        pdf = build_pdf([(40, 100, "Some Statement"),
                         (40, 120, "New balance $42.00")])
        with self.assertRaises(StatementFormatUnknown):
            extract_statement(pdf)


# --- preview ----------------------------------------------------------------------


@unittest.skipUnless(_HAS_PDFPLUMBER, "pdfplumber not installed")
class PreviewTests(unittest.TestCase):
    def test_investment_pdf_previews_its_summary(self):
        p = preview_statement(overview_page())
        self.assertEqual(p["kind"], "investment")
        self.assertEqual(p["summaries"][0]["total"], "12345.67")

    def test_bank_pdf_without_layout_asks_for_one(self):
        p = preview_statement(ally_statement())
        self.assertEqual(p["kind"], "bank-table")
        self.assertTrue(p["needs_layout"])
        self.assertIn("Date", p["header_words"])
        self.assertIn("Balance", p["header_words"])

    def test_bank_pdf_with_layout_previews_its_table(self):
        p = preview_statement(ally_statement(), ALLY_LAYOUT)
        self.assertEqual(p["kind"], "bank-table")
        self.assertFalse(p["needs_layout"])
        self.assertEqual(p["transactions"], 3)
        self.assertEqual(p["period_end"], "2023-03-31")
        self.assertEqual(p["closing"], "2887.16")


# --- import -----------------------------------------------------------------------


@unittest.skipUnless(_HAS_PDFPLUMBER, "pdfplumber not installed")
class ImportStatementTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pf-stmt-")
        tmp = Path(self._tmp.name)
        self._old = (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR)
        config.OUT_DIR = tmp / "out"
        config.STATE_DIR = tmp / "state"
        config.CONFIG_DIR = tmp / "config"
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR) = self._old
        self._tmp.cleanup()

    def test_depository_statement_import_is_idempotent(self):
        sources.save_layout_file(SOURCE, "checking", ALLY_LAYOUT)
        data = ally_statement()
        r1 = statements.import_statement("sandbox", SOURCE, "checking",
                                         "stmt-2023-03.pdf", data)
        self.assertEqual(r1["transactions"], 3)
        self.assertEqual(r1["balances"], 1)
        self.assertEqual(r1["period_end"], "2023-03-31")
        self.assertEqual(r1["item"], "stmt-online-bank")

        rows = rawlog.replay("sandbox")
        self.assertEqual(len(rows), 3)
        self.assertTrue(all(t.startswith("stmt-") for t in rows))
        by_date = {t["date"]: t for t in rows.values()}
        self.assertEqual(by_date["2023-03-05"]["name"], "GROCERY STORE")
        self.assertEqual(str(by_date["2023-03-05"]["amount"]), "100.50")
        self.assertEqual(by_date["2023-03-05"]["account_id"], "checking")

        bal = rawlog.replay_statement_balances("sandbox")
        self.assertEqual(bal[("checking", "2023-03-31")]["balance"],
                         "2887.16")
        # statement balances must NOT clobber the live snapshot namespace
        self.assertEqual(rawlog.replay_snapshots("sandbox"), {})

        # the artifact is stored verbatim with its hash
        artifact = r1["artifact"]
        items = rawlog._raw_root("sandbox") / "stmt-online-bank" / "artifacts"
        arts = list(items.glob("*.pdf"))
        self.assertEqual(len(arts), 1)

        # re-import: same ids, same fold, one new batch
        r2 = statements.import_statement("sandbox", SOURCE, "checking",
                                         "stmt-2023-03.pdf", data)
        self.assertEqual(r2["transactions"], 3)
        self.assertEqual(set(rawlog.replay("sandbox")), set(rows))
        self.assertEqual(len(list(
            (rawlog._raw_root("sandbox") / "stmt-online-bank")
            .glob("sync-*.jsonl"))), 2)

    def test_investment_statement_import_records_the_balance(self):
        r = statements.import_statement("sandbox", SOURCE, "ira",
                                        "ira-q1.pdf", overview_page())
        self.assertEqual(r["transactions"], 0)
        self.assertEqual(r["balances"], 1)
        self.assertEqual(rawlog.replay("sandbox"), {})
        bal = rawlog.replay_statement_balances("sandbox")
        self.assertEqual(bal[("ira", "2024-03-31")]["balance"], "12345.67")

    def test_depository_account_rejects_an_investment_statement(self):
        with self.assertRaises(statements.StatementError):
            statements.import_statement("sandbox", SOURCE, "checking",
                                        "x.pdf", overview_page())

    def test_consolidated_report_needs_an_account_ref(self):
        with self.assertRaises(statements.StatementError):
            statements.import_statement("sandbox", SOURCE, "ira",
                                        "consol.pdf", fidelity_report())
        # with the ref configured, the right account's summary is selected
        p = sources.layout_path(SOURCE, "ira")
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"account_ref": "4321"}))
        try:
            r = statements.import_statement("sandbox", SOURCE, "ira",
                                            "consol.pdf", fidelity_report())
            bal = rawlog.replay_statement_balances("sandbox")
            self.assertEqual(bal[("ira", "2023-03-31")]["balance"], "1060.00")
        finally:
            p.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
