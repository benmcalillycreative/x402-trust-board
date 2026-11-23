"""Paywall gaps visible without paying: twin routes, cached copies, publicly cacheable 402s. Findings
stay private (a file in the data dir), and an honest route produces none."""

import http.server
import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from x402trust import config, crawl, db, paywall, probe

USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
PAY = "0x" + "d5" * 20
TERMS = json.dumps({"x402Version": 2, "accepts": [{"scheme": "exact", "network": "eip155:8453", "asset": USDC,
                                                    "amount": "1000", "payTo": PAY}]}).encode()
DATA = json.dumps({"temp_c": 21, "city": "Tupelo"}).encode()


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, code, body=b"", ctype="application/json", extra=()):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        for k, v in extra:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = self.path
        if p == "/discovery" or p.startswith("/discovery?"):
            return self.reply(200, json.dumps({"items": ITEMS, "pagination": {"total": len(ITEMS)}}).encode())
        # Exact-match paywall, but the framework also serves /leaky/ and /Leaky.
        if p == "/leaky":
            return self.reply(402, TERMS)
        if p in ("/leaky/", "/Leaky"):
            return self.reply(200, DATA)
        # Every variant is paywalled.
        if p.lower().rstrip("/") == "/safe":
            return self.reply(402, TERMS)
        # Variants answer 200 with only an error, or a web page: not content.
        if p == "/quiet":
            return self.reply(402, TERMS)
        if p == "/quiet/":
            return self.reply(200, b'{"error":"not found"}')
        if p == "/Quiet":
            return self.reply(200, b"<html>docs</html>", "text/html")
        # The 402 tells shared caches they may keep it.
        if p.lower().rstrip("/") == "/cachey":
            return self.reply(402, TERMS, extra=[("Cache-Control", "public, max-age=300")])
        return self.reply(404, b"{}")


SERVER = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
BASE = f"http://127.0.0.1:{SERVER.server_address[1]}"
ITEMS = [{"resource": f"{BASE}{p}", "type": "http", "x402Version": 2,
          "accepts": [{"scheme": "exact", "network": "eip155:8453", "asset": USDC, "amount": "1000", "payTo": PAY}]}
         for p in ("/leaky", "/safe", "/quiet", "/cachey")]


class Variants(unittest.TestCase):
    def test_trailing_slash_and_case(self):
        self.assertEqual(paywall.variants("https://a.example/v1/weather?q=1"),
                         ["https://a.example/v1/weather/?q=1", "https://a.example/v1/Weather?q=1"])
        self.assertEqual(paywall.variants("https://a.example/v1/weather/"),
                         ["https://a.example/v1/weather", "https://a.example/v1/Weather/"])
        self.assertEqual(paywall.variants("https://a.example/"), [])
        self.assertEqual(paywall.variants("https://a.example/v1/123"), ["https://a.example/v1/123/"])

    def test_what_counts_as_content(self):
        j = {"content-type": "application/json"}
        self.assertTrue(paywall.serves_content(200, j, DATA))
        self.assertFalse(paywall.serves_content(200, j, b'{"error":"nope","status":404}'))
        self.assertFalse(paywall.serves_content(200, j, b"{}"))
        self.assertFalse(paywall.serves_content(200, {"content-type": "text/html"}, b"<html></html>"))
        self.assertFalse(paywall.serves_content(402, j, DATA))
        self.assertTrue(paywall.serves_content(200, {"content-type": "image/png"}, b"\x89PNG..."))

    def test_cache_headers(self):
        self.assertTrue(paywall.cache_hit({"cf-cache-status": "HIT"}))
        self.assertTrue(paywall.cache_hit({"age": "120"}))
        self.assertFalse(paywall.cache_hit({"cf-cache-status": "MISS", "age": "0"}))
        self.assertTrue(paywall.publicly_cacheable({"cache-control": "public, max-age=60"}))
        self.assertTrue(paywall.publicly_cacheable({"cache-control": "s-maxage=30"}))
        self.assertFalse(paywall.publicly_cacheable({"cache-control": "private, max-age=60"}))
        self.assertFalse(paywall.publicly_cacheable({"cache-control": "no-store"}))
        self.assertFalse(paywall.publicly_cacheable({}))


class Run(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.saved = (config.DISCOVERY_URL, config.ALLOW_PRIVATE, config.CRAWL_DELAY, config.DATA_DIR)
        config.DISCOVERY_URL = f"{BASE}/discovery"
        config.ALLOW_PRIVATE = True
        config.CRAWL_DELAY = 0
        threading.Thread(target=SERVER.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        SERVER.shutdown()
        config.DISCOVERY_URL, config.ALLOW_PRIVATE, config.CRAWL_DELAY, config.DATA_DIR = cls.saved

    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        config.DATA_DIR = tmp
        self.private = tmp / "private" / "paywall-gaps.json"
        self.conn = db.connect(tmp / "t.db")
        crawl.run(self.conn, log=lambda *_: None)
        probe.run(self.conn, log=lambda *_: None)
        self.saved_cap = paywall.PER_HOST
        paywall.PER_HOST = 10  # all four routes share one test host

    def tearDown(self):
        paywall.PER_HOST = self.saved_cap

    def test_finds_twin_routes_and_cache_policy_privately(self):
        out = paywall.run(self.conn, log=lambda *_: None)
        self.assertEqual(out["checked"], 4)
        found = json.loads(self.private.read_text())["findings"]
        by = sorted((f["resource"].rsplit("/", 1)[1], f["kind"], f["url"].rsplit("/", 1)[-1] or "/") for f in found)
        self.assertEqual(by, [("cachey", "public_cache_policy", "cachey"),
                              ("leaky", "twin_route", "/"),
                              ("leaky", "twin_route", "Leaky")])
        self.assertIn("don't publish", json.loads(self.private.read_text())["note"])

    def test_rechecked_weekly_not_every_cycle(self):
        now = datetime.now(timezone.utc)
        paywall.run(self.conn, log=lambda *_: None, now=now)
        self.assertEqual(paywall.run(self.conn, log=lambda *_: None, now=now + timedelta(days=1))["checked"], 0)
        self.assertEqual(paywall.run(self.conn, log=lambda *_: None, now=now + timedelta(days=8))["checked"], 4)

    def test_never_published(self):
        publish = (Path(__file__).resolve().parent.parent / "publish.sh").read_text()
        self.assertNotIn("paywall", publish)
        self.assertNotIn("private", publish)


if __name__ == "__main__":
    unittest.main()
