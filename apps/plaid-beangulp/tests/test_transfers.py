"""Transfer detection tests (synthetic data, Rule 1)."""

import unittest

from beangulp_plaid import transfers


class TransferTests(unittest.TestCase):
    def test_transfer_type_detected(self):
        tx = {"transaction_type": "TRANSFER"}
        self.assertTrue(transfers.is_transfer(tx))

    def test_non_transfer_not_detected(self):
        self.assertFalse(transfers.is_transfer({"transaction_type": "CREDIT_DEBIT"}))
        self.assertFalse(transfers.is_transfer({}))

    def test_reference_from_payments(self):
        tx = {"transaction_type": "TRANSFER",
              "payments": [{"payment_reference_number": "WR-123"}]}
        self.assertEqual(transfers.transfer_ref(tx), "WR-123")

    def test_reference_skips_empty_entries(self):
        tx = {"transaction_type": "TRANSFER",
              "payments": [{"payment_reference_number": ""},
                           {"payment_reference_number": "WR-456"}]}
        self.assertEqual(transfers.transfer_ref(tx), "WR-456")

    def test_no_reference_is_unmatched(self):
        tx = {"transaction_type": "TRANSFER"}
        self.assertIsNone(transfers.transfer_ref(tx))
        self.assertEqual(transfers.intransit_account(tx),
                         "Assets:InTransit:Unmatched")

    def test_reference_sanitized_for_account_path(self):
        tx = {"transaction_type": "TRANSFER",
              "payments": [{"payment_reference_number": "A/B C:d"}]}
        self.assertEqual(transfers.intransit_account(tx),
                         "Assets:InTransit:A-B-C-d")

    def test_non_transfer_has_no_intransit_via_ref(self):
        tx = {"transaction_type": "CREDIT_DEBIT",
              "payments": [{"payment_reference_number": "WR-1"}]}
        self.assertIsNone(transfers.transfer_ref(tx))


if __name__ == "__main__":
    unittest.main()
