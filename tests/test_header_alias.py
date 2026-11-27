"""The 402 terms header: PAYMENT-REQUIRED, and the older X-PAYMENT-REQUIRED spelling some sellers still send.
The standard name wins when a response carries both."""

import base64
import json
import unittest

from x402trust.parse import parse_402


def header(pay_to):
    terms = {"x402Version": 2, "accepts": [{"scheme": "exact", "network": "eip155:8453", "amount": "1000",
                                           "payTo": pay_to, "asset": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"}]}
    return base64.b64encode(json.dumps(terms).encode()).decode()


class HeaderAlias(unittest.TestCase):
    def test_old_spelling_is_read(self):
        version, terms = parse_402([("X-Payment-Required", header("0x" + "a" * 40))], b"{}")
        self.assertEqual((version, terms["accepts"][0]["payTo"]), ("v2", "0x" + "a" * 40))

    def test_standard_name_wins(self):
        for order in (1, -1):
            pairs = [("X-Payment-Required", header("0x" + "a" * 40)), ("Payment-Required", header("0x" + "b" * 40))][::order]
            self.assertEqual(parse_402(pairs, b"")[1]["accepts"][0]["payTo"], "0x" + "b" * 40)


if __name__ == "__main__":
    unittest.main()
