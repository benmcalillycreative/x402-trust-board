"""L402 (Lightning HTTP 402) support, end to end against a fake 402 Index directory and fake services.

Covers: decoding Lightning invoices (the BOLT 11 spec's own examples), parsing L402 and legacy LSAT
challenges, reading the directory (L402 entries only), price checks in millisatoshis, a payee node
that changes, dollar values from the directory's own prices, and no adoption penalty for a protocol
whose usage can't be read on a public chain.
"""

import http.server
import json
import tempfile
import threading
import unittest
from pathlib import Path

from x402trust import bolt11, config, crawl_l402, db, parse, probe, score
from x402trust.parse import parse_402

# From BOLT 11: 2500u (250,000 sat) to node 03e7156a…, payee recovered from the signature.
SPEC = ("lnbc2500u1pvjluezpp5qqqsyqcyq5rqwzqfqqqsyqcyq5rqwzqfqqqsyqcyq5rqwzqfqypqdq5xysxxatsyp3k7enxv4jsxqzpuaztrnwng"
        "zn3kdzw5hydlzf03qdgm2hdq27cqv3agm2awhz5se903vruatfhq77w3ls4evs3ch9zw97j25emudupq63nyw24cg27h2rspfj9srp")
SPEC_NODE = "03e7156ae33b0a208d0744199163177e909e80176e55d97a2f221ede0f934dd9ad"
NODE_A, NODE_B = "02" + "a1" * 32, "03" + "b2" * 32
CALLS = {"switch": 0}


def _words(data, bits=8):
    acc = n = 0
    out = []
    for b in data:
        acc, n = (acc << bits) | b, n + bits
        while n >= 5:
            n -= 5
            out.append((acc >> n) & 31)
    if n:
        out.append((acc << (5 - n)) & 31)
    return out


def invoice(hrp, payee):
    """A well-formed invoice naming its payee in the `n` field (the signature isn't checked then)."""
    words = [0] * 7  # timestamp
    n = _words(bytes.fromhex(payee))
    words += [bolt11.CHARSET.index("n"), len(n) >> 5, len(n) & 31] + n
    words += [0] * 104  # signature
    chk = bolt11._polymod(bolt11._hrp_expand(hrp) + words + [0] * 6) ^ 1
    words += [(chk >> 5 * (5 - i)) & 31 for i in range(6)]
    return hrp + "1" + "".join(bolt11.CHARSET[w] for w in words)


def challenge(inv, scheme="L402"):
    return f'{scheme} macaroon="AGIAJEemVQUTEyNCR0exk7ek90Cg==", invoice="{inv}"'


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def reply(self, code, body=b"", headers=()):
        self.send_response(code)
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/api/v1/services":
            return self.reply(200, json.dumps({"services": SERVICES, "total": len(SERVICES)}).encode(),
                              [("Content-Type", "application/json")])
        if p == "/l402/good":
            return self.reply(402, b"", [("WWW-Authenticate", challenge(invoice("lnbc1u", NODE_A)))])
        if p == "/l402/pricey":
            return self.reply(402, b"", [("WWW-Authenticate", challenge(invoice("lnbc10u", NODE_A)))])
        if p == "/l402/switch":
            CALLS["switch"] += 1
            node = NODE_A if CALLS["switch"] <= 3 else NODE_B
            return self.reply(402, b"", [("WWW-Authenticate", challenge(invoice("lnbc1u", node), "LSAT"))])
        if p == "/l402/spec":
            return self.reply(402, b"", [("WWW-Authenticate", challenge(SPEC))])
        return self.reply(404)


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
BASE = f"http://127.0.0.1:{server.server_address[1]}"
threading.Thread(target=server.serve_forever, daemon=True).start()

USD_PER_SAT = 0.00095  # $95,000 a bitcoin


def svc(path, sats, protocol="L402", base=BASE):
    return {"id": path, "url": base + path, "protocol": protocol, "name": f"Fake {path}", "description": "test",
            "category": "data", "provider": "fake", "price_sats": sats, "price_usd": round(sats * USD_PER_SAT, 6),
            "payment_asset": "BTC", "payment_network": "Lightning", "health_status": "healthy"}


SERVICES = [svc("/l402/good", 100), svc("/l402/pricey", 10), svc("/l402/switch", 100), svc("/l402/spec", 250000, base=BASE.replace("127.0.0.1", "localhost")),  # another seller
            svc("/x402/thing", 0, protocol="x402")]


class Invoices(unittest.TestCase):
    def test_spec_examples(self):
        d = bolt11.decode(SPEC)
        self.assertEqual((d["network"], d["amount_msat"], d["payee"]), ("lightning:mainnet", 250_000_000, SPEC_NODE))
        self.assertEqual(bolt11.parse_hrp("lnbc10n"), ("lightning:mainnet", 1000))
        self.assertEqual(bolt11.parse_hrp("lntb20m"), ("lightning:testnet", 2_000_000_000))
        self.assertEqual(bolt11.parse_hrp("lnbc"), ("lightning:mainnet", None))
        with self.assertRaises(bolt11.InvoiceError):
            bolt11.decode(SPEC[:-1] + ("q" if SPEC[-1] != "q" else "p"))

    def test_challenges(self):
        proto, terms = parse_402([("WWW-Authenticate", challenge(SPEC))], b"")
        self.assertEqual(proto, "l402")
        a = terms["accepts"][0]
        self.assertEqual((a["amount"], a["asset"], a["payTo"], a["scheme"]), ("250000000", "msat", SPEC_NODE, "exact"))
        self.assertEqual(parse_402([("WWW-Authenticate", challenge(invoice("lnbc1u", NODE_A), "LSAT"))], b"")[0], "l402")
        self.assertEqual(parse_402([("WWW-Authenticate", 'L402 macaroon="x", invoice="lnbc1garbage"')], b""), ("none", None))
        self.assertEqual(parse_402([("WWW-Authenticate", 'Basic realm="x"')], b""), ("none", None))


class L402(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.saved = (config.DATA_DIR, config.DB_PATH, config.L402_CATALOG_URL, config.ALLOW_PRIVATE,
                     config.REPORT_DIR, parse.MSAT_USD)
        config.DATA_DIR = Path(tempfile.mkdtemp())
        config.DB_PATH = config.DATA_DIR / "trust.db"
        config.REPORT_DIR = config.DATA_DIR / "reports"
        config.L402_CATALOG_URL = f"{BASE}/api/v1/services?protocol=l402"
        config.ALLOW_PRIVATE = True
        parse.MSAT_USD = None
        cls.conn = db.connect()
        cls.result = crawl_l402.run(cls.conn, log=lambda *_: None)
        parse.MSAT_USD = None  # the prober must load the saved price itself
        for _ in range(4):
            probe._host_fails.clear()
            probe.run(cls.conn, log=lambda *_: None)
        score.run(cls.conn, log=lambda *_: None)
        cls.flags = {r[0].rsplit("/", 1)[-1]: json.loads(r[1]) for r in
                     cls.conn.execute("SELECT resource, flags FROM scores")}
        cls.grades = {r[0].rsplit("/", 1)[-1]: r[1] for r in cls.conn.execute("SELECT resource, grade FROM scores")}

    @classmethod
    def tearDownClass(cls):
        (config.DATA_DIR, config.DB_PATH, config.L402_CATALOG_URL, config.ALLOW_PRIVATE,
         config.REPORT_DIR, parse.MSAT_USD) = cls.saved

    def test_directory_is_read(self):
        self.assertEqual(self.result["endpoints"], 4, "x402 entries are left to the x402 catalogs")
        row = self.conn.execute("SELECT protocol, network, asset, listed_amount, listed_usd FROM endpoints "
                                "WHERE resource LIKE '%/l402/good'").fetchone()
        self.assertEqual(tuple(row), ("l402", "lightning:mainnet", "msat", "100000", 0.095))

    def test_live_quotes(self):
        p = self.conn.execute("SELECT protocol, quoted_amount, quoted_pay_to, quoted_usd, price_matches FROM probes "
                              "WHERE resource LIKE '%/l402/good' ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(tuple(p)[:3], ("l402", "100000", NODE_A))
        self.assertAlmostEqual(p[3], 0.095, places=6)
        self.assertEqual(p[4], 1)
        spec = self.conn.execute("SELECT quoted_pay_to FROM probes WHERE resource LIKE '%/l402/spec' LIMIT 1").fetchone()
        self.assertEqual(spec[0], SPEC_NODE)

    def test_flags_and_grades(self):
        self.assertEqual(self.flags["good"], [])
        self.assertEqual(self.grades["good"], "A", "no usage data must not drag the grade down")
        self.assertIn("overcharge_10x", self.flags["pricey"])
        self.assertIn("payout_changed", self.flags["switch"])


if __name__ == "__main__":
    unittest.main()
