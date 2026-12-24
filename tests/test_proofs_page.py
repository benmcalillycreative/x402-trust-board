import unittest
from pathlib import Path

from x402trust import pages


class ProofsPage(unittest.TestCase):
    def test_lists_strongest_first_and_counts(self):
        html = pages.proofs_page([
            ("b.example", "b.example", "B", "site", 1),
            ("a.example", "a.example", "Alpha", "dns_signed", 1),
            ("c.example", "c.example", "c.example", "dns", 2),
        ], 3363, manifest_only=4, held={"c.example": ["0xabc"]})
        self.assertIn("<b>3 of 3,363</b>", html)
        self.assertIn("2 in DNS, 1 signed", html)
        self.assertLess(html.index("a.example"), html.index("c.example"))
        self.assertLess(html.index("c.example"), html.index("b.example"))
        self.assertIn("new address on hold", html)
        self.assertIn("4 more only list a wallet", html)
        self.assertIn('href="verify.html"', html)

    def test_empty(self):
        html = pages.proofs_page([], 100)
        self.assertIn("Be the first", html)
        self.assertIn("<b>0 of 100</b>", html)


class Counts(unittest.TestCase):
    def test_same_totals_as_the_page(self):
        levels = {"a.example": {"0x1": "dns_signed"}, "b.example": {"0x2": "dns"}, "c.example": {"0x3": "site"},
                  "d.example": {"0x4": "manifest"}, "gone.example": {"0x5": "dns_signed"}}
        self.assertEqual(pages.proof_counts(levels, {"a.example", "b.example", "c.example", "d.example", "e.example"}), (3, 1))


if __name__ == "__main__":
    unittest.main()


class OutsideTheCatalogs(unittest.TestCase):
    def test_extra_hosts_file_is_parsed_safely(self):
        import tempfile
        from x402trust import payout
        f = Path(tempfile.mkdtemp()) / "h.txt"
        f.write_text("# comment\nAgentBadge.xyz.\napi.teppi.xyz  # tool\n\nnot a host\nagentbadge.xyz\n")
        self.assertEqual(payout.extra_hosts(f), ["agentbadge.xyz", "api.teppi.xyz"])
        self.assertEqual(payout.extra_hosts(Path("/nonexistent/x.txt")), [])

    def test_outside_section_lists_domains_without_seller_links(self):
        from x402trust.pages import proof_counts, proofs_page
        html = proofs_page([], 10, outside=[("agentbadge.xyz", "dns_signed", 1)])
        self.assertIn("Outside the catalogs", html)
        self.assertIn('href="https://agentbadge.xyz"', html)
        self.assertNotIn("seller/agentbadge", html)
        self.assertNotIn("Outside the catalogs", proofs_page([], 10))
