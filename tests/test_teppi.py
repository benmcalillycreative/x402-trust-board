"""Teppi's list of payout addresses that kept payments for nothing usable: read daily, shown beside the
grade (seller page and JSON) and never inside it, dropped when it goes stale."""

import http.server
import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from x402trust import config, crawl, db, pages, probe, report, score, teppi

USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
KEPT = "0x" + "Ab" * 20          # mixed case on Teppi's side; the 402 asks in lower case
FINE = "0x" + "c7" * 20
STATE = {"list": f"{KEPT}\nnot-an-address\n7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU\n", "status": 200, "reads": 0,
         "index_status": 200, "index_reads": 0}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/discovery"):
            items = [{"resource": f"{BASE}{p}", "type": "http", "x402Version": 2,
                      "accepts": [{"scheme": "exact", "network": "eip155:8453", "asset": USDC, "amount": "1000",
                                   "payTo": pay}]} for p, pay in (("/kept", KEPT.lower()), ("/fine", FINE))]
            body, code = json.dumps({"items": items, "pagination": {"total": 2}}).encode(), 200
        elif self.path == "/v1/trust/index":
            STATE["index_reads"] += 1
            lines = [{"url": f"{BASE}/kept/", "method": "GET", "price": "0.001", "band": "low", "tier": "D",
                      "sample_count": 9, "defects": ["empty_body", {"code": "kept_payment"}], "card": "/v1/trust/cap_kept"},
                     {"url": f"{BASE}/kept", "method": "POST", "tier": "C", "sample_count": 2, "card": "/v1/trust/cap_kept_post"},
                     {"url": f"{BASE}/fine", "method": "GET", "tier": "A", "sample_count": 0,
                      "card": "javascript:alert(1)"},
                     {"url": "https://elsewhere.example/x", "tier": "A", "sample_count": 50},
                     "not json", ["a", "list"]]
            body = "\n".join(l if isinstance(l, str) else json.dumps(l) for l in lines).encode()
            code = STATE["index_status"]
        elif self.path == "/v1/policy/payouts?format=plain":
            STATE["reads"] += 1
            body, code = STATE["list"].encode(), STATE["status"]
        else:
            pay = KEPT.lower() if self.path == "/kept" else FINE
            body = json.dumps({"x402Version": 2, "accepts": [{"scheme": "exact", "network": "eip155:8453",
                                                              "asset": USDC, "amount": "1000", "payTo": pay}]}).encode()
            code = 402
        self.send_response(code)
        self.end_headers()
        self.wfile.write(body)


SERVER = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
BASE = f"http://127.0.0.1:{SERVER.server_address[1]}"


class Teppi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.saved = (config.DISCOVERY_URL, config.ALLOW_PRIVATE, config.CRAWL_DELAY, config.TEPPI_ORIGIN)
        config.DISCOVERY_URL = f"{BASE}/discovery"
        config.ALLOW_PRIVATE = True
        config.CRAWL_DELAY = 0
        config.TEPPI_ORIGIN = BASE
        threading.Thread(target=SERVER.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        SERVER.shutdown()
        config.DISCOVERY_URL, config.ALLOW_PRIVATE, config.CRAWL_DELAY, config.TEPPI_ORIGIN = cls.saved

    def setUp(self):
        self.conn = db.connect(Path(tempfile.mkdtemp()) / "t.db")
        STATE.update(status=200, reads=0, index_status=200, index_reads=0)
        self.now = datetime.now(timezone.utc)

    def test_parse_keeps_addresses_only(self):
        self.assertEqual(teppi.parse(STATE["list"]), [KEPT, "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"])
        self.assertEqual(teppi.parse(""), [])

    def test_read_daily_and_keep_last_good_list_until_stale(self):
        self.assertTrue(teppi.run(self.conn, log=lambda *_: None, now=self.now)["read"])
        self.assertFalse(teppi.run(self.conn, log=lambda *_: None, now=self.now + timedelta(hours=2))["read"])
        self.assertEqual(STATE["reads"], 1)
        STATE["status"] = 503
        teppi.run(self.conn, log=lambda *_: None, now=self.now + timedelta(days=1))
        self.assertIn(KEPT.lower(), teppi.load(self.conn, now=self.now + timedelta(days=1)))
        self.assertEqual(teppi.load(self.conn, now=self.now + timedelta(days=4)), {}, "a stale list is not shown")

    def test_removed_from_the_list_means_removed_here(self):
        teppi.run(self.conn, log=lambda *_: None, now=self.now)
        STATE["list"], saved = "", STATE["list"]
        try:
            teppi.run(self.conn, log=lambda *_: None, now=self.now + timedelta(days=1))
            self.assertEqual(teppi.load(self.conn, now=self.now + timedelta(days=1)), {})
        finally:
            STATE["list"] = saved

    def test_shown_beside_the_grade_not_in_it(self):
        crawl.run(self.conn, log=lambda *_: None)
        probe.run(self.conn, log=lambda *_: None)
        score.run(self.conn, log=lambda *_: None)
        rows = report.load(self.conn)
        out = Path(tempfile.mkdtemp())
        pages.build(self.conn, rows, out, log=lambda *_: None)
        before = json.loads(next((out / "seller").glob("*.json")).read_text())

        teppi.run(self.conn, log=lambda *_: None)
        pages.build(self.conn, report.load(self.conn), out, log=lambda *_: None)
        seller = json.loads(next((out / "seller").glob("*.json")).read_text())
        self.assertEqual(seller["teppi"]["kept_payments"],
                         [{"address": KEPT, "evidence": f"https://teppi.xyz/seller/{KEPT}"}])
        flagged = {e["resource"].rsplit("/", 1)[1]: e["teppi_kept_payments"] for e in seller["endpoints"]}
        self.assertEqual(flagged, {"kept": True, "fine": False})
        self.assertEqual(seller["grade"], before["grade"])
        self.assertEqual([e["grade"] for e in seller["endpoints"]], [e["grade"] for e in before["endpoints"]])
        html = next((out / "seller").glob("*.html")).read_text()
        self.assertIn("Delivery record from Teppi", html)
        self.assertIn("not counted in it", html)


    def test_index_lines_parse_safely(self):
        self.assertIsNone(teppi.parse_index_line("nope"))
        self.assertIsNone(teppi.parse_index_line('{"url": "ftp://x/y"}'))
        u, rec = teppi.parse_index_line(json.dumps({"url": "HTTPS://A.example/p/", "tier": "<b>A</b>",
                                                    "sample_count": "3", "defects": "x", "card": "/v1/trust/../../e"}))
        self.assertEqual(u, "https://a.example/p")
        self.assertEqual((rec["tier"], rec["sample_count"], rec["defects"], rec["card"]), ("bAb", 3, ["x"], None))
        self.assertEqual(teppi.summary({"sample_count": 0}), "listed, no paid calls yet")

    def test_index_read_daily_keeps_board_endpoints_only(self):
        urls = [f"{BASE}/kept", f"{BASE}/fine"]
        r = teppi.run_index(self.conn, log=lambda *_: None, now=self.now, urls=urls)
        self.assertEqual((r["read"], r["lines"], r["matched"]), (True, 6, 2))
        self.assertFalse(teppi.run_index(self.conn, log=lambda *_: None, now=self.now + timedelta(hours=3), urls=urls)["read"])
        self.assertEqual(STATE["index_reads"], 1)
        idx = teppi.load_index(self.conn, now=self.now)
        kept = idx[teppi.norm_url(f"{BASE}/kept")]
        self.assertEqual((kept["tier"], kept["sample_count"], kept["defects"]), ("D", 9, ["empty_body", "kept_payment"]),
                         "the best-measured line for a URL wins")
        self.assertEqual(kept["scorecard"], "https://api.teppi.xyz/v1/trust/cap_kept")
        self.assertIsNone(idx[teppi.norm_url(f"{BASE}/fine")]["scorecard"], "only Teppi's own card paths are linked")
        STATE["index_status"] = 500
        teppi.run_index(self.conn, log=lambda *_: None, now=self.now + timedelta(days=1), urls=urls)
        self.assertEqual(len(teppi.load_index(self.conn, now=self.now + timedelta(days=1))), 2, "a failed read keeps the last good one")
        self.assertEqual(teppi.load_index(self.conn, now=self.now + timedelta(days=4)), {}, "stale is not shown")

    def test_index_and_links_beside_the_grade(self):
        crawl.run(self.conn, log=lambda *_: None)
        probe.run(self.conn, log=lambda *_: None)
        score.run(self.conn, log=lambda *_: None)
        out = Path(tempfile.mkdtemp())
        pages.build(self.conn, report.load(self.conn), out, log=lambda *_: None)
        before = json.loads(next((out / "seller").glob("*.json")).read_text())
        self.assertEqual(sorted(p["address"] for p in before["teppi"]["seller_pages"]), sorted([KEPT.lower(), FINE]),
                         "every Base payout address links to Teppi, measured or not")
        teppi.run_index(self.conn, log=lambda *_: None)
        pages.build(self.conn, report.load(self.conn), out, log=lambda *_: None)
        seller = json.loads(next((out / "seller").glob("*.json")).read_text())
        by = {e["resource"].rsplit("/", 1)[1]: e for e in seller["endpoints"]}
        self.assertEqual(by["kept"]["teppi"]["sample_count"], 9)
        self.assertEqual(by["fine"]["teppi"]["sample_count"], 0)
        self.assertEqual(seller["grade"], before["grade"])
        self.assertEqual({e["resource"]: e["grade"] for e in seller["endpoints"]},
                         {e["resource"]: e["grade"] for e in before["endpoints"]}, "Teppi never changes a grade")
        html = next((out / "seller").glob("*.html")).read_text()
        self.assertIn("Teppi (paid calls)", html)
        self.assertIn("tier D, 9 paid calls, empty_body, kept_payment", html)
        self.assertIn("Paid-call record on Teppi", html)
        self.assertNotIn("javascript:", html)
        md = next((out / "seller").glob("*.md")).read_text()
        self.assertIn("Teppi (paid calls)", md)
        self.assertIn("(https://api.teppi.xyz/v1/trust/cap_kept)", md)


if __name__ == "__main__":
    unittest.main()
