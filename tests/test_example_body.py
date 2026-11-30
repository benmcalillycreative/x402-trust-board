"""Sellers that price by input list the price of their own example request (the Bazaar listing's
extensions.bazaar.info.input.body). The probe sends that example, so the quote it gets is comparable
with the listing instead of a default bundle or maximum that would read as a 10x overcharge."""
import base64
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("X402T_DATA_DIR", tempfile.mkdtemp())
os.environ["X402T_ALLOW_PRIVATE"] = "1"

from x402trust import config, db, probe  # noqa: E402

config.ALLOW_PRIVATE = True
USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
SEEN = []


class Seller(BaseHTTPRequestHandler):
    """$0.002 per review; with no reviews in the body it quotes the $0.03 business report."""

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        SEEN.append(body)
        amount = str(2000 * len(body["reviewTexts"])) if body.get("reviewTexts") else "30000"
        terms = {"x402Version": 2, "resource": {"url": "x"}, "accepts": [
            {"scheme": "exact", "network": "eip155:8453", "amount": amount, "asset": USDC,
             "payTo": "0x1111111111111111111111111111111111111111", "maxTimeoutSeconds": 60}]}
        self.send_response(402)
        self.send_header("PAYMENT-REQUIRED", base64.b64encode(json.dumps(terms).encode()).decode())
        self.end_headers()


class ExampleBody(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Seller)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}/ai/review-analyze"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def test_parses_only_json_objects_and_lists(self):
        def lj(body):
            return {"listing_json": json.dumps({"extensions": {"bazaar": {"info": {"input": {"body": body}}}}})}
        self.assertEqual(probe.example_body(lj({"a": 1})), b'{"a":1}')
        self.assertIsNone(probe.example_body({"listing_json": None}))
        self.assertIsNone(probe.example_body(lj({})))
        self.assertIsNone(probe.example_body({"listing_json": "not json"}))
        self.assertIsNone(probe.example_body({"listing_json": "[1, 2]"}))
        self.assertIsNone(probe.example_body(lj("a string")))
        self.assertIsNone(probe.example_body(lj({"x": "a" * 20000})))
        self.assertIsNone(probe.example_body({}))

    def test_probe_sends_the_listing_example(self):
        listing = {"resource": self.url, "accepts": [{"scheme": "exact", "amount": "2000"}],
                   "extensions": {"bazaar": {"info": {"input": {
                       "method": "POST", "bodyType": "json",
                       "body": {"businessName": "Example Bistro", "output": "reviews_only",
                                "reviewTexts": ["Great food but a long wait."]}}}}}}
        with tempfile.TemporaryDirectory() as d:
            conn = db.connect(Path(d) / "t.db")
            now = db.now()
            conn.execute("INSERT INTO endpoints (resource, host, first_seen, last_seen, method, listed_amount, "
                         "catalog_json) VALUES (?,?,?,?,?,?,?)",
                         (self.url, "127.0.0.1", now, now, "POST", "2000", json.dumps(listing)))
            conn.commit()
            row = dict(conn.execute(f"SELECT e.resource, e.method, e.pay_to, e.listed_amount, "
                                    f"{probe.EXAMPLE_BODY_SQL} FROM endpoints e").fetchone())
        SEEN.clear()
        result = probe.probe_one(row)
        self.assertEqual(SEEN[-1]["reviewTexts"], ["Great food but a long wait."])
        self.assertEqual(result["quoted_amount"], "2000", "same request as the listing, same price")

        SEEN.clear()
        bare = probe.probe_one({**row, "listing_json": None})
        self.assertEqual(SEEN[-1], {})
        self.assertEqual(bare["quoted_amount"], "30000", "without the example it quotes something else")


if __name__ == "__main__":
    unittest.main()
