"""Sellers' own manifests (/.well-known/x402) as a catalog: new endpoints, catalog dropouts coming
back, delisting when the seller stops listing, and never delisting on a network failure."""

import http.server
import json
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from x402trust import config, crawl, crawl_self, db
from x402trust.report import listed_on

USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
PAY = "0x" + "c4" * 20
STATE = {"bazaar": [], "manifest": None, "status": 200}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, code, body=b""):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/discovery" or self.path.startswith("/discovery?"):
            return self.reply(200, json.dumps({"items": STATE["bazaar"],
                                               "pagination": {"total": len(STATE["bazaar"])}}).encode())
        if self.path == "/.well-known/x402":
            if STATE["status"] != 200:
                return self.reply(STATE["status"])
            if STATE["manifest"] is None:
                return self.reply(404)
            return self.reply(200, json.dumps(STATE["manifest"]).encode())
        body = {"x402Version": 2, "accepts": [{"scheme": "exact", "network": "eip155:8453", "asset": USDC,
                                               "amount": "1000", "payTo": PAY}]}
        if self.path == "/named":
            body["extensions"] = {"payee-name": {"info": {"name": "acme.402api.eth"}}}
        return self.reply(402, json.dumps(body).encode())


SERVER = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
BASE = f"http://127.0.0.1:{SERVER.server_address[1]}"


def bazaar_item(path):
    return {"resource": f"{BASE}{path}", "type": "http", "x402Version": 2, "serviceName": "Acme (Bazaar)",
            "accepts": [{"scheme": "exact", "network": "eip155:8453", "asset": USDC, "amount": "1000",
                         "payTo": PAY}]}


class SelfCatalog(unittest.TestCase):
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

    def setUp(self):
        self.conn = db.connect(Path(tempfile.mkdtemp()) / "t.db")
        STATE.update(bazaar=[bazaar_item("/a")], manifest=None, status=200)
        crawl.run(self.conn, log=lambda *_: None)
        self.now = datetime.now(timezone.utc)

    def row(self, path):
        return self.conn.execute("SELECT * FROM endpoints WHERE resource=?", (f"{BASE}{path}",)).fetchone()

    def run_at(self, hours=0):
        return crawl_self.run(self.conn, log=lambda *_: None, now=self.now + timedelta(hours=hours))

    def test_parse_formats_and_same_site_only(self):
        o = "https://api.example.com"
        text = json.dumps({"resources": ["https://api.example.com/a", {"resource": "https://api.example.com/b"},
                                         {"url": "https://eu.api.example.com/c"}, "https://evil.example/x",
                                         "http://api.example.com/plain", "https://api.example.com/a#dup"]})
        self.assertEqual(crawl_self.parse(text, o), ["https://api.example.com/a", "https://api.example.com/b",
                                                     "https://eu.api.example.com/c"])
        self.assertEqual(crawl_self.parse("not json", o), [])
        self.assertEqual(crawl_self.parse(json.dumps({"x402Version": 2, "kind": "facilitator"}), o), [])

    def test_adds_new_and_leaves_catalog_rows_alone(self):
        STATE["manifest"] = {"x402Version": 2, "resources": [f"{BASE}/a", f"{BASE}/only-here"]}
        out = self.run_at()
        self.assertEqual((out["new"], out["relisted"]), (1, 0))
        self.assertEqual(self.row("/a")["source"], "bazaar")
        self.assertEqual(self.row("/a")["service_name"], "Acme (Bazaar)")
        new = self.row("/only-here")
        self.assertEqual(new["source"], "self")
        self.assertEqual(new["delisted"], 0)
        self.assertEqual(listed_on(dict(new)), ["self"])
        self.assertEqual(self.run_at(1)["checked"], 0, "not re-read within the day")

    def test_catalog_dropout_comes_back_with_its_data(self):
        self.conn.execute("UPDATE endpoints SET delisted=1 WHERE resource=?", (f"{BASE}/a",))
        STATE["manifest"] = {"resources": [{"resource": f"{BASE}/a"}]}
        out = self.run_at()
        self.assertEqual(out["relisted"], 1)
        r = self.row("/a")
        self.assertEqual((r["delisted"], r["source"], r["service_name"]), (0, "self", "Acme (Bazaar)"))
        # The Bazaar listing it again takes it back.
        crawl.run(self.conn, log=lambda *_: None)
        self.assertEqual(self.row("/a")["source"], "bazaar")

    def test_delisted_when_seller_stops_listing_but_not_on_network_failure(self):
        STATE["manifest"] = {"resources": [f"{BASE}/x"]}
        self.run_at()
        STATE["status"] = 500  # host trouble: nothing changes
        self.run_at(25)
        self.run_at(50)
        self.assertEqual(self.row("/x")["delisted"], 0)
        STATE["status"] = 200
        STATE["manifest"] = {"resources": []}
        self.run_at(75)
        self.assertEqual(self.row("/x")["delisted"], 1)

    def test_declared_payee_name_is_recorded_and_published(self):
        from x402trust import pages, probe, report, score
        STATE["bazaar"] = [bazaar_item("/a"), bazaar_item("/named")]
        crawl.run(self.conn, log=lambda *_: None)
        probe.run(self.conn, log=lambda *_: None)
        names = dict(self.conn.execute("SELECT resource, name FROM payee_names"))
        self.assertEqual(names, {f"{BASE}/named": "acme.402api.eth"})
        score.run(self.conn, log=lambda *_: None)
        out = Path(tempfile.mkdtemp())
        pages.build(self.conn, report.load(self.conn), out, log=lambda *_: None)
        seller = json.loads(next((out / "seller").glob("*.json")).read_text())
        by_res = {e["resource"]: e.get("payee_name") for e in seller["endpoints"]}
        self.assertEqual(by_res[f"{BASE}/named"], "acme.402api.eth")
        self.assertIsNone(by_res[f"{BASE}/a"])

    def test_no_manifest_is_fine(self):
        out = self.run_at()
        self.assertEqual((out["checked"], out["new"], out["delisted"]), (1, 0, 0))


if __name__ == "__main__":
    unittest.main()
