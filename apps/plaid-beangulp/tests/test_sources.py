"""Source registry: validation, default guides, mapping files (0600),
synthetic item ids. The registry file is private config — the tests use
a temp config dir with invented names only."""

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from beangulp_plaid import config, sources

REGISTRY = {
    "version": 1,
    "sources": [
        {
            "id": "credit-union",
            "name": "Example Credit Union",
            "role": "credit-union",
            "access": "csv",
            "portal": "https://onlinebanking.example.com",
            "formats": ["csv"],
            "accounts": {
                "checking": {"name": "Everyday Checking",
                             "type": "depository",
                             "path": "Assets:Bank:Example-Credit-Union:Checking"},
            },
        },
        {
            "id": "retailer",
            "name": "Example Retailer",
            "role": "retailer",
            "access": "fetch",
            "accounts": {},
        },
    ],
}


class SourcesTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="pf-src-")
        self.tmp = Path(self._tmp.name)
        self._old = (config.CONFIG_DIR,)
        config.CONFIG_DIR = self.tmp / "config"

    def tearDown(self):
        (config.CONFIG_DIR,) = self._old
        self._tmp.cleanup()

    def _write(self, doc):
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        sources.sources_file().write_text(json.dumps(doc))

    def test_absent_file_is_empty_not_an_error(self):
        self.assertEqual(sources.load_sources(), [])

    def test_valid_registry(self):
        self._write(REGISTRY)
        srcs = sources.load_sources()
        self.assertEqual([s["id"] for s in srcs], ["credit-union", "retailer"])
        cu = srcs[0]
        self.assertEqual(cu["accounts"]["checking"]["type"], "depository")
        # no guide in the config -> the generic csv template
        self.assertEqual(cu["guide"], [])
        self.assertEqual(len(sources.guide_for(cu)), 5)
        self.assertEqual(sources.item_id_for(cu), "csv-credit-union")
        self.assertEqual(sources.item_id_for(srcs[1]), "fetch-retailer")

    def test_custom_guide_wins(self):
        doc = json.loads(json.dumps(REGISTRY))
        doc["sources"][1]["guide"] = ["step one", "step two"]
        self._write(doc)
        s = sources.get_source("retailer")
        self.assertEqual(sources.guide_for(s), ["step one", "step two"])

    def test_bad_access_rejected(self):
        doc = json.loads(json.dumps(REGISTRY))
        doc["sources"][0]["access"] = "carrier-pigeon"
        self._write(doc)
        with self.assertRaises(sources.SourceError):
            sources.load_sources()

    def test_duplicate_id_rejected(self):
        doc = json.loads(json.dumps(REGISTRY))
        doc["sources"][1]["id"] = "credit-union"
        self._write(doc)
        with self.assertRaises(sources.SourceError):
            sources.load_sources()

    def test_bad_account_path_rejected(self):
        doc = json.loads(json.dumps(REGISTRY))
        doc["sources"][0]["accounts"]["checking"]["path"] = "not a path"
        self._write(doc)
        with self.assertRaises(sources.SourceError):
            sources.load_sources()

    def test_bad_account_type_rejected(self):
        doc = json.loads(json.dumps(REGISTRY))
        doc["sources"][0]["accounts"]["checking"]["type"] = "cryptocurrency"
        self._write(doc)
        with self.assertRaises(sources.SourceError):
            sources.load_sources()

    def test_unknown_source_raises(self):
        self._write(REGISTRY)
        with self.assertRaises(sources.SourceError):
            sources.get_source("nope")

    def test_mapping_file_roundtrip_is_0600(self):
        self._write(REGISTRY)
        s = sources.get_source("credit-union")
        m = {"source": "credit-union", "date_format": "%m/%d/%Y",
             "amount_sign": "outflow_positive",
             "columns": {"date": "Date", "description": "Desc",
                         "amount": "Amount"},
             "type_constant": {"type": "cash", "subtype": None}}
        p = sources.save_mapping_file(s, "checking", m)
        self.assertTrue(p.exists())
        mode = stat.S_IMODE(os.stat(p).st_mode)
        self.assertEqual(mode, 0o600)
        loaded = sources.load_mapping_file(s, "checking")
        self.assertEqual(loaded["columns"]["amount"], "Amount")
        self.assertIsNone(sources.load_mapping_file(s, "other"))


if __name__ == "__main__":
    unittest.main()
