"""A listing that asks for a payment signature valid for over an hour gets an information-only flag."""

import http.server
import json
import tempfile
import threading
import unittest
from pathlib import Path

from x402trust import config, crawl, db, probe, report, score

USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
PAY = "0x" + "c7" * 20
WINDOWS = {"/week": 604800, "/short": 300, "/none": None, "/gateway": "gateway"}


def offer(window):
    a = {"scheme": "exact", "network": "eip155:8453", "asset": USDC, "amount": "1000", "payTo": PAY}
    if window == "gateway":   # Circle Gateway batched: a week-long authorization is the scheme's requirement
        a.update(maxTimeoutSeconds=604900, extra={"name": "GatewayWalletBatched", "version": "1",
                                                   "verifyingContract": "0x77777777Dcc4d5A8B6E418Fd04D8997ef11000eE"})
        return a
    if window is not None:
        a["maxTimeoutSeconds"] = window
    return a


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/discovery"):
            items = [{"resource": f"{BASE}{p}", "type": "http", "x402Version": 2, "accepts": [offer(w)]}
                     for p, w in WINDOWS.items()]
            body, code = json.dumps({"items": items, "pagination": {"total": len(items)}}).encode(), 200
        else:
            body, code = json.dumps({"x402Version": 2, "accepts": [offer(WINDOWS.get(self.path))]}).encode(), 402
        self.send_response(code)
        self.end_headers()
        self.wfile.write(body)


SERVER = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
BASE = f"http://127.0.0.1:{SERVER.server_address[1]}"


class PaymentWindow(unittest.TestCase):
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

    def test_window_from_listing(self):
        self.assertEqual(score.payment_window({"accepts": [offer(60), offer(604800), {"maxTimeoutSeconds": "x"}]}), 604800)
        self.assertIsNone(score.payment_window({"accepts": [offer(None)]}))
        self.assertIsNone(score.payment_window("not a listing"))
        self.assertIsNone(score.payment_window({"accepts": [offer("gateway")]}), "Gateway's batched window is by design")
        self.assertEqual(score.payment_window({"accepts": [dict(offer(604800), extra={"minValiditySeconds": 604800})]}), 604800,
                         "a declared minValiditySeconds alone isn't Gateway")
        fake = dict(offer(604800), extra={"name": "GatewayWalletBatched", "verifyingContract": "0x" + "ab" * 20})
        self.assertEqual(score.payment_window({"accepts": [fake]}), 604800, "the name on someone else's contract isn't either")
        self.assertEqual(score.severity("long_payment_window"), "info")

    def test_flag_is_information_only(self):
        conn = db.connect(Path(tempfile.mkdtemp()) / "t.db")
        crawl.run(conn, log=lambda *_: None)
        probe.run(conn, log=lambda *_: None)
        score.run(conn, log=lambda *_: None)
        rows = {r["resource"].rsplit("/", 1)[1]: r for r in report.load(conn)}
        self.assertIn("long_payment_window", rows["week"]["flags"])
        self.assertNotIn("long_payment_window", rows["short"]["flags"])
        self.assertNotIn("long_payment_window", rows["none"]["flags"])
        self.assertNotIn("long_payment_window", rows["gateway"]["flags"])
        self.assertEqual(rows["week"]["score"], rows["short"]["score"], "never changes the score")


if __name__ == "__main__":
    unittest.main()
