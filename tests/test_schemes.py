"""A listed amount that is only a ceiling (upto, batch-settlement) is labelled variable pricing,
and a live quote above it isn't called an overcharge; an exact listing still is."""

import json
import unittest

from x402trust import score

USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"


def ep(scheme, amount="1000000"):
    return {"catalog_json": json.dumps({"accepts": [
        {"scheme": scheme, "network": "eip155:8453", "asset": USDC, "amount": amount, "payTo": "0x" + "a" * 40}]})}


QUOTE_5X = [{"quoted_amount": "5000000", "quoted_network": "eip155:8453", "quoted_asset": USDC.lower()}]


class Schemes(unittest.TestCase):
    def test_batch_settlement_is_variable(self):
        self.assertEqual(score.price_flags(ep("batch-settlement"), QUOTE_5X), {"variable_price"})

    def test_upto_is_variable(self):
        self.assertEqual(score.price_flags(ep("upto"), QUOTE_5X), {"variable_price"})

    def test_exact_still_flags_overcharge(self):
        self.assertNotIn("variable_price", score.price_flags(ep("exact"), QUOTE_5X))
        self.assertTrue(score.price_flags(ep("exact"), QUOTE_5X))


if __name__ == "__main__":
    unittest.main()
