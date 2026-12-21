"""vet402's record of delivered paid calls: read daily (all pages), shown beside the grade on seller pages,
JSON and markdown, never inside it, dropped when it goes stale."""

import http.server
import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from x402trust import config, crawl, db, pages, probe, report, score, teppi, vet402

USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
PAY = "0x" + "c7" * 20
STATE = {"status": 200, "reads": 0}


def rows_page1():
    return [
        {"url": f"{BASE}/good/", "method": "GET", "network": "eip155:8453", "paid_attempts_30d": 3, "delivered_30d": 3,
         "settled_not_delivered_30d": 0, "last_delivered_at_30d": "2026-12-10T01:02:03.000Z",
         "record_url": "https://vet402.com/observatory/e/good-1"},
        {"url": f"{BASE}/bad", "method": "GET", "paid_attempts_30d": 2, "delivered_30d": 1,
         "settled_not_delivered_30d": 1, "record_url": "javascript:alert(1)"},
        {"url": "https://elsewhere.example/x", "paid_attempts_30d": 9, "delivered_30d": 9},
        {"url": f"{BASE}/good", "paid_attempts_30d": 1, "delivered_30d": 5},   # impossible counts: skipped
        "not a row",
    ]


def rows_page2():
    return [{"url": f"{BASE}/good", "method": "POST", "network": "eip155:8453", "paid_attempts_30d": 4,
             "delivered_30d": 4, "settled_not_delivered_30d": 0, "last_delivered_at_30d": "2026-12-12T00:00:00Z",
             "record_url": "https://vet402.com/observatory/e/good-2"}]


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        u = urlsplit(self.path)
        if u.path == "/discovery":
            items = [{"resource": f"{BASE}{p}", "type": "http", "x402Version": 2,
                      "accepts": [{"scheme": "exact", "network": "eip155:8453", "asset": USDC, "amount": "1000",
                                   "payTo": PAY}]} for p in ("/good", "/bad", "/quiet")]
            body, code = json.dumps({"items": items, "pagination": {"total": 3}}).encode(), 200
        elif u.path == vet402.FEED_PATH:
            STATE["reads"] += 1
            cursor = parse_qs(u.query).get("cursor", [None])[0]
            page = ({"rows": rows_page1(), "next_cursor": "abc=="} if cursor is None
                    else {"rows": rows_page2(), "next_cursor": None})
            body, code = json.dumps(page).encode(), STATE["status"]
        else:
            body = json.dumps({"x402Version": 2, "accepts": [{"scheme": "exact", "network": "eip155:8453",
                                                              "asset": USDC, "amount": "1000", "payTo": PAY}]}).encode()
            code = 402
        self.send_response(code)
        self.end_headers()
        self.wfile.write(body)


SERVER = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
BASE = f"http://127.0.0.1:{SERVER.server_address[1]}"


class Vet402(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.saved = (config.DISCOVERY_URL, config.ALLOW_PRIVATE, config.CRAWL_DELAY, config.VET402_ORIGIN)
        config.DISCOVERY_URL = f"{BASE}/discovery"
        config.ALLOW_PRIVATE = True
        config.CRAWL_DELAY = 0
        config.VET402_ORIGIN = BASE
        threading.Thread(target=SERVER.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        SERVER.shutdown()
        config.DISCOVERY_URL, config.ALLOW_PRIVATE, config.CRAWL_DELAY, config.VET402_ORIGIN = cls.saved

    def setUp(self):
        self.conn = db.connect(Path(tempfile.mkdtemp()) / "t.db")
        STATE.update(status=200, reads=0)
        self.now = datetime.now(timezone.utc)

    def test_rows_parse_safely(self):
        self.assertIsNone(vet402.parse_row("x"))
        self.assertIsNone(vet402.parse_row({"url": "ftp://x/y", "paid_attempts_30d": 1}))
        self.assertIsNone(vet402.parse_row({"url": "https://a.example/x", "paid_attempts_30d": 1, "delivered_30d": 2}))
        url, rec = vet402.parse_row({"url": "https://A.example/x/", "paid_attempts_30d": "2", "delivered_30d": 2,
                                     "record_url": "https://evil.example/", "last_delivered_at_30d": "<b>"})
        self.assertEqual(url, "https://a.example/x")
        self.assertEqual((rec["attempts"], rec["delivered"], rec["record_url"], rec["last_delivered"]), (2, 2, None, None))

    def test_summary(self):
        self.assertIsNone(vet402.summary(None))
        self.assertIsNone(vet402.summary({"attempts": 0, "delivered": 0, "not_delivered": 0}))
        self.assertEqual(vet402.summary({"attempts": 1, "delivered": 1, "not_delivered": 0}), "delivered 1 of 1 paid call")
        self.assertEqual(vet402.summary({"attempts": 1, "delivered": 1, "not_delivered": 0,
                                         "last_delivered": "2026-12-14T09:30:00Z"}),
                         "delivered 1 of 1 paid call; last delivered 2026-12-14")
        self.assertEqual(vet402.summary({"attempts": 1, "delivered": 0, "not_delivered": 1,
                                         "last_delivered": "2026-12-14T09:30:00Z"}),
                         "delivered 0 of 1 paid call; 1 settled with nothing delivered", "no date when nothing was delivered")
        self.assertEqual(vet402.summary({"attempts": 2, "delivered": 1, "not_delivered": 1}),
                         "delivered 1 of 2 paid calls; 1 settled with nothing delivered")

    def test_reads_every_page_daily_and_keeps_board_endpoints_only(self):
        urls = [f"{BASE}/good", f"{BASE}/bad", f"{BASE}/quiet"]
        r = vet402.run(self.conn, log=lambda *_: None, now=self.now, urls=urls)
        self.assertEqual((r["read"], r["rows"], r["matched"]), (True, 6, 2))
        self.assertEqual(STATE["reads"], 2, "both pages")
        self.assertFalse(vet402.run(self.conn, log=lambda *_: None, now=self.now + timedelta(hours=3), urls=urls)["read"])
        self.assertEqual(STATE["reads"], 2)
        idx = vet402.load(self.conn, now=self.now)
        good = idx[teppi.norm_url(f"{BASE}/good")]
        self.assertEqual((good["attempts"], good["delivered"], good["not_delivered"]), (7, 7, 0),
                         "methods of one URL add up")
        self.assertEqual(good["record_url"], "https://vet402.com/observatory/e/good-2", "the busiest row's evidence")
        self.assertEqual(good["last_delivered"], "2026-12-12T00:00:00Z")
        self.assertIsNone(idx[teppi.norm_url(f"{BASE}/bad")]["record_url"], "only vet402's own links")
        STATE["status"] = 500
        vet402.run(self.conn, log=lambda *_: None, now=self.now + timedelta(days=1), urls=urls)
        self.assertEqual(len(vet402.load(self.conn, now=self.now + timedelta(days=1))), 2, "a failed read keeps the last good one")
        self.assertEqual(vet402.load(self.conn, now=self.now + timedelta(days=4)), {}, "stale is not shown")

    def test_beside_the_grade_never_in_it(self):
        crawl.run(self.conn, log=lambda *_: None)
        probe.run(self.conn, log=lambda *_: None)
        score.run(self.conn, log=lambda *_: None)
        out = Path(tempfile.mkdtemp())
        pages.build(self.conn, report.load(self.conn), out, log=lambda *_: None)
        before = json.loads(next((out / "seller").glob("*.json")).read_text())
        self.assertNotIn("vet402", next((out / "seller").glob("*.html")).read_text(), "no column without data")
        vet402.run(self.conn, log=lambda *_: None)
        pages.build(self.conn, report.load(self.conn), out, log=lambda *_: None)
        seller = json.loads(next((out / "seller").glob("*.json")).read_text())
        by = {e["resource"].rsplit("/", 1)[1]: e for e in seller["endpoints"]}
        self.assertEqual(by["good"]["vet402"]["delivered"], 7)
        self.assertEqual(by["bad"]["vet402"]["not_delivered"], 1)
        self.assertIsNone(by["quiet"]["vet402"])
        self.assertEqual(seller["grade"], before["grade"])
        self.assertEqual({e["resource"]: e["grade"] for e in seller["endpoints"]},
                         {e["resource"]: e["grade"] for e in before["endpoints"]}, "vet402 never changes a grade")
        html = next((out / "seller").glob("*.html")).read_text()
        self.assertIn("Delivered (vet402, 30 days)", html)
        self.assertIn("delivered 7 of 7 paid calls", html)
        self.assertIn("1 settled with nothing delivered", html)
        self.assertIn("CC BY 4.0", html)
        self.assertNotIn("javascript:", html)
        md = next((out / "seller").glob("*.md")).read_text()
        self.assertIn("Delivered (vet402, 30d)", md)
        self.assertIn("(https://vet402.com/observatory/e/good-2)", md)


if __name__ == "__main__":
    unittest.main()
