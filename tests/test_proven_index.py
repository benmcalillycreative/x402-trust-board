"""The Settle Watch Index: share of outside USDC on Base going to proven payout addresses."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from x402trust import chain, config, db, pages, payout, provenindex

P, S, U, OWN, BUYER = ("0x" + c * 20 for c in ("a1", "b2", "c3", "d4", "e5"))
SW = "0x" + "f6" * 20   # Settle Watch's own payout address


class ProvenIndex(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = config.DB_PATH
        config.DB_PATH = Path(self.tmp.name) / "t.db"
        self.conn = db.connect()
        self.conn.executescript(chain.SCHEMA)
        self.conn.executescript(payout.SCHEMA)
        head = 30_000_000
        self.conn.execute("INSERT INTO chain_meta VALUES ('head', ?)", (str(head),))
        for a in (P, S, U, SW):
            self.conn.execute("INSERT INTO chain_addresses VALUES (?, ?, ?)", (a, head, db.now()))
        self.conn.executemany("INSERT INTO payout_proofs VALUES (?,?,?,?,?,?,?)", [
            ("p.example", "dns", "p.example", P, "2026-12-01", "unsigned", None),
            ("s.example", "dns", "s.example", S, "2026-12-01", "wallet", None),
            ("api.settlewatch.com", "dns", "settlewatch.com", SW, "2026-12-01", "wallet", None),
        ])
        now = datetime.now(timezone.utc)
        recent = (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        old = (now - timedelta(days=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = [(P, BUYER, 10), (S, BUYER, 30), (U, BUYER, 60), (SW, BUYER, 1000)]
        for i, (to, frm, usd) in enumerate(rows):
            self.conn.execute("INSERT INTO chain_transfers (tx, log_index, block, ts, to_addr, from_addr, value) "
                              "VALUES (?,?,?,?,?,?,?)", (f"0x{i:064x}", 0, head - 10, recent, to, frm, usd * 10**6))
        self.conn.execute("INSERT INTO chain_transfers (tx, log_index, block, ts, to_addr, from_addr, value) "
                          "VALUES (?,?,?,?,?,?,?)", ("0x" + "9" * 64, 0, head - 10, old, P, BUYER, 500 * 10**6))
        self.conn.commit()

    def tearDown(self):
        self.conn.close()
        config.DB_PATH = self.old
        self.tmp.cleanup()

    def test_shares_leave_out_settle_watch_and_old_payments(self):
        r = provenindex.compute(self.conn)
        self.assertEqual(r["usd_total"], 100.0)          # SW's $1000 and the 20-day-old $500 are out
        self.assertEqual(r["share_proven"], 0.4)         # P + S
        self.assertEqual(r["share_strongest"], 0.3)      # S only (signed DNS)
        self.assertEqual((r["addresses_paid"], r["addresses_paid_proven"]), (3, 2))

    def test_a_seller_paying_itself_is_not_demand(self):
        self.conn.execute("INSERT INTO chain_transfers (tx, log_index, block, ts, to_addr, from_addr, value) "
                          "VALUES (?,?,?,?,?,?,?)", ("0x" + "8" * 64, 0, 29_999_990, db.now(), U, U, 900 * 10**6))
        self.conn.commit()
        self.assertEqual(provenindex.compute(self.conn)["usd_total"], 100.0)

    def test_one_reading_a_day_and_a_page_that_names_no_one(self):
        today, series = provenindex.record(self.conn)
        provenindex.record(self.conn)
        self.assertEqual(len(series), 1)
        out = provenindex.export(today, series, "terms", "url")
        html = provenindex.page_html(today, series, pages.page, pages.esc)
        self.assertIn("40.0%", html)
        for secret in (P, S, U, SW, BUYER, "p.example", "s.example"):
            self.assertNotIn(secret, html)
            self.assertNotIn(secret, json.dumps(out))


if __name__ == "__main__":
    unittest.main()
