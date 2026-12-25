"""Demand from the check API: stored per host and day, kept private, and hosts the board doesn't track
are handed to the own-manifest crawl."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from x402trust import config, crawl, crawl_self, db, demand


class Demand(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.saved = config.DATA_DIR
        config.DATA_DIR = self.tmp
        self.conn = db.connect(self.tmp / "t.db")
        crawl.upsert(self.conn, {"resource": "https://known.example/x", "type": "http", "accepts": []}, db.now())
        day = lambda ago: (datetime.now(timezone.utc) - timedelta(days=ago)).strftime("%Y-%m-%d")  # the report covers 30 days
        self.data = {"days": [
            {"day": day(1), "checked": {"known.example": 3}, "unknown": {"new-seller.dev": 2}},
            {"day": day(2), "checked": {}, "unknown": {"known.example": 1}},
        ]}

    def tearDown(self):
        config.DATA_DIR = self.saved

    def test_stores_and_finds_untracked_hosts(self):
        self.assertEqual(demand.store(self.conn, self.data), 3)
        self.assertEqual(demand.unknown_origins(self.conn), ["https://new-seller.dev"],
                         "a host asked about before the board tracked it isn't new any more")
        self.assertIn("https://new-seller.dev", crawl_self.origins(self.conn))

    def test_private_file_only(self):
        demand.store(self.conn, self.data)
        out = json.loads(demand.write_private(self.conn, self.tmp / "private" / "demand.json") and
                         (self.tmp / "private" / "demand.json").read_text())
        self.assertIn("Not published", out["note"])
        publish = (Path(__file__).resolve().parent.parent / "publish.sh").read_text()
        self.assertNotIn("demand", publish)

    def test_off_without_token(self):
        saved = (config.API_URL, config.ALERTS_TOKEN)
        config.API_URL, config.ALERTS_TOKEN = "", ""
        try:
            self.assertEqual(demand.run(self.conn, log=lambda *_: None), {"read": False})
        finally:
            config.API_URL, config.ALERTS_TOKEN = saved


if __name__ == "__main__":
    unittest.main()
