"""A seller that charged its listed price, then raised it and held the new price steady, is ahead of its
listing (the Bazaar updates a listed price only after a sale at the new one): information, not an
overcharge. A raise that hasn't held, a price that jumps around, or one never seen at the listing stays
a warning."""

import json
import unittest

from x402trust import score

USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"
LISTED = "5000"  # $0.005


def ep():
    return {"catalog_json": json.dumps({"accepts": [
        {"scheme": "exact", "network": "eip155:8453", "asset": USDC, "amount": LISTED, "payTo": "0x" + "a" * 40}]})}


def quotes(*amounts):
    return [{"quoted_amount": a, "quoted_network": "eip155:8453", "quoted_asset": USDC.lower()} for a in amounts]


class ListingBehind(unittest.TestCase):
    def test_steady_raise_after_listed_price_is_information(self):
        flags = score.price_flags(ep(), quotes(LISTED, LISTED, "5000000", "5000000", "5000000"))
        self.assertEqual(flags, {"listing_behind"})
        self.assertEqual(score.severity("listing_behind"), "info")

    def test_one_check_at_the_new_price_is_not_steady_yet(self):
        self.assertEqual(score.price_flags(ep(), quotes(LISTED, "5000000")), {"overcharge_10x"})

    def test_a_price_that_moves_after_the_raise_stays_a_warning(self):
        self.assertEqual(score.price_flags(ep(), quotes(LISTED, "5000000", "500000", "5000000")), {"overcharge_10x"})

    def test_never_seen_at_the_listed_price_stays_a_warning(self):
        self.assertEqual(score.price_flags(ep(), quotes("5000000", "5000000", "5000000")), {"overcharge_10x"})

    def test_back_at_the_listed_price_clears_everything(self):
        self.assertEqual(score.price_flags(ep(), quotes(LISTED, "5000000", "5000000", LISTED)), set())


if __name__ == "__main__":
    unittest.main()
