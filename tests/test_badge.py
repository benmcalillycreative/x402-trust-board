"""The seller badge: 'payout verified' only with a signed proof, a red flag always wins, and the text fits."""

import re
import unittest

from x402trust.pages import badge_state, badge_svg


class Badge(unittest.TestCase):
    def test_states(self):
        self.assertEqual(badge_state("A", True)[0], "payout verified ✓ · A")
        self.assertEqual(badge_state("B", False)[0], "grade B")
        self.assertEqual(badge_state(None, False)[0], "not graded")
        self.assertEqual(badge_state("A", True, red=1)[0], "red flag", "a red flag overrides a verified payout")

    def test_unsigned_dns_says_how(self):
        self.assertEqual(badge_state("B", False, dns=True)[0], "payout in DNS ✓ · B")
        self.assertEqual(badge_state("B", False, red=1, dns=True)[0], "red flag")
        self.assertEqual(badge_state("B", True, dns=True)[0], "payout verified ✓ · B")

    def test_svg(self):
        svg = badge_svg("A", True)
        self.assertIn("Settle Watch", svg)
        self.assertNotIn("x402 Trust", svg)
        self.assertIn('fill="#1f6b45"', svg)
        width = int(re.search(r'width="(\d+)"', svg).group(1))
        self.assertTrue(180 < width < 280, width)
        self.assertIn('fill="#b3261e"', badge_svg("A", True, 3))


if __name__ == "__main__":
    unittest.main()
