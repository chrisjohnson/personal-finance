"""Rules persistence + the UI rule-tester helper."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from beangulp_plaid import config, recipes  # noqa: E402


class TestRulesConfig(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = config.RULES_FILE
        config.RULES_FILE = Path(self._tmp.name) / "rules.json"

    def tearDown(self):
        config.RULES_FILE = self._old
        self._tmp.cleanup()

    def test_roundtrip(self):
        self.assertEqual(config.load_rules(), [])
        rules = [{"name": "grocery", "match": "grocery", "account": "Expenses:Grocery"}]
        config.save_rules(rules)
        self.assertEqual(config.load_rules(), rules)

    def test_overwrite(self):
        config.save_rules([{"name": "a", "match": "a", "account": "X"}])
        config.save_rules([])
        self.assertEqual(config.load_rules(), [])


class TestAccountPathValidation(unittest.TestCase):
    def test_valid_paths(self):
        for p in ("Assets:Bank:Checking", "Liabilities:Credit-Card",
                  "Assets:Unmapped:depository-1234",
                  "Income:Interest", "Assets:InTransit:abc-123_X"):
            self.assertTrue(config.valid_account_path(p), p)

    def test_invalid_paths(self):
        # `/` is deliberately not in the charset: the app's own accounts and
        # the household chart use `:` as the only separator.
        for p in ("Assets:Bank:Checking Account", "Assets: Bank:Checking",
                  ":Assets:Bank", "Assets:Bank:", "a b", "", "Assets:Bank:Chk. ",
                  "Expenses:Investments/Fees"):
            self.assertFalse(config.valid_account_path(p), p)


class TestDraftAccountPath(unittest.TestCase):
    def test_institution_prefix_dropped(self):
        self.assertEqual(
            config.draft_account_path("Example Bank - Shared Spending Old", "Example Bank"),
            "Assets:Bank:example-bank:shared-spending-old")

    def test_name_without_institution_prefix(self):
        self.assertEqual(config.draft_account_path("Shared Savings", "Example Bank"),
                         "Assets:Bank:example-bank:shared-savings")

    def test_no_institution(self):
        self.assertEqual(config.draft_account_path("My Account", None),
                         "Assets:Bank:bank:my-account")

    def test_empty_name_falls_back(self):
        self.assertEqual(config.draft_account_path("", "Example Bank"),
                         "Assets:Bank:example-bank:account")

    def test_always_valid_path(self):
        for name, inst in (("Tricky  Name!!", "Weird & Odd Bank"),
                           ("---", "Example Bank"), ("x", None), ("", "")):
            p = config.draft_account_path(name, inst)
            self.assertTrue(config.valid_account_path(p), p)


class TestMatchPayee(unittest.TestCase):
    RULES = [
        {"name": "grocery", "match": r"grocery", "account": "Expenses:Grocery"},
        {"name": "coffee", "match": r"coffee|cafe", "account": "Expenses:Coffee"},
    ]

    def test_first_match_wins(self):
        self.assertEqual(recipes.match_payee(self.RULES, "GROCERY STORE"),
                         ("grocery", "Expenses:Grocery"))

    def test_alternation(self):
        self.assertEqual(recipes.match_payee(self.RULES, "the cafe"),
                         ("coffee", "Expenses:Coffee"))

    def test_no_match(self):
        self.assertIsNone(recipes.match_payee(self.RULES, "mystery merchant"))

    def test_bad_regex_raises(self):
        with self.assertRaises(ValueError):
            recipes.match_payee([{"name": "bad", "match": "(", "account": "X"}], "x")


if __name__ == "__main__":
    unittest.main()
