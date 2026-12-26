"""Ownership signatures in openapi.json (x402scan / AgentCash). Offline.

The two real signatures are public: sellers publish them in their own repositories so that x402scan can read them.
"""

import json
import unittest

from x402trust import payout, sitesig

FIZZL = "0x6B0F4651eD42893ab58139938175E4a69f175F25"
FIZZL_SIG = ("0x6392852e7aeda7d513712b56663040d0f297727c058e28df5c084abf90228d486cfe9c5816faee14625c55e9827f9c8cce63"
             "0d130d01fab38d0c33193bbc3ec91c")
BASE = "eip155:8453"
OTHER = "0x" + "22" * 20
# RFC 8032, test 1 (it signs the empty message).
RFC_PUB = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
RFC_SIG = bytes.fromhex("e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46b"
                        "d25bf5f0595bbe24655141438e7a100b")


def b58(raw):
    n, out = int.from_bytes(raw, "big"), ""
    while n:
        n, r = divmod(n, 58)
        out = sitesig.B58[r] + out
    return "1" * (len(raw) - len(raw.lstrip(b"\x00"))) + out


class Reading(unittest.TestCase):
    def test_current_name_wins_and_old_name_is_a_fallback(self):
        both = {"x-agentcash-provenance": {"ownershipProofs": ["0xaa"]}, "x-discovery": {"ownershipProofs": ["0xbb"]}}
        self.assertEqual(sitesig.proofs_in(both), ["0xaa"])
        self.assertEqual(sitesig.proofs_in({"x-discovery": {"ownershipProofs": ["0xbb"]}}), ["0xbb"])
        self.assertEqual(sitesig.proofs_in({"x-agentcash-provenance": {"ownershipProofs": []},
                                            "x-discovery": {"ownershipProofs": ["0xbb"]}}), ["0xbb"])

    def test_ignores_the_wrong_shapes(self):
        for doc in ({}, {"ownershipProofs": ["0xaa"]}, {"x-discovery": []}, {"x-discovery": None},
                    {"x-discovery": {"ownershipProofs": "0xaa"}}, {"x-discovery": {"ownershipProofs": [1, None, " "]}}):
            self.assertEqual(sitesig.proofs_in(doc), [], doc)


class Signatures(unittest.TestCase):
    def setUp(self):
        self._rpc, payout._rpc = payout._rpc, lambda *_: None  # no contract anywhere

    def tearDown(self):
        payout._rpc = self._rpc

    def test_a_real_one(self):
        self.assertEqual(sitesig.check("presign-guard.fizzl.eu", [FIZZL_SIG], [(OTHER, BASE), (FIZZL, BASE)]),
                         ("signed", [(FIZZL, "wallet")]))

    def test_same_signature_on_another_site_or_for_another_wallet_proves_nothing(self):
        self.assertEqual(sitesig.check("evil.example", [FIZZL_SIG], [(FIZZL, BASE)]), ("other", []))
        self.assertEqual(sitesig.check("presign-guard.fizzl.eu", [FIZZL_SIG], [(OTHER, BASE)]), ("other", []))
        self.assertEqual(sitesig.check("presign-guard.fizzl.eu", [FIZZL_SIG], []), ("other", []))

    def test_text_that_is_no_signature(self):
        self.assertEqual(sitesig.check("api.example.com", ["dns-txt:_x402.api.example.com", "https://example.com/terms"],
                                       [(FIZZL, BASE)]), ("not_signed", []))
        self.assertEqual(sitesig.check("api.example.com", [], [(FIZZL, BASE)]), ("none", []))

    def test_smart_wallet_is_asked_only_on_the_network_its_listing_names(self):
        asked = []

        def rpc(method, params, url=None):
            asked.append(url)
            return "0x6080" if method == "eth_getCode" else "0x1626ba7e" + "00" * 28
        payout._rpc = rpc
        long_sig = "0x" + "ab" * 160
        self.assertEqual(sitesig.check("api.example.com", [long_sig], [(OTHER, "base")]),
                         ("signed", [(OTHER, "contract")]))
        self.assertEqual(set(asked), {payout.SIGNATURE_RPCS()[BASE]})
        asked.clear()
        self.assertEqual(sitesig.check("api.example.com", [long_sig], [(OTHER, None)])[0], "other")
        self.assertEqual(asked, [])

    def test_rpc_trouble_is_not_a_match(self):
        def down(*_):
            raise OSError("down")
        payout._rpc = down
        self.assertEqual(sitesig.check("api.example.com", ["0x" + "ab" * 160], [(OTHER, BASE)]), ("other", []))


class Solana(unittest.TestCase):
    # Made with a throwaway key over https://api.example.com
    PUB = bytes.fromhex("e3033fdb5091ea0da5c0e4773053e129d64b13eb8c5627a4d9c42862679eb638")
    SIG = bytes.fromhex("d2f055eaa096065240a4e1b8028f55ad7e4944a39ac4455919930af74a73a5ef"
                        "2b1ef3e48a23335e93c05cfbab0b828181a8f9d3f11a3d49ce98eeed7c65bd0b")

    def test_solana_wallet_in_either_spelling(self):
        wallet = b58(self.PUB)
        for text in (b58(self.SIG), self.SIG.hex(), "0x" + self.SIG.hex()):
            self.assertEqual(sitesig.check("api.example.com", [text], [(OTHER, None), (wallet, None)], ask_contracts=False),
                             ("signed", [(wallet, "wallet")]))
        self.assertEqual(sitesig.check("www.example.com", [b58(self.SIG)], [(wallet, None)])[0], "other")

    def test_rfc8032_vector(self):
        self.assertTrue(sitesig.ed25519_valid(RFC_PUB, b"", RFC_SIG))
        self.assertFalse(sitesig.ed25519_valid(RFC_PUB, b"x", RFC_SIG))
        self.assertFalse(sitesig.ed25519_valid(RFC_PUB, b"", RFC_SIG[:63] + b"\x00"))

    def test_small_order_key_is_refused(self):
        self.assertFalse(sitesig.ed25519_valid((1).to_bytes(32, "little"), b"anything", (1).to_bytes(32, "little") + bytes(32)))


if __name__ == "__main__":
    unittest.main()
