"""History that used to be overwritten: listings, grades and flags, payout proofs, on-chain day totals, raw 402
answers, and the daily encrypted backup."""

import datetime as dt
import gzip
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from pathlib import Path

from x402trust import backup, config, db, history, payout


class HistoryCase(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.old = (config.DATA_DIR, config.DB_PATH)
        config.DATA_DIR, config.DB_PATH = self.dir, self.dir / "trust.db"
        self.conn = db.connect()

    def tearDown(self):
        self.conn.close()
        config.DATA_DIR, config.DB_PATH = self.old
        shutil.rmtree(self.dir, ignore_errors=True)

    def add(self, resource="https://s.example/x", pay_to="0xaa", amount="10000", ts="2026-12-01T00:00:00Z"):
        self.conn.execute("INSERT INTO endpoints (resource, host, first_seen, last_seen, pay_to, listed_amount, "
                          "network, catalog_json) VALUES (?,?,?,?,?,?,?,?)",
                          (resource, "s.example", ts, ts, pay_to, amount, "eip155:8453", '{"v":1}'))

    def events(self, resource="https://s.example/x"):
        return [(r["event"], r["pay_to"], r["listed_amount"]) for r in self.conn.execute(
            "SELECT * FROM listing_history WHERE resource=? ORDER BY rowid", (resource,))]


class ListingHistory(HistoryCase):
    def test_new_changed_delisted_relisted(self):
        self.add()
        # a crawl that changes nothing the listing advertises adds no row
        self.conn.execute("UPDATE endpoints SET last_seen='2026-12-02T00:00:00Z', l30_calls=5, delisted=0 "
                          "WHERE resource='https://s.example/x'")
        self.conn.execute("UPDATE endpoints SET pay_to='0xbb', last_seen='2026-12-03T00:00:00Z' "
                          "WHERE resource='https://s.example/x'")
        self.conn.execute("UPDATE endpoints SET delisted=1 WHERE resource='https://s.example/x'")
        self.conn.execute("UPDATE endpoints SET delisted=0, listed_amount='20000' WHERE resource='https://s.example/x'")
        ev = self.events()
        self.assertEqual(ev[:3], [("new", "0xaa", "10000"), ("changed", "0xbb", "10000"), ("delisted", "0xbb", "10000")])
        # one update that relists and reprices records both (SQLite picks the order the triggers fire in)
        self.assertEqual(sorted(ev[3:]), [("changed", "0xbb", "20000"), ("relisted", "0xbb", "20000")])
        row = self.conn.execute("SELECT ts, catalog_json FROM listing_history WHERE event='changed' "
                                "ORDER BY rowid LIMIT 1").fetchone()
        self.assertEqual((row["ts"], row["catalog_json"]), ("2026-12-03T00:00:00Z", '{"v":1}'))

    def test_baseline_once_for_an_existing_database(self):
        self.add()
        self.conn.execute("DELETE FROM listing_history")
        self.conn.commit()
        history.migrate(self.conn)
        history.migrate(self.conn)  # a second connect doesn't add another baseline
        self.assertEqual(self.events(), [("baseline", "0xaa", "10000")])


class ScoresHistory(HistoryCase):
    def score(self, grade, flags, ts):
        self.conn.execute("DELETE FROM scores")
        self.conn.execute("INSERT OR REPLACE INTO scores (resource, computed_at, grade, score, flags) VALUES "
                          "(?,?,?,?,?)", ("https://s.example/x", ts, grade, 90, json.dumps(flags)))

    def test_only_changes_are_kept(self):
        self.score("A", [], "2026-12-01T00:00:00Z")
        self.score("A", [], "2026-12-01T06:00:00Z")
        self.score("A", ["payout_changed"], "2026-12-01T12:00:00Z")
        self.score("A", ["payout_changed"], "2026-12-01T18:00:00Z")
        self.score("B", ["payout_changed"], "2026-12-02T00:00:00Z")
        rows = [(r["ts"], r["grade"], r["flags"]) for r in self.conn.execute(
            "SELECT * FROM scores_history ORDER BY rowid")]
        self.assertEqual(rows, [("2026-12-01T00:00:00Z", "A", "[]"),
                                ("2026-12-01T12:00:00Z", "A", '["payout_changed"]'),
                                ("2026-12-02T00:00:00Z", "B", '["payout_changed"]')])


class PayoutHistory(HistoryCase):
    def test_each_distinct_record_once(self):
        self.conn.executescript(payout.SCHEMA)
        for _ in range(3):  # the board rewrites payout_proofs on every read
            self.conn.execute("DELETE FROM payout_proofs")
            self.conn.execute("INSERT INTO payout_proofs VALUES ('s.example','dns','s.example','0xaa',NULL,'unsigned',NULL)")
        self.conn.execute("DELETE FROM payout_proofs")
        self.conn.execute("INSERT INTO payout_proofs VALUES ('s.example','dns','s.example','0xbb','2026-12-04','wallet',NULL)")
        rows = [(r["address"], r["signer"]) for r in self.conn.execute("SELECT * FROM payout_history ORDER BY rowid")]
        self.assertEqual(rows, [("0xaa", "unsigned"), ("0xbb", "wallet")])


class ChainDaily(HistoryCase):
    def test_whole_days_rolled_up_before_delete(self):
        from x402trust import chain
        self.conn.executescript(chain.SCHEMA)
        rows = [("t1", 0, 1, "2026-11-01T01:00:00Z", "0xseller", "0xp1", 10000),
                ("t2", 0, 2, "2026-11-01T23:00:00Z", "0xseller", "0xp2", 20000),
                ("t3", 0, 3, "2026-11-02T05:00:00Z", "0xseller", "0xp1", 30000)]
        self.conn.executemany("INSERT INTO chain_transfers VALUES (?,?,?,?,?,?,?)", rows)
        cut = history.roll_up_base(self.conn, "2026-11-02")  # the cutoff fell on Nov 2: Nov 2 stays raw
        self.conn.execute("DELETE FROM chain_transfers WHERE ts < ?", (cut,))
        daily = self.conn.execute("SELECT day, payments, usdc, counterparties FROM chain_daily").fetchall()
        self.assertEqual([tuple(r) for r in daily], [("2026-11-01", 2, 30000, 2)])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM chain_transfers").fetchone()[0], 1)
        history.roll_up_base(self.conn, "2026-11-02")  # running again never double counts
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM chain_daily").fetchone()[0], 1)


class RawAnswers(HistoryCase):
    def test_raw_lines_with_probe_ids_and_no_cookies(self):
        rec = history.raw_record(402, [("PAYMENT-REQUIRED", "abc"), ("Set-Cookie", "s=1")], b'{"x402Version":1}')
        w = history.RawWriter()
        w.write(7, {"resource": "https://s.example/x", "ts": "2026-12-08T01:00:00Z", "outcome": "healthy"}, rec)
        w.write(8, {"resource": "https://s.example/y", "ts": "2026-12-08T01:00:01Z", "outcome": "unreachable"}, None)
        w.close()
        w.write(9, {"resource": "https://s.example/z", "ts": "2026-12-08T02:00:00Z", "outcome": "free"},
                history.raw_record(200, [], b"x" * 50000))
        w.close()
        with gzip.open(self.dir / "raw" / "2026-12-08.jsonl.gz", "rt") as f:
            lines = [json.loads(line) for line in f]
        self.assertEqual([x["id"] for x in lines], [7, 9])
        self.assertEqual(lines[0]["headers"], [["PAYMENT-REQUIRED", "abc"]])
        self.assertEqual((len(lines[1]["body"]), lines[1]["body_bytes"]), (history.BODY_CAP_402, 50000))
        self.assertEqual(len(history.raw_record(404, [], b"y" * 5000)["body"]), history.BODY_CAP_OTHER)


@unittest.skipUnless(shutil.which("openssl"), "needs openssl")
class Backup(HistoryCase):
    def setUp(self):
        super().setUp()
        self.add()
        self.conn.commit()
        self.saved = {k: getattr(config, k) for k in ("BACKUP_R2_ACCOUNT", "BACKUP_R2_BUCKET", "BACKUP_R2_KEY_ID",
                                                       "BACKUP_R2_SECRET", "BACKUP_PASSPHRASE")}
        config.BACKUP_PASSPHRASE = "correct horse battery staple"
        config.BACKUP_R2_ACCOUNT, config.BACKUP_R2_BUCKET = "acct", "bucket"
        config.BACKUP_R2_KEY_ID, config.BACKUP_R2_SECRET = "KEY", "SECRET"
        self.sent = []

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(config, k, v)
        super().tearDown()

    def opener(self, req, timeout=None):
        body = req.data.read() if hasattr(req.data, "read") else req.data
        self.sent.append((req.get_method(), req.full_url, dict(req.header_items()), body))

        class R:
            status = 200
            def __enter__(s): return s
            def __exit__(s, *a): return False
        return R()

    def test_encrypted_upload_that_decrypts_to_the_database(self):
        now = dt.datetime(2026, 12, 6, 12, tzinfo=dt.timezone.utc)  # a Sunday
        (self.dir / "raw").mkdir()
        with gzip.open(self.dir / "raw" / "2026-12-05.jsonl.gz", "wt") as f:
            f.write('{"id":1}\n')
        with gzip.open(self.dir / "raw" / "2026-12-06.jsonl.gz", "wt") as f:  # today's: not yet
            f.write('{"id":2}\n')
        self.assertEqual(backup.run(now=now, log=lambda *_: None, opener=self.opener), "uploaded")
        urls = [u for _, u, _, _ in self.sent]
        self.assertEqual(urls, ["https://acct.r2.cloudflarestorage.com/bucket/daily/trust-2026-12-06.db.gz.enc",
                                "https://acct.r2.cloudflarestorage.com/bucket/weekly/trust-2026-12-06.db.gz.enc",
                                "https://acct.r2.cloudflarestorage.com/bucket/raw/raw-2026-12-05.jsonl.gz.enc"])
        self.assertTrue(all(h.get("Authorization", "").startswith("AWS4-HMAC-SHA256 Credential=KEY/")
                            and "/auto/s3/aws4_request" in h["Authorization"]
                            for _, _, h, _ in self.sent))
        self.assertEqual(self.sent[1][2]["X-amz-copy-source"], "/bucket/daily/trust-2026-12-06.db.gz.enc")
        # The upload decrypts back to a working database.
        enc = self.dir / "backups" / "x.enc"
        enc.write_bytes(self.sent[0][3])
        import subprocess
        out = subprocess.run([backup.openssl(), "enc", "-d", "-aes-256-cbc", "-pbkdf2", "-iter", "200000",
                              "-pass", "pass:correct horse battery staple", "-in", str(enc)],
                             capture_output=True, check=True).stdout
        restored = self.dir / "restored.db"
        restored.write_bytes(gzip.decompress(out))
        r = sqlite3.connect(restored).execute("SELECT resource FROM endpoints").fetchall()
        self.assertEqual(r, [("https://s.example/x",)])
        # once a day; the raw day isn't sent twice
        self.assertEqual(backup.run(now=now, log=lambda *_: None, opener=self.opener), "already done today")
        self.sent.clear()
        backup.run(now=now + dt.timedelta(days=1), log=lambda *_: None, opener=self.opener)
        self.assertEqual([u.rsplit("/", 2)[-2] for _, u, _, _ in self.sent], ["daily", "raw"])  # only 12-06's raw

    def test_never_unencrypted(self):
        config.BACKUP_PASSPHRASE = ""
        self.assertEqual(backup.run(log=lambda *_: None, opener=self.opener), "no passphrase")
        self.assertEqual(self.sent, [])
        self.assertFalse(list((self.dir / "backups").glob("*.db*")))

    def test_local_copy_without_r2(self):
        config.BACKUP_R2_SECRET = ""
        self.assertEqual(backup.run(log=lambda *_: None, opener=self.opener), "local only")
        self.assertEqual(self.sent, [])
        self.assertEqual(len(list((self.dir / "backups").glob("trust-*.db.gz.enc"))), 1)


class SigV4(unittest.TestCase):
    def test_aws_documented_example(self):
        # AWS's published Signature Version 4 example (S3 GET /test.txt with a Range header).
        empty = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        h = backup.sign("GET", "https://examplebucket.s3.amazonaws.com/test.txt", {"Range": "bytes=0-9"},
                        "AKIAIOSFODNN7EXAMPLE", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
                        dt.datetime(2013, 5, 24, tzinfo=dt.timezone.utc), region="us-east-1", payload_hash=empty)
        self.assertTrue(h["Authorization"].endswith(
            "Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41"))


if __name__ == "__main__":
    unittest.main()
