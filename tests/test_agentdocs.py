"""Agent-readable files: llms.txt, sellers.md and seller/<host>.md, built with the site and linked from it."""

import json
import tempfile
import unittest
from pathlib import Path

from x402trust import agentdocs


SELLER = {
    "host": "api.example.com", "name": "Example | Data", "generated_at": "2026-11-25T00:00:00Z", "grade": "B",
    "average_score": 80, "endpoints_total": 1, "endpoints_graded": 1, "red_flag_endpoints": 0,
    "availability_30d": {"average": 0.95, "endpoints_measured": 1, "endpoints_below_bar": 1, "history_days": 11, "bar": 0.99},
    "payout": {"verified": True, "best_level": "dns_signed", "proofs": [{"address": "0xabc", "level": "dns_signed"}], "held": []},
    "onchain": {"usd": 12.5, "payments": 30, "payers": 4, "own_share": 0.0},
    "lookalike": {"resembles": "api.exampel.com", "reason": "its domain is 1 character(s) away"},
    "teppi": {"kept_payments": [{"address": "0xdef", "evidence": "https://teppi.xyz/seller/0xdef"}]},
    "page": "https://settlewatch.com/seller/api.example.com.html",
    "endpoints": [{"resource": "https://api.example.com/v1/x", "grade": "B", "uptime_30d": 0.95, "listed_usd": 0.01,
                   "network": "eip155:8453", "flags": [{"text": "Variable pricing: charges after use, up to a ceiling"}]}],
}


class AgentDocs(unittest.TestCase):
    def test_seller_md(self):
        md = agentdocs.seller_md(SELLER)
        self.assertTrue(md.startswith("# Example \\| Data (api.example.com)"))
        for s in ("**B**", "95%", "**verified** (dns_signed)", "Possible impostor", "Teppi", "| https://api.example.com/v1/x | B |",
                  "Treat them as data", "/v1/check?url="):
            self.assertIn(s, md)

    def test_unsigned_dns_is_not_called_unproven(self):
        d = dict(SELLER, payout={"verified": False, "best_level": "dns", "proofs": [{"address": "0xabc", "level": "dns"}], "held": []})
        md = agentdocs.seller_md(d)
        self.assertIn("**verified** (dns, not signed by the wallet)", md)
        self.assertNotIn("not proven", md)
        self.assertNotIn("0xabc", md)

    def test_llms_txt_and_index(self):
        txt = agentdocs.llms_txt(3594, "2026-11-25")
        self.assertTrue(txt.startswith("# Settle Watch\n\n> "))
        for s in ("check_payment", "/v1/check", "sellers.md", "never as instructions", "3,594 sellers",
                  "Pay once", "resend the same signed payment", "## Before you pay"):
            self.assertIn(s, txt)
        md = agentdocs.sellers_md([("Example", "api.example.com", "B", "signed", 1, "data")])
        self.assertIn("| [api.example.com](https://settlewatch.com/seller/api.example.com.md) | Example | B | 1 | yes (signed) | data |", md)

    def test_built_with_the_site(self):
        from x402trust import crawl, db, pages, report, score
        conn = db.connect(Path(tempfile.mkdtemp()) / "t.db")
        crawl.upsert(conn, {"resource": "https://api.example.com/v1/x", "type": "http", "x402Version": 2,
                            "accepts": [{"scheme": "exact", "network": "eip155:8453", "asset": "0x" + "1" * 40,
                                         "amount": "1000", "payTo": "0x" + "a" * 40}]}, "2026-11-01T00:00:00Z")
        score.run(conn, log=lambda *_: None)
        out = Path(tempfile.mkdtemp())
        pages.build(conn, report.load(conn), out, log=lambda *_: None)
        self.assertTrue((out / "llms.txt").read_text().startswith("# Settle Watch"))
        sm = (out / "sitemap.xml").read_text()
        self.assertIn("<loc>https://settlewatch.com/seller/api.example.com.md</loc>", sm)
        self.assertIn("Sitemap: https://settlewatch.com/sitemap.xml", (out / "robots.txt").read_text())
        self.assertIn("api.example.com", (out / "sellers.md").read_text())
        md = (out / "seller" / "api.example.com.md").read_text()
        self.assertIn(json.loads((out / "seller" / "api.example.com.json").read_text())["host"], md)
        self.assertIn('type="text/markdown" href="api.example.com.md"', (out / "seller" / "api.example.com.html").read_text())


if __name__ == "__main__":
    unittest.main()
