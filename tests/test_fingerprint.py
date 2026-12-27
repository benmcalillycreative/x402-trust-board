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


def server_behind(pool):
    """The server a pool address hands the digest to: the one its reply names, and the only one with the finished proof."""
    return {"https://a.pool.opentimestamps.org": "https://alice.btc.calendar.opentimestamps.org",
            "https://b.pool.opentimestamps.org": "https://bob.btc.calendar.opentimestamps.org"}.get(pool, pool)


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
        return io.BytesIO(pending_reply(server_behind(url[:-len("/digest")])))


# The proof published for 2026-12-22, byte for byte: sent to b.pool, answered by bob.btc.calendar.
REAL_PROOF = bytes.fromhex(
    "004f70656e54696d657374616d7073000050726f6f6600bf89e2e884e892940108853773b9662be5e21982e4d6a493240a0f"
    "c59b9a73fab360df7d2b974ac4fe27f01016a62862969f360b8a6413001172bf3e08f00889cf0f6b13c2415f08f0206623a2"
    "639070aa1c9c7413161c80d60b6900faaf60c7fdc21ac72a334518351708f0100d8a2a415a3a397eb4bf3ce8e5f40c5008f1"
    "20d0192a320d5195f414c9132d30abbb4b16509cc6548945907b8258314bc9875008f02055a13219d814338e71e658b991c4"
    "1c4fe8c5956adcaa593ad49d84e3b16e173108f02051faf69f4c014f4dae276687e205e4c0bd58b55401965772146abf046a"
    "378ba308f1046b2b41c5f008a1eb1d316a9fa8250083dfe30d2ef90c8e2c2b68747470733a2f2f626f622e6274632e63616c"
    "656e6461722e6f70656e74696d657374616d70732e6f7267")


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
        self.assertEqual(rest[19:], pending_reply("https://alice.btc.calendar.opentimestamps.org"))

    def test_pending_proofs_are_upgraded_once_bitcoin_confirms(self):
        import os
        self.probe("2026-12-19T05:00:00Z")
        self.run_at("2026-12-20T03:00:00+00:00")
        out = self.dir / "fingerprints" / "2026-12-19.json.a.ots"
        pending = out.read_bytes()
        commitment, at, url = fingerprint.pending_commitment(pending)
        self.assertEqual(url, "https://alice.btc.calendar.opentimestamps.org")
        # Too soon: not even asked.
        cal = Calendar()
        self.run_at(dt.datetime.fromtimestamp(out.stat().st_mtime + 600, dt.timezone.utc).isoformat(), cal)
        self.assertFalse([u for u, _ in cal.seen if "/timestamp/" in u])
        # Later but not in a block yet: asked for exactly that commitment, file unchanged.
        later = dt.datetime.fromtimestamp(out.stat().st_mtime + 4 * 3600, dt.timezone.utc).isoformat()
        cal = Calendar()
        self.run_at(later, cal)
        asked = [u for u, _ in cal.seen if "/timestamp/" in u]
        self.assertIn("https://alice.btc.calendar.opentimestamps.org/timestamp/" + commitment.hex(), asked)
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

    def test_a_real_pending_proof_is_finished_at_the_server_it_names(self):
        # Pool addresses are only a front: the reply names another server, and that's where the finished proof is.
        commitment, at, url = fingerprint.pending_commitment(REAL_PROOF)
        self.assertEqual(url, "https://bob.btc.calendar.opentimestamps.org")
        cal = Calendar()
        self.assertIsNone(fingerprint.upgrade(REAL_PROOF, opener=cal))
        self.assertEqual(cal.seen, [(url + "/timestamp/" + commitment.hex(), None)])
        cal.confirmed = True
        done = fingerprint.upgrade(REAL_PROOF, opener=cal)
        self.assertEqual(done, REAL_PROOF[:at] + b"\xff" + REAL_PROOF[at:] + bitcoin_reply())

    def test_only_known_calendar_operators_are_asked(self):
        for url in ("https://alice.btc.calendar.opentimestamps.org", "https://finney.calendar.eternitywall.com",
                    "https://b.pool.opentimestamps.org"):
            self.assertTrue(fingerprint.is_calendar(url), url)
        for url in ("http://bob.btc.calendar.opentimestamps.org", "https://calendar.opentimestamps.org.evil.example",
                    "https://evilcalendar.opentimestamps.org.example", "https://127.0.0.1", "file:///etc/passwd",
                    "https://x@bob.btc.calendar.opentimestamps.org", "https://bob.btc.calendar.opentimestamps.org:8443", ""):
            self.assertFalse(fingerprint.is_calendar(url), url)

    def test_curl_takes_over_when_python_cannot_shake_hands(self):
        import http.server, os, ssl, subprocess, threading, urllib.error, urllib.request
        from unittest import mock
        got = []

        class H(http.server.BaseHTTPRequestHandler):
            def answer(self, code, body):
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                got.append((self.path, self.headers["Accept"], self.rfile.read(int(self.headers["Content-Length"]))))
                self.answer(200, b"\x00\n\x01reply\n")

            def do_GET(self):
                self.answer(404, b"Pending")

            def log_message(self, *a):
                pass

        cert, key = self.dir / "c.pem", self.dir / "k.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-keyout", str(key), "-out",
                        str(cert), "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"], check=True, capture_output=True)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(cert, key)
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"https://localhost:{srv.server_port}"
        old_tls = mock.patch.object(urllib.request, "urlopen",
                                    side_effect=urllib.error.URLError(ssl.SSLError(1, "sslv3 alert handshake failure")))
        try:
            with old_tls, mock.patch.dict(os.environ, {"CURL_CA_BUNDLE": str(cert), "NO_PROXY": "localhost", "no_proxy": "localhost"}):
                digest = bytes(range(32))
                ots = fingerprint.stamp(digest, base, nonce=b"n" * 16)
                self.assertTrue(ots.endswith(b"\x08\x00\n\x01reply\n"))
                self.assertEqual(got, [("/digest", "application/vnd.opentimestamps.v1", hashlib.sha256(digest + b"n" * 16).digest())])
                with self.assertRaises(urllib.error.HTTPError) as e:
                    fingerprint.fetch(urllib.request.Request(base + "/timestamp/00"))
                self.assertEqual(e.exception.code, 404)
            # curl still checks the certificate itself.
            with old_tls, mock.patch.dict(os.environ, {"NO_PROXY": "localhost", "no_proxy": "localhost"}):
                os.environ.pop("CURL_CA_BUNDLE", None)
                os.environ.pop("SSL_CERT_FILE", None)
                with self.assertRaisesRegex(OSError, "curl"):
                    fingerprint.fetch(urllib.request.Request(base + "/timestamp/00"))
            # A certificate Python itself rejected is never handed to curl.
            bad = urllib.error.URLError(ssl.SSLCertVerificationError(1, "certificate verify failed"))
            with mock.patch.object(urllib.request, "urlopen", side_effect=bad), mock.patch.object(subprocess, "run") as run:
                with self.assertRaises(urllib.error.URLError):
                    fingerprint.fetch(urllib.request.Request(base))
                run.assert_not_called()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_index_is_published_with_an_explanation(self):
        self.probe("2026-12-19T05:00:00Z")
        self.run_at("2026-12-20T03:00:00+00:00")
        text = (self.dir / "fingerprints" / "index.txt").read_text()
        self.assertTrue(text.startswith("# Settle Watch history fingerprints"))
        self.assertIn("ots verify", text)


if __name__ == "__main__":
    unittest.main()
