"""Ownership signatures in openapi.json (x402scan / AgentCash). Offline.

The real signature below is public: its seller publishes it so that x402scan can read it.
"""

import sqlite3
import unittest

from x402trust import agentdocs, db, pages, payout, sitesig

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


def row(host, pay_to=FIZZL, network=BASE):
    return {"resource": f"https://{host}/a", "host": host, "service_name": "Example", "grade": "A", "score": 90, "flags": [],
            "uptime": 1.0, "uptime_30d": 1.0, "probes_30d": 30, "history_days": 30, "p50_latency_ms": 100, "probes": 5,
            "listed_usd": 0.01, "network": network, "pay_to": pay_to, "protocol": "x402", "catalogs": None,
            "listed_on": ["bazaar"], "curated": 0, "catalog_json": None}


class Stored(unittest.TestCase):
    HOST = "presign-guard.fizzl.eu"

    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(db.SCHEMA)
        self.conn.execute("INSERT INTO endpoints (resource, host, first_seen, last_seen, pay_to, network) VALUES (?,?,?,?,?,?)",
                          (f"https://{self.HOST}/a", self.HOST, db.now(), db.now(), FIZZL, BASE))
        self.answer = ({"x-agentcash-provenance": {"ownershipProofs": [FIZZL_SIG]}}, "")
        self._fetch, sitesig.fetch = sitesig.fetch, lambda host: self.answer

    def tearDown(self):
        sitesig.fetch = self._fetch

    def run_(self):
        sitesig.run(self.conn, [self.HOST], log=lambda *_: None)
        return sitesig.load(self.conn)

    def test_signed_then_unreachable_then_gone(self):
        self.assertEqual(self.run_()[self.HOST]["addresses"], [FIZZL])
        self.answer = (None, "timed out")
        self.assertIn(self.HOST, self.run_())       # trouble reaching it is no evidence: keep the last answer
        self.answer = (None, "HTTP 404")
        self.assertEqual(self.run_(), {})
        self.answer = ({}, "")
        self.assertEqual(self.run_(), {})

    def test_first_look_that_fails_shows_nothing(self):
        self.answer = (None, "timed out")
        self.assertEqual(self.run_(), {})

    def test_a_changed_wallet_drops_the_label(self):
        self.run_()
        self.conn.execute("UPDATE endpoints SET pay_to=?", (OTHER,))
        self.assertEqual(sitesig.load(self.conn), {})

    def test_an_old_result_expires(self):
        self.run_()
        self.conn.execute("UPDATE site_signature_checks SET read_at='2026-01-01T00:00:00Z'")
        self.assertEqual(sitesig.load(self.conn), {})

    def test_out_of_time_leaves_the_site_due(self):
        limit, sitesig.RUN_SECONDS = sitesig.RUN_SECONDS, -1
        try:
            self.assertEqual(self.run_(), {})
        finally:
            sitesig.RUN_SECONDS = limit
        self.assertEqual(sitesig.due(self.conn, [self.HOST]), [self.HOST])
        self.assertIn(self.HOST, self.run_())

    def test_empty_sites_are_read_weekly_and_signed_ones_daily(self):
        self.run_()
        old = sitesig._ago(hours=30)
        self.conn.execute("UPDATE site_signature_checks SET checked_at=?", (old,))
        self.assertEqual(sitesig.due(self.conn, [self.HOST]), [self.HOST])
        self.conn.execute("UPDATE site_signature_checks SET status='none'")
        self.assertEqual(sitesig.due(self.conn, [self.HOST]), [])


class Shown(unittest.TestCase):
    SIG = {"addresses": [FIZZL], "checked_at": "2026-12-26T00:00:00Z"}

    def page(self, host="api.example.com", levels=(), proofs=(), signature=SIG):
        return pages.seller_page(host, [row(host)], set(levels), list(proofs), [], None, None, signature=signature)

    def test_label_is_shown_without_calling_it_verified(self):
        html, svg, grade, verified, _ = self.page()
        self.assertIn("Signed on its website", html)
        self.assertIn("Not verified.", html)
        self.assertIn("weaker than a payout proof", html)
        self.assertIn(f"_x402-payto.api.example.com  TXT  &quot;v=x402payto1; a={FIZZL}; c=eip155:8453&quot;", html)
        self.assertEqual((grade, verified), ("A", ""))
        self.assertEqual(svg, self.page(signature=None)[1])   # the badge doesn't change

    def test_shared_hosting_gets_no_dns_record(self):
        html = self.page(host="shop.workers.dev")[0]
        self.assertIn("Signed on its website", html)
        self.assertNotIn("_x402-payto.", html)

    def test_a_dns_proof_says_more(self):
        self.assertNotIn("Signed on its website", self.page(levels=["dns"], proofs=[{"address": FIZZL, "level": "dns"}])[0])
        self.assertNotIn("Signed on its website", self.page(signature=None)[0])

    def test_json_keeps_it_out_of_payout(self):
        doc = pages.seller_json("api.example.com", [row("api.example.com")], [], "Example", signature=self.SIG)
        self.assertEqual(doc["site_signature"]["addresses"], [FIZZL])
        self.assertIs(doc["site_signature"]["is_payout_proof"], False)
        self.assertEqual((doc["payout"]["verified"], doc["payout"]["best_level"], doc["payout"]["proofs"]), (False, None, []))
        text = agentdocs.seller_md(doc)
        self.assertIn("don't treat it as verified", text)
        self.assertIn("not proven by the seller", text)
        line = next(x for x in text.splitlines() if "Signed on its website" in x)
        self.assertNotIn(FIZZL, line)   # agents check the wallet a 402 asks for, never copy one from here
        self.assertIsNone(pages.seller_json("api.example.com", [row("api.example.com")], [], "Example")["site_signature"])


if __name__ == "__main__":
    unittest.main()
