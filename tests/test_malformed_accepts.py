"""A seller's 402 can carry accepts[] as strings (or one object instead of a list). On Nov 30 that
crashed pick_requirement, which stopped the whole probe run, so scoring never ran and the board went
stale. Bad entries are skipped; a 402 with no usable option is broken_402; and any unexpected error in
one probe is recorded for that endpoint instead of ending the cycle."""
import base64
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("X402T_DATA_DIR", tempfile.mkdtemp())
os.environ["X402T_ALLOW_PRIVATE"] = "1"

from x402trust import config, db, parse, probe, score  # noqa: E402

config.ALLOW_PRIVATE = True
USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
GOOD = {"scheme": "exact", "network": "eip155:8453", "amount": "1000", "asset": USDC,
        "payTo": "0x1111111111111111111111111111111111111111"}


class Seller(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/paused":  # Vercel's page for a switched-off deployment
            self.send_response(402)
            self.send_header("x-vercel-error", "DEPLOYMENT_PAUSED")
            self.end_headers()
            self.wfile.write(b"This deployment is temporarily paused")
            return
        accepts = {"/strings": ["exact", "base"], "/mixed": ["exact", GOOD], "/one": GOOD}[self.path]
        terms = {"x402Version": 2, "resource": {"url": "x"}, "accepts": accepts}
        self.send_response(402)
        self.send_header("PAYMENT-REQUIRED", base64.b64encode(json.dumps(terms).encode()).decode())
        self.end_headers()


class MalformedAccepts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Seller)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def row(self, path):
        return {"resource": self.base + path, "method": "GET", "pay_to": None, "listed_amount": None}

    def test_pick_requirement_skips_non_objects(self):
        self.assertIsNone(parse.pick_requirement(["exact", "base"]))
        self.assertIsNone(parse.pick_requirement("exact"))
        self.assertIsNone(parse.pick_requirement(None))
        self.assertEqual(parse.pick_requirement(["exact", GOOD]), GOOD)
        self.assertEqual(parse.pick_requirement(GOOD), GOOD)

    def test_probe_outcomes(self):
        self.assertEqual(probe.probe_one(self.row("/strings"))["outcome"], "broken_402")
        mixed = probe.probe_one(self.row("/mixed"))
        self.assertEqual((mixed["outcome"], mixed["quoted_amount"]), ("healthy", "1000"))
        self.assertEqual(probe.probe_one(self.row("/one"))["outcome"], "healthy")
        paused = probe.probe_one(self.row("/paused"))
        self.assertEqual(paused["outcome"], "unreachable", "a paused deployment is down, not broken terms")
        self.assertTrue(probe.hosting_paused([], b"<h1>This deployment is temporarily paused</h1>"))
        self.assertFalse(probe.hosting_paused([], b'{"error":"payment_required"}'))

    def test_catalog_with_string_accepts(self):
        ep = {"catalog_json": json.dumps({"accepts": ["exact", GOOD]})}
        score.catalog_terms(ep)  # must not raise

    def test_one_crash_does_not_stop_the_run(self):
        with tempfile.TemporaryDirectory() as d:
            conn = db.connect(Path(d) / "t.db")
            now = db.now()
            for path in ("/mixed", "/one"):
                conn.execute("INSERT INTO endpoints (resource, host, first_seen, last_seen, method) "
                             "VALUES (?,?,?,?,?)", (self.base + path, "127.0.0.1", now, now, "GET"))
            conn.commit()
            real = probe.probe_one

            def flaky(row):
                if row["resource"].endswith("/mixed"):
                    raise AttributeError("'str' object has no attribute 'get'")
                return real(row)

            with mock.patch.object(probe, "probe_one", flaky), mock.patch("x402trust.alerts.watched_resources",
                                                                          return_value=[]):
                counts = probe.run(conn, limit=10, log=lambda *a: None)
            self.assertEqual(counts.get("inconclusive"), 1)
            self.assertEqual(counts.get("healthy"), 1)
            err = conn.execute("SELECT error FROM probes WHERE resource LIKE '%/mixed'").fetchone()[0]
            self.assertIn("probe error", err)


if __name__ == "__main__":
    unittest.main()
