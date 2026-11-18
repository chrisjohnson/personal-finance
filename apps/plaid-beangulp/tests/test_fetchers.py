"""Fetch-only ingest: the Amazon/Kroger extractors (synthetic fixtures in
the documented shapes), artifact storage (verbatim, hash-named, append-only),
and the raw-log fold for detail records. All against throwaway stores."""

import json
import tempfile
import unittest
from pathlib import Path

from beangulp_plaid import config, fetchers, rawlog, sources

AMAZON_LIST_HTML = """
<html><body>
<div data-component="orderCard">
  <a data-a-popover='{"orderId":"111-2222222-3333333"}'>Order #111-2222222-3333333</a>
  <span data-test-id="order-date">Nov 2, 2026</span>
  <span class="total">$89.97</span>
  <span>2 items</span>
</div>
<div data-component="orderCard">
  <a data-a-popover='{"orderId":"111-4444444-5555555"}'>Order #111-4444444-5555555</a>
  <span data-test-id="order-date">Oct 18, 2026</span>
  <span class="total">$12.34</span>
</div>
</body></html>
"""

AMAZON_DETAIL_HTML = """
<html><body>
<div data-test-id="order-details">
  <span>Order #111-2222222-3333333 placed on Nov 2, 2026</span>
  <div data-csa-c-product-title="Test Wireless Headphones" data-asin="B0TESTAAAA">
    <span class="a-price-whole">59</span><span class="a-price-fraction">99</span>
  </div>
  <div data-csa-c-product-title="Test USB-C Cable" data-asin="B0TESTBBBB">
    <span class="a-price-whole">29</span><span class="a-price-fraction">98</span>
  </div>
  <span class="grand-total">$89.97</span>
</div>
</body></html>
"""

KROGER_LIST_JSON = {
    "data": {"postOrderSearch": {"data": [
        {"createdDateTime": {"value": "2026-11-02T13:04:05"},
         "total": "USD 16.98", "purchaseType": "PICKUP",
         "receiptKey": "111~222~20261102~333~4444"},
        {"createdDateTime": {"value": "2026-10-28T18:22:10"},
         "total": "USD 42.10", "purchaseType": "DELIVERY",
         "receiptKey": "111~222~20261028~333~5555"},
    ]}}
}

KROGER_DETAILS_JSON = [
    {"purchaseId": {"receiptId": "111~222~20261102~333~4444"},
     "receiptCreateDateTime": {"value": "2026-11-02T13:04:05"},
     "storeInfo": {"vanityName": "Example Market"},
     "items": [
         {"purchasedData": {"upc": "123456789012",
                            "displayInfo": {"description": "Test Bread",
                                            "customerFacingSize": "20 oz"},
                            "pricingInfo": {"totalPricePaid": "3.49"},
                            "quantityInfo": {"received": "1"}}},
         {"purchasedData": {"upc": "234567890123",
                            "displayInfo": {"description": "Test Milk"},
                            "pricingInfo": {"totalPricePaid": "4.99"},
                            "quantityInfo": {"received": "2"}}},
     ]},
]


def _source(access="fetch", sid="retailer"):
    return {"id": sid, "name": "Example Retailer", "role": "retailer",
            "access": access, "portal": "", "formats": [], "guide": [],
            "accounts": {}}


class ExtractorTests(unittest.TestCase):
    def test_amazon_list(self):
        orders, skipped = fetchers.extract_amazon_list(AMAZON_LIST_HTML)
        self.assertEqual(skipped, [])
        self.assertEqual([o["order_id"] for o in orders],
                         ["111-2222222-3333333", "111-4444444-5555555"])
        self.assertEqual(orders[0]["date"], "2026-11-02")
        self.assertEqual(orders[0]["total"], "89.97")
        self.assertEqual(orders[1]["date"], "2026-10-18")

    def test_amazon_list_without_cards_marker(self):
        # layout drift: no data-component marker, just order ids in text
        html = "<p>Order 222-3333333-4444444 placed Sep 1, 2026 for $5.00</p>"
        orders, skipped = fetchers.extract_amazon_list(html)
        self.assertEqual(skipped, [])
        self.assertEqual(orders[0]["order_id"], "222-3333333-4444444")
        self.assertEqual(orders[0]["date"], "2026-09-01")

    def test_amazon_detail_with_items(self):
        orders, skipped = fetchers.extract_amazon_detail(
            AMAZON_DETAIL_HTML, "111-2222222-3333333.html")
        self.assertEqual(skipped, [])
        o = orders[0]
        self.assertEqual(o["order_id"], "111-2222222-3333333")
        self.assertEqual(o["date"], "2026-11-02")
        self.assertEqual(o["total"], "89.97")
        self.assertEqual(len(o["items"]), 2)
        self.assertEqual(o["items"][0]["title"], "Test Wireless Headphones")
        self.assertEqual(o["items"][0]["asin"], "B0TESTAAAA")
        self.assertEqual(o["items"][0]["price"], "59")

    def test_amazon_detail_without_item_fields_is_order_level(self):
        html = "<p>Order 333-4444444-5555555 Aug 3, 2026 $10.00</p>"
        orders, skipped = fetchers.extract_amazon_detail(html, "x.html")
        self.assertEqual(len(orders), 1)
        self.assertEqual(orders[0]["items"], [])
        self.assertEqual(len(skipped), 1)  # loud, not guessed

    def test_kroger_list_and_details_merge(self):
        # list stubs + details items -> one receipt per receiptKey
        stubs, s1 = fetchers.extract_kroger(
            json.dumps(KROGER_LIST_JSON), "list.json")
        details, s2 = fetchers.extract_kroger(
            json.dumps(KROGER_DETAILS_JSON), "details.json")
        self.assertEqual(s1, [])
        self.assertEqual(len(stubs), 2)
        self.assertEqual(stubs[0]["receipt_id"], "111~222~20261102~333~4444")
        self.assertEqual(stubs[0]["total"], "16.98")
        self.assertEqual(stubs[0]["date"], "2026-11-02")
        self.assertEqual(stubs[0]["items"], [])
        self.assertEqual(len(details), 1)
        self.assertEqual(len(details[0]["items"]), 2)
        self.assertEqual(details[0]["items"][0]["name"], "Test Bread 20 oz")
        self.assertEqual(details[0]["items"][0]["upc"], "123456789012")
        self.assertEqual(details[0]["items"][1]["price"], "4.99")

    def test_kroger_not_json_is_loud(self):
        recs, skipped = fetchers.extract_kroger("<html>nope</html>", "x.json")
        self.assertEqual(recs, [])
        self.assertEqual(len(skipped), 1)


class IngestTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pf-fetch-")
        self.tmp = Path(self._tmp.name)
        self._old = (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR)
        config.OUT_DIR = self.tmp / "out"
        config.STATE_DIR = self.tmp / "state"
        config.CONFIG_DIR = self.tmp / "config"
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        (config.OUT_DIR, config.STATE_DIR, config.CONFIG_DIR) = self._old
        self._tmp.cleanup()

    def test_ingest_amazon_stores_artifact_and_extracts(self):
        r = fetchers.ingest("sandbox", _source(), "amazon-order-list",
                            [("orders.html", AMAZON_LIST_HTML.encode())])
        self.assertEqual(r["artifacts"], 1)
        self.assertEqual(r["orders"], 2)
        self.assertEqual(r["receipts"], 0)
        orders = rawlog.replay_orders("sandbox")
        self.assertIn("111-2222222-3333333", orders)
        self.assertEqual(orders["111-2222222-3333333"]["total"], "89.97")
        # the artifact file is stored verbatim under the raw layer
        item_dir = config.OUT_DIR / "raw" / "sandbox" / "fetch-retailer"
        arts = list((item_dir / "artifacts").glob("*.html"))
        self.assertEqual(len(arts), 1)
        self.assertEqual(arts[0].read_bytes(), AMAZON_LIST_HTML.encode())
        # the batch envelope carries the provenance record
        batch = sorted(item_dir.glob("sync-*.jsonl"))[-1]
        rec = json.loads(batch.read_text())
        self.assertEqual(len(rec["artifacts"]), 1)
        self.assertEqual(rec["artifacts"][0]["name"], "orders.html")
        self.assertEqual(len(rec["artifacts"][0]["sha256"]), 64)
        self.assertEqual(len(rec["orders"]), 2)

    def test_reingest_same_bytes_creates_no_new_file(self):
        data = AMAZON_LIST_HTML.encode()
        fetchers.ingest("sandbox", _source(), "amazon-order-list",
                        [("orders.html", data)])
        fetchers.ingest("sandbox", _source(), "amazon-order-list",
                        [("orders.html", data)])
        item_dir = config.OUT_DIR / "raw" / "sandbox" / "fetch-retailer"
        self.assertEqual(len(list((item_dir / "artifacts").glob("*.html"))), 1)
        # the fold de-duplicates by order id
        self.assertEqual(len(rawlog.replay_orders("sandbox")), 2)

    def test_ingest_kroger(self):
        r = fetchers.ingest("sandbox", _source(sid="grocer"), "kroger-receipts",
                            [("list.json", json.dumps(KROGER_LIST_JSON).encode()),
                             ("details.json",
                              json.dumps(KROGER_DETAILS_JSON).encode())])
        self.assertEqual(r["receipts"], 2)
        receipts = rawlog.replay_receipts("sandbox")
        self.assertEqual(len(receipts), 2)
        with_items = receipts["111~222~20261102~333~4444"]
        self.assertEqual(len(with_items["items"]), 2)

    def test_unknown_kind_rejected(self):
        with self.assertRaises(fetchers.FetchError):
            fetchers.ingest("sandbox", _source(), "telepathy",
                            [("x", b"x")])

    def test_non_fetch_source_rejected(self):
        with self.assertRaises(fetchers.FetchError):
            fetchers.ingest("sandbox", _source(access="csv"), "raw",
                            [("x", b"x")])

    def test_raw_kind_stores_without_extracting(self):
        r = fetchers.ingest("sandbox", _source(), "raw",
                            [("invoice.pdf", b"%PDF-1.4 fake")])
        self.assertEqual(r["artifacts"], 1)
        self.assertEqual(r["orders"], 0)
        self.assertEqual(r["receipts"], 0)


if __name__ == "__main__":
    unittest.main()
