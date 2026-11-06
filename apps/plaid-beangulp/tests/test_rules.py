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
