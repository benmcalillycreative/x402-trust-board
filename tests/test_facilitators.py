"""Facilitator settlement wallets: a private daily snapshot that nothing on the board reads."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from x402trust import db, facilitators

A = "0x" + "a1" * 20
B = "0x" + "b2" * 20
OTHER = "0x" + "c3" * 20


def registry(tmp):
    p = Path(tmp) / "w.json"
    p.write_text(json.dumps({"source": "test", "facilitators": {
        "alpha": {"name": "Alpha", "base": [A.upper().replace("0X", "0x")]},
        "beta": {"name": "Beta", "base": [B]}}}))
    return p


class FakeChain:
    def __init__(self, head=1_000_000):
        self.head = head
        self.calls = []

    def __call__(self, method, params):
        self.calls.append(method)
        if method == "eth_blockNumber":
            return hex(self.head)
        if method == "eth_getBalance":
            if params[0] == B:
                raise RuntimeError("node said no")
            return hex(5 * 10**15)
        if method == "eth_getTransactionCount":
            return hex(42)
        raise AssertionError(method)


def tx(frm, ok=True, gas=21000, price=10**6):
    return {"from": frm, "isError": "0" if ok else "1", "txreceipt_status": "1" if ok else "0",
            "gasUsed": str(gas), "gasPrice": str(price)}


class Blockscout:
    def __init__(self):
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        if A in url:
            # two settlements, one revert, and a row that isn't from this wallet (an incoming transfer)
            return {"status": "1", "message": "OK", "result": [tx(A), tx(A, ok=False), tx(OTHER)]}
        return {"status": "0", "message": "No transactions found", "result": []}


class Snapshot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.conn = db.connect(Path(self.tmp) / "t.db")
        self.path = registry(self.tmp)

    def run_once(self, now=None, force=False, chain=None, bs=None):
        return facilitators.run(self.conn, log=lambda *_: None, force=force, rpc=chain or FakeChain(),
                                get_json=bs or Blockscout(), wallets_path=self.path, now=now, pace=0)

    def rows(self):
        return {r[0]: r for r in self.conn.execute(
            "SELECT address, balance_wei, nonce, txs, reverted, gas_wei, capped, error, from_block, to_block "
            "FROM facilitator_snapshots")}

    def test_records_balance_nonce_and_reverted_transactions(self):
        self.assertEqual(self.run_once(), 2)
        r = self.rows()
        a = r[A]
        self.assertEqual(a[1], str(5 * 10**15))
        self.assertEqual(a[2], 42)
        self.assertEqual((a[3], a[4]), (2, 1), "only transactions the wallet sent count")
        self.assertEqual(a[5], str(2 * 21000 * 10**6))
        self.assertEqual(a[6], 0)
        self.assertIsNone(a[7])
        self.assertEqual((a[8], a[9]), (1_000_000 - facilitators.BLOCKS_PER_DAY, 1_000_000))

    def test_a_failed_read_is_recorded_not_fatal(self):
        self.run_once()
        b = self.rows()[B]
        self.assertIsNone(b[1])
        self.assertIn("node said no", b[7])
        self.assertEqual((b[3], b[4]), (0, 0), "no transactions is a result, not an error")

    def test_once_a_day_and_the_next_window_starts_where_the_last_ended(self):
        t0 = datetime(2026, 12, 4, 9, tzinfo=timezone.utc)
        self.run_once(now=t0)
        self.assertEqual(self.run_once(now=t0 + timedelta(hours=5)), 0)
        chain = FakeChain(head=1_040_000)
        bs = Blockscout()
        self.assertEqual(self.run_once(now=t0 + timedelta(hours=24), chain=chain, bs=bs), 2)
        self.assertIn("startblock=1000001", bs.urls[0])
        n = self.conn.execute("SELECT count(DISTINCT ts) FROM facilitator_snapshots").fetchone()[0]
        self.assertEqual(n, 2)

    def test_a_busy_wallet_is_marked_sampled(self):
        class Busy(Blockscout):
            def __call__(self, url):
                return {"status": "1", "result": [tx(A)] * facilitators.SAMPLE_CAP}
        self.run_once(bs=Busy())
        self.assertEqual(self.rows()[A][6], 1)

    def test_summary_is_local_text(self):
        self.run_once()
        out = facilitators.summary(self.conn)
        self.assertIn("alpha", out)
        self.assertIn("50.00%", out)
        self.assertIn("private", out)

    def test_the_shipped_registry_reads(self):
        ws = facilitators.wallets()
        self.assertGreater(len(ws), 20)
        for _fid, _name, addr in ws:
            self.assertTrue(addr.startswith("0x") and len(addr) == 42 and addr == addr.lower())


if __name__ == "__main__":
    unittest.main()
