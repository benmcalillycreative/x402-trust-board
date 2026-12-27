"""Network-scoped payout proofs (spec 3.1 c=, 6.2) through the board: stored scopes, scoring, the seller file."""

import json
import tempfile
import unittest
from collections import defaultdict
from pathlib import Path

from x402trust import config, db, payout
from x402trust.score import Context, wallet_flags

ADDR = "0x" + "a1" * 20
OTHER = "0x" + "b2" * 20
HOST = "seller.example"


class Scope(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = config.DB_PATH
        config.DB_PATH = Path(self.tmp.name) / "t.db"
        self.conn = db.connect()

    def tearDown(self):
        self.conn.close()
        config.DB_PATH = self.old
        self.tmp.cleanup()

    def proof(self, network, **kw):
        return {"source": "dns", "domain": HOST, "address": ADDR, "issued": None, "signer": "unsigned", "detail": "",
                "family": "eip155", "network": network, "dnssec": "validated", **kw}

    def test_records_for_several_networks_keep_them_all_and_an_unscoped_one_wins(self):
        payout.save(self.conn, HOST, [self.proof("eip155:8453"), self.proof("eip155:4217")], "")
        self.assertEqual(payout.scopes(self.conn), {HOST: {ADDR: {"eip155:8453", "eip155:4217"}}})
        self.assertEqual(self.conn.execute("SELECT dnssec FROM payout_proofs").fetchone()[0], "validated")
        payout.save(self.conn, HOST, [self.proof("eip155:8453"), self.proof(None)], "")
        self.assertEqual(payout.scopes(self.conn), {HOST: {}})

    def test_the_sites_own_manifest_never_widens_a_scoped_proof(self):
        """A manifest names the same wallets with no network; the file's or DNS record's network and family stay."""
        sol, sol_net = "6jfVmyYmG3fcdXSCtAgaUcpRnq4mpNMYByghRWhFknTX", "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"
        evm = "0x" + "ab" * 20

        def row(source, address, signer="", family=None, network=None):
            return {"source": source, "domain": "a.com", "address": payout.norm_addr(address), "issued": None,
                    "signer": signer, "detail": "", "family": family, "network": network, "dnssec": None}
        for source in ("site", "dns"):
            strong = [row(source, evm, "wallet", "eip155", "eip155:8453"), row(source, sol, "", "solana", sol_net)]
            weak = [row("manifest", evm, "", "eip155"), row("manifest", sol)]
            for rows in (strong + weak, weak + strong):
                with tempfile.TemporaryDirectory() as d:
                    conn = db.connect(Path(d) / "t.db")
                    payout.save(conn, "a.com", rows, "")
                    self.assertEqual(payout.scopes(conn)["a.com"],
                                     {evm: {"eip155:8453"}, payout.norm_addr(sol): {sol_net}})
                    self.assertEqual(payout.families(conn)["a.com"], {evm: "eip155", payout.norm_addr(sol): "solana"})
                    conn.close()

    def test_scoring_counts_a_scoped_proof_only_on_its_network(self):
        c = Context.__new__(Context)
        c.wallet_domains, c.rotating_hosts = defaultdict(set), set()
        c.payout = {HOST: {ADDR: "dns_signed"}}
        c.payout_scope = {HOST: {ADDR: {"eip155:8453"}}}
        ep = {"host": HOST, "resource": f"https://{HOST}/x", "protocol": "x402",
              "catalog_json": json.dumps({"accepts": [{"scheme": "exact", "network": "eip155:8453", "payTo": None}]})}
        on = lambda a, net: [{"quoted_pay_to": a, "quoted_network": net}]
        self.assertEqual(wallet_flags(ep, on(ADDR, "eip155:8453"), c), {"payout_verified_dns"})
        self.assertEqual(wallet_flags(ep, on(OTHER, "eip155:8453"), c), {"payout_mismatch"})
        # Moved to another chain: neither verified nor contradicted by the Base-only proof.
        for a in (ADDR, OTHER):
            flags = wallet_flags(ep, on(a, "eip155:10"), c)
            self.assertNotIn("payout_verified_dns", flags)
            self.assertNotIn("payout_mismatch", flags)

    def test_signed_message_carries_the_network_only_when_scoped(self):
        plain = payout.message("Seller.example", ADDR, "2026-12-17")
        self.assertNotIn("Network:", plain)
        scoped = payout.message("Seller.example", ADDR, "2026-12-17", "eip155:8453")
        self.assertEqual(scoped.split("\n")[3:5], ["Pay-to: " + ADDR, "Network: eip155:8453"])
        self.assertTrue(scoped.endswith("Issued: 2026-12-17"))


if __name__ == "__main__":
    unittest.main()
