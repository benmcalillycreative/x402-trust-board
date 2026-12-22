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

    def proof(self, host, source, address, signer="unsigned"):
        self.conn.execute("INSERT INTO payout_proofs (host, source, domain, address, issued, signer) VALUES (?,?,?,?,?,?)",
                          (host, source, host, address, None, signer))

    def endpoint(self, host, address):
        self.conn.execute("INSERT INTO endpoints (resource, host, pay_to, first_seen, last_seen) VALUES (?,?,?,?,?)",
                          (f"https://{host}/x", host, address, db.now(), db.now()))

    def test_a_manifest_is_not_a_proof(self):
        """The Dec 16-22 bug: a directory's /.well-known/x402 named big sellers' wallets, and all their money counted."""
        self.proof("directory.example", "manifest", U)
        self.assertEqual(provenindex.compute(self.conn)["share_proven"], 0.4)

    def test_naming_someone_elses_wallet_proves_nothing(self):
        self.endpoint("bigseller.example", U)
        self.proof("directory.example", "dns", U)
        self.assertEqual(provenindex.compute(self.conn)["share_proven"], 0.4)
        self.proof("bigseller.example", "site", U)          # the seller itself proves it, but the directory
        self.endpoint("directory.example", U)               # is a site that proves it too: nobody unproven asks
        self.assertEqual(provenindex.compute(self.conn)["share_proven"], 1.0)

    def test_a_signed_proof_counts_whoever_else_asks(self):
        self.endpoint("reseller.example", S)
        self.assertEqual(provenindex.compute(self.conn)["share_proven"], 0.4)
        self.endpoint("reseller.example.org", P)            # P's proof is unsigned and someone else asks for it
        self.assertEqual(provenindex.compute(self.conn)["share_proven"], 0.3)

    def test_old_readings_are_recomputed_or_dropped(self):
        self.proof("directory.example", "manifest", U)
        self.conn.execute(provenindex.SCHEMA.strip().rstrip(";"))
        day = lambda n: (datetime.now(timezone.utc) - timedelta(days=n)).strftime("%Y-%m-%d")
        for n in (0, 200):
            self.conn.execute("INSERT INTO proven_index VALUES (?,?)", (day(n), json.dumps(
                {"date": day(n), "share_proven": 0.9, "share_strongest": 0, "usd_total": 1, "addresses_paid_proven": 9})))
        self.conn.execute("INSERT INTO proven_index VALUES (?,?)", (day(1), json.dumps(
            {"date": day(1), "share_proven": 0.9, "share_strongest": 0, "usd_total": 1, "addresses_paid_proven": 9})))
        _, series = provenindex.record(self.conn)
        self.assertNotIn(day(200), [d["date"] for d in series], "no payment data left to recompute it from")
        self.assertEqual({d["method"] for d in series}, {provenindex.METHOD})
        self.assertNotIn(0.9, [d["share_proven"] for d in series])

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
