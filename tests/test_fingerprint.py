"""Daily history fingerprints: a chain of day files, recomputable from any later copy of the database, each
timestamped through OpenTimestamps calendars (stubbed here)."""

import datetime as dt
import gzip
import hashlib
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from x402trust import config, db, fingerprint

PENDING_TAG = bytes.fromhex("83dfe30d2ef90c8e")


def pending_reply(url):
    """What a calendar returns for a new digest: a timestamp with one pending attestation naming the calendar."""
    uri = url.encode()
    payload = fingerprint._varuint(len(uri)) + uri
    return b"\x00" + PENDING_TAG + fingerprint._varuint(len(payload)) + payload


def bitcoin_reply(height=930000):
    """What a calendar returns once its commitment is in a block: a path ending at a block header attestation."""
    att = fingerprint._varuint(height)
    return (b"\xf0\x20" + b"\x11" * 32 + b"\x08" + b"\x00" + fingerprint.BITCOIN_TAG
            + fingerprint._varuint(len(att)) + att)


class Calendar:
    def __init__(self, fail=()):
        self.fail, self.seen = set(fail), []

    confirmed = False

    def __call__(self, req, timeout=None):
        url = req.full_url
        if any(url.startswith(f) for f in self.fail):
            raise OSError("calendar down")
        if "/timestamp/" in url:
            self.seen.append((url, None))
            if not self.confirmed:
                import urllib.error
                raise urllib.error.HTTPError(url, 404, "Pending confirmation in Bitcoin blockchain", {}, None)
            return io.BytesIO(bitcoin_reply())
        assert req.get_method() == "POST" and url.endswith("/digest") and len(req.data) == 32
        self.seen.append((url, req.data))
        return io.BytesIO(pending_reply(url[:-len("/digest")]))


class FingerprintCase(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.old = (config.DATA_DIR, config.DB_PATH)
        config.DATA_DIR, config.DB_PATH = self.dir, self.dir / "trust.db"
        self.conn = db.connect()
        self.raw = self.dir / "raw"
        self.raw.mkdir()

    def tearDown(self):
        self.conn.close()
        config.DATA_DIR, config.DB_PATH = self.old
        shutil.rmtree(self.dir, ignore_errors=True)

    def probe(self, ts, outcome="healthy", resource="https://s.example/x"):
        self.conn.execute("INSERT INTO probes (resource, ts, outcome) VALUES (?, ?, ?)", (resource, ts, outcome))
        self.conn.commit()

    def raw_day(self, day, lines):
        with gzip.open(self.raw / f"{day}.jsonl.gz", "at") as f:
            for ln in lines:
                f.write(ln + "\n")

    def run_at(self, when, cal=None):
        cal = cal or Calendar()
        made = fingerprint.run(self.conn, now=dt.datetime.fromisoformat(when), log=lambda *_: None,
                               opener=cal, raw_dir=self.raw)
        return made, cal

    def index(self):
        return fingerprint.read_index(self.dir / "fingerprints")

    def test_first_run_covers_everything_then_one_file_per_day_in_a_chain(self):
        self.probe("2026-12-18T05:00:00Z")
        self.probe("2026-12-19T05:00:00Z")
        self.raw_day("2026-12-19", ['{"id":2}'])
        made, _ = self.run_at("2026-12-20T03:00:00+00:00")
        self.assertEqual([d for d, _ in made], ["2026-12-19"])
        first = json.loads(made[0][1])
        self.assertIsNone(first["from"])
        self.assertEqual(first["previous"], fingerprint.GENESIS)
        # Same day again: nothing new.
        self.assertEqual(self.run_at("2026-12-20T09:00:00+00:00")[0], [])
        # Two days later: one file per missed day, each naming the one before.
        self.probe("2026-12-20T05:00:00Z")
        made, _ = self.run_at("2026-12-22T03:00:00+00:00")
        self.assertEqual([d for d, _ in made], ["2026-12-20", "2026-12-21"])
        idx = self.index()
        self.assertEqual([d for d, _ in idx], ["2026-12-19", "2026-12-20", "2026-12-21"])
        for (_, prev_link), (day, link) in zip(idx, idx[1:]):
            body = (self.dir / "fingerprints" / f"{day}.json").read_bytes()
            self.assertEqual(hashlib.sha256(body).hexdigest(), link)
            rec = json.loads(body)
            self.assertEqual(rec["previous"], prev_link)
            self.assertEqual((rec["from"], rec["to"]), (day, day))

    def test_a_published_day_recomputes_exactly_and_an_edit_is_caught(self):
        self.probe("2026-12-19T05:00:00Z")
        self.probe("2026-12-20T05:00:00Z", outcome="broken_402")
        self.raw_day("2026-12-20", ['{"id":2,"status":402}'])
        self.run_at("2026-12-20T03:00:00+00:00")
        self.run_at("2026-12-21T03:00:00+00:00")
        self.assertTrue(fingerprint.check(self.conn, "2026-12-20", log=lambda *_: None, raw_dir=self.raw))
        # Later activity on other days doesn't disturb a finished day.
        self.probe("2026-12-21T05:00:00Z")
        self.assertTrue(fingerprint.check(self.conn, "2026-12-20", log=lambda *_: None, raw_dir=self.raw))
        # Rewriting what the board said that day is caught.
        self.conn.execute("UPDATE probes SET outcome='healthy' WHERE ts LIKE '2026-12-20%'")
        self.assertFalse(fingerprint.check(self.conn, "2026-12-20", log=lambda *_: None, raw_dir=self.raw))

    def test_raw_answers_count_by_content_not_by_compression(self):
        self.raw_day("2026-12-20", ['{"id":1}', '{"id":2}'])
        a = fingerprint.raw_part(self.raw, "2026-12-20", "2026-12-20")
        data = gzip.open(self.raw / "2026-12-20.jsonl.gz").read()
        (self.raw / "2026-12-20.jsonl.gz").write_bytes(gzip.compress(data, compresslevel=1))
        self.assertEqual(fingerprint.raw_part(self.raw, "2026-12-20", "2026-12-20"), a)
        self.raw_day("2026-12-20", ['{"id":3}'])
        self.assertNotEqual(fingerprint.raw_part(self.raw, "2026-12-20", "2026-12-20"), a)

    def test_columns_added_later_do_not_break_an_old_day(self):
        self.probe("2026-12-19T05:00:00Z")
        self.run_at("2026-12-20T03:00:00+00:00")
        self.conn.execute("ALTER TABLE probes ADD COLUMN later_field TEXT")
        self.assertTrue(fingerprint.check(self.conn, "2026-12-19", log=lambda *_: None, raw_dir=self.raw))

    def test_each_day_gets_one_proof_per_calendar_and_a_down_calendar_is_retried(self):
        self.probe("2026-12-19T05:00:00Z")
        cal = Calendar(fail=["https://b.pool"])
        self.run_at("2026-12-20T03:00:00+00:00", cal)
        d = self.dir / "fingerprints"
        self.assertTrue((d / "2026-12-19.json.a.ots").exists())
        self.assertFalse((d / "2026-12-19.json.b.ots").exists())
        self.run_at("2026-12-20T09:00:00+00:00", Calendar())
        self.assertTrue((d / "2026-12-19.json.b.ots").exists())
        # A proof once saved isn't replaced.
        before = (d / "2026-12-19.json.a.ots").read_bytes()
        self.run_at("2026-12-20T15:00:00+00:00", Calendar())
        self.assertEqual((d / "2026-12-19.json.a.ots").read_bytes(), before)

    def test_proof_file_commits_to_the_day_file(self):
        self.probe("2026-12-19T05:00:00Z")
        _, cal = self.run_at("2026-12-20T03:00:00+00:00")
        d = self.dir / "fingerprints"
        body = (d / "2026-12-19.json").read_bytes()
        ots = (d / "2026-12-19.json.a.ots").read_bytes()
        self.assertTrue(ots.startswith(fingerprint.OTS_MAGIC + b"\x01\x08" + hashlib.sha256(body).digest()))
        # file digest -> append 16-byte nonce -> sha256 is exactly what the calendar was sent.
        rest = ots[len(fingerprint.OTS_MAGIC) + 2 + 32:]
        self.assertEqual(rest[:2], b"\xf0\x10")
        nonce = rest[2:18]
        sent = dict(cal.seen)["https://a.pool.opentimestamps.org/digest"]
        self.assertEqual(hashlib.sha256(hashlib.sha256(body).digest() + nonce).digest(), sent)
        self.assertEqual(rest[18:19], b"\x08")
        self.assertEqual(rest[19:], pending_reply("https://a.pool.opentimestamps.org"))

    def test_pending_proofs_are_upgraded_once_bitcoin_confirms(self):
        import os
        self.probe("2026-12-19T05:00:00Z")
        self.run_at("2026-12-20T03:00:00+00:00")
        out = self.dir / "fingerprints" / "2026-12-19.json.a.ots"
        pending = out.read_bytes()
        commitment, at, url = fingerprint.pending_commitment(pending)
        self.assertEqual(url, "https://a.pool.opentimestamps.org")
        # Too soon: not even asked.
        cal = Calendar()
        self.run_at(dt.datetime.fromtimestamp(out.stat().st_mtime + 600, dt.timezone.utc).isoformat(), cal)
        self.assertFalse([u for u, _ in cal.seen if "/timestamp/" in u])
        # Later but not in a block yet: asked for exactly that commitment, file unchanged.
        later = dt.datetime.fromtimestamp(out.stat().st_mtime + 4 * 3600, dt.timezone.utc).isoformat()
        cal = Calendar()
        self.run_at(later, cal)
        asked = [u for u, _ in cal.seen if "/timestamp/" in u]
        self.assertIn("https://a.pool.opentimestamps.org/timestamp/" + commitment.hex(), asked)
        self.assertEqual(out.read_bytes(), pending)
        # Confirmed: the Bitcoin path is added beside the pending attestation, and it's never asked again.
        cal = Calendar()
        cal.confirmed = True
        self.run_at(later, cal)
        done = out.read_bytes()
        self.assertEqual(done, pending[:at] + b"\xff" + pending[at:] + bitcoin_reply())
        self.assertIsNone(fingerprint.pending_commitment(done))
        os.utime(out, (0, 0))
        cal = Calendar()
        cal.confirmed = True
        self.run_at(later, cal)
        self.assertEqual(out.read_bytes(), done)

    def test_index_is_published_with_an_explanation(self):
        self.probe("2026-12-19T05:00:00Z")
        self.run_at("2026-12-20T03:00:00+00:00")
        text = (self.dir / "fingerprints" / "index.txt").read_text()
        self.assertTrue(text.startswith("# Settle Watch history fingerprints"))
        self.assertIn("ots verify", text)


if __name__ == "__main__":
    unittest.main()
