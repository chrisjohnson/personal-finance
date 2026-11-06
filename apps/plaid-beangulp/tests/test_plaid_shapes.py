"""Public-token extraction across /link/token/get response shapes (Rule 1: synthetic).

The API has changed shapes over time; _extract_public_token walks the payload
for a public-* value, so it must keep working as nesting evolves.
"""

import unittest

from beangulp_plaid import plaid


class ExtractPublicTokenTests(unittest.TestCase):
    def test_flat_legacy(self):
        payload = {"public_token": "public-sandbox-aaa", "request_id": "r1"}
        self.assertEqual(plaid._extract_public_token(payload), "public-sandbox-aaa")

    def test_on_success_object(self):
        payload = {"on_success": {"access_token": None,
                                  "public_token": "public-sandbox-bbb"}}
        self.assertEqual(plaid._extract_public_token(payload), "public-sandbox-bbb")

    def test_link_sessions_results(self):
        payload = {
            "link_token": "link-sandbox-x",
            "link_sessions": [
                {"events": [],
                 "results": {"public_token": "public-sandbox-ccc",
                             "metadata": {}}},
            ],
        }
        self.assertEqual(plaid._extract_public_token(payload), "public-sandbox-ccc")

    def test_last_session_wins(self):
        payload = {
            "link_sessions": [
                {"results": {"public_token": "public-sandbox-first"}},
                {"results": {"public_token": "public-sandbox-second"}},
            ],
        }
        self.assertEqual(plaid._extract_public_token(payload), "public-sandbox-second")

    def test_pending_payload_has_no_token(self):
        payload = {
            "created_at": "2026-11-06T02:38:43Z",
            "metadata": {"client_name": "Personal Finance",
                         "country_codes": ["US"], "webhook": None},
        }
        self.assertIsNone(plaid._extract_public_token(payload))

    def test_non_token_values_ignored(self):
        # A public_token that does not look like a real public token is not
        # accepted (defense against a same-named field in future shapes).
        payload = {"link_sessions": [
            {"results": {"public_token": "not-a-public-token"}}]}
        self.assertIsNone(plaid._extract_public_token(payload))


if __name__ == "__main__":
    unittest.main()
