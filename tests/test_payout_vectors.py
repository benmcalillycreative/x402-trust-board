"""The shared payout-proof vectors (docs/payout-proof-vectors.json) through the board's payout.decide(): the
same cases x402-trust-guard runs through proofs.js decide(), so the board and the guard answer alike."""

import json
import unittest
from pathlib import Path
from unittest import mock

from x402trust import payout

DOC = json.loads((Path(__file__).resolve().parent.parent / "docs" / "payout-proof-vectors.json").read_text())


class SharedVectors(unittest.TestCase):
    def test_every_case(self):
        with mock.patch.object(payout, "SIGNATURE_RPCS", lambda: {}):   # EOA signatures only; never a chain call
            for c in DOC["cases"]:
                i = c["input"]
                with self.subTest(c["id"]):
                    got = payout.decide(i["host"], i["dns"], i["file"], i["quote"]["payTo"], i["quote"]["network"])
                    self.assertEqual(got["outcome"], c["expected"]["outcome"], c["why"])
                    self.assertEqual(got["forwarded_list"], c["expected"]["forwarded_list"])
                    self.assertEqual(got.get("uncovered"), c["expected"].get("uncovered"))
                    if "level" in c["expected"]:
                        self.assertEqual(got["level"], c["expected"]["level"])

    def test_uncovered_network_wins_over_family(self):
        dns = ["v=x402payto1; c=eip155:8453; a=0x" + "a1" * 20,
               "v=x402payto1; n=solana; a=7EqQdEULxWcraVx3mXKFjc84LhCkMGZCkRuDpvcMwJeK"]
        for recs in (dns, dns[::-1]):
            got = payout.decide("shop.example", recs, None, "0x" + "b2" * 20, "eip155:137")
            self.assertEqual((got["outcome"], got["uncovered"]), ("absent", "network"))

    def test_forwarded_message_matches_the_js_shape(self):
        msg = payout.forwarded_message("Relay.Example", "2026-12-05", ["0xBB" + "0" * 38, "7xKX", "0xaa" + "0" * 38, "7xKX"])
        self.assertEqual(msg, "x402 payout forwarding\n\nDomain: relay.example\nIssued: 2026-12-05\nForwarded:\n"
                              "0xaa" + "0" * 38 + "\n0xbb" + "0" * 38 + "\n7xKX")


if __name__ == "__main__":
    unittest.main()
