"""A POST seller priced per request behind one flat listing isn't called an overcharge: the probe asks again for the
smallest job, and a lower quote to the same payee reads as per-request pricing."""

import http.server
import json
import tempfile
import threading
import unittest
from pathlib import Path

from x402trust import config, crawl, db, probe, report, score

USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
PAY = "0x" + "c7" * 20
OTHER = "0x" + "d8" * 20
SEEN = []


def offer(amount, pay_to=PAY):
    return {"scheme": "exact", "network": "eip155:8453", "asset": USDC, "amount": str(amount), "payTo": pay_to,
            "maxTimeoutSeconds": 300}


def listing(path):
    return {"resource": f"{BASE}{path}", "type": "http", "x402Version": 2, "accepts": [offer(1000)],
            "extensions": {"bazaar": {"info": {"input": {"type": "http", "method": "POST",
                                                         "body": {"model": "m", "max_tokens": 4096}}}}}}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        items = [listing(p) for p in ("/llm", "/switch", "/flat")]
        body = json.dumps({"items": items, "pagination": {"total": len(items)}}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        SEEN.append((self.path, req))
        tokens = req.get("max_tokens", 4096)
        if self.path == "/llm":        # priced per output token, same payee
            o = offer(max(1000, tokens * 1540))
        elif self.path == "/switch":   # cheaper small job, but to another wallet
            o = offer(1000, OTHER) if tokens == 1 else offer(6_300_000)
        else:                          # the same high price whatever is asked
            o = offer(6_300_000)
        self.send_response(402)
        self.end_headers()
        self.wfile.write(json.dumps({"x402Version": 2, "accepts": [o]}).encode())


SERVER = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
BASE = f"http://127.0.0.1:{SERVER.server_address[1]}"


class PriceByRequest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.saved = (config.DISCOVERY_URL, config.ALLOW_PRIVATE, config.CRAWL_DELAY)
        config.DISCOVERY_URL = f"{BASE}/discovery"
        config.ALLOW_PRIVATE = True
        config.CRAWL_DELAY = 0
        threading.Thread(target=SERVER.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        SERVER.shutdown()
        config.DISCOVERY_URL, config.ALLOW_PRIVATE, config.CRAWL_DELAY = cls.saved

    def test_smaller_body(self):
        self.assertEqual(json.loads(probe.smaller_body(b'{"model":"m","max_tokens":4096,"messages":[{"n":3}]}')),
                         {"model": "m", "max_tokens": 1, "messages": [{"n": 1}]})
        self.assertIsNone(probe.smaller_body(b'{"query":"x","size":"1024x1024"}'), "nothing to shrink")
        self.assertIsNone(probe.smaller_body(b"not json"))
        self.assertIsNone(probe.smaller_body(b'{"max_tokens":true}'))

    def test_per_request_pricing_is_not_an_overcharge(self):
        conn = db.connect(Path(tempfile.mkdtemp()) / "t.db")
        crawl.run(conn, log=lambda *_: None)
        probe.run(conn, log=lambda *_: None)
        score.run(conn, log=lambda *_: None)
        rows = {r["resource"].rsplit("/", 1)[1]: r for r in report.load(conn)}
        self.assertIn("price_by_request", rows["llm"]["flags"])
        self.assertFalse({"overcharge_2x", "overcharge_10x"} & set(rows["llm"]["flags"]))
        self.assertIn("overcharge_10x", rows["switch"]["flags"], "a smaller quote to another wallet proves nothing")
        self.assertIn("overcharge_10x", rows["flat"]["flags"], "no smaller quote: still an overcharge")
        self.assertEqual(score.severity("price_by_request"), "info")
        smaller = [b for p, b in SEEN if p == "/llm" and b.get("max_tokens") == 1]
        self.assertEqual(smaller, [{"model": "m", "max_tokens": 1}], "one extra unpaid request, smallest job")


if __name__ == "__main__":
    unittest.main()
