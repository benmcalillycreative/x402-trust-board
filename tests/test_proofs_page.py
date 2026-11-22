import unittest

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


if __name__ == "__main__":
    unittest.main()
