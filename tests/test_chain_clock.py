"""Block numbers and dates on Base: the speed change of November 5, 2026, the next one, and the one-time repair."""

import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from x402trust import chain, config, db

DAY = 86400
A, NEW = "0x" + "aa" * 20, "0x" + "bb" * 20
PAYER = "0x" + "cc" * 20


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Clock(unittest.TestCase):
    def test_both_speeds_against_real_blocks(self):
        # Read from Base on December 28, 2026.
        c = chain.Clock([chain.GENESIS, chain.DENIM, (76_523_038, 1798494983)])
        for block, when in ((66_523_038, "2026-12-05T18:23:03Z"), (73_523_038, "2026-12-21T23:16:23Z")):
            real = datetime.strptime(when, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
            self.assertAlmostEqual(c.time_of(block), real, delta=1)
        self.assertAlmostEqual(c.time_of(50_000_000), 1686789347 + 100_000_000, delta=3)
        for t in (1790000000, 1795000000, 1798000000):
            self.assertAlmostEqual(c.time_of(c.block_at(t)), t, delta=2)

    def test_another_speed_change_is_followed(self):
        head, t = 80_000_000, chain.DENIM[1] + (80_000_000 - chain.DENIM[0]) // 5
        later = (head + 10 * DAY * 10, t + 10 * DAY)       # ten blocks a second from here on
        c = chain.Clock([chain.GENESIS, chain.DENIM, (head, t), later])
        self.assertAlmostEqual(c.time_of(head - 5 * DAY), t - DAY, delta=1)
        self.assertAlmostEqual(c.time_of(head + 10 * DAY), t + DAY, delta=1)

    def test_odd_points_never_break_it(self):
        for pts in ([], [(5, 5)], [(10, 100), (20, 50)], [(10, 100), (10, 200)]):
            self.assertGreater(chain.Clock(pts).block_at(time.time()), chain.DENIM[0])


class Repair(unittest.TestCase):
    def setUp(self):
        self.saved = (config.DATA_DIR, config.DB_PATH, chain.head, chain.get_logs, config.CHAIN_BLOCK_STEP)
        config.DATA_DIR = Path(tempfile.mkdtemp())
        config.DB_PATH = config.DATA_DIR / "trust.db"
        config.CHAIN_BLOCK_STEP = 500_000
        self.conn = db.connect()
        self.conn.executescript(chain.SCHEMA)
        self.now = int(time.time())
        self.head = chain.DENIM[0] + (self.now - chain.DENIM[1]) * 5
        # One payment a day for 29 days, to and from each address.
        self.logs, self.asked = [], []
        for d in range(29):
            for i, a in enumerate((A, NEW)):
                b = self.head - d * 5 * DAY - 10
                self.logs += [self.log(b, f"0x{d:02x}{i}1", PAYER, a), self.log(b, f"0x{d:02x}{i}2", a, PAYER)]
        chain.head = lambda: (self.head, self.now)
        chain.get_logs = self.get_logs

    def tearDown(self):
        self.conn.close()
        config.DATA_DIR, config.DB_PATH, chain.head, chain.get_logs, config.CHAIN_BLOCK_STEP = self.saved

    @staticmethod
    def log(block, tx, frm, to):
        return {"transactionHash": tx, "logIndex": "0x0", "blockNumber": hex(block), "data": hex(10**6),
                "topics": [chain.TRANSFER, chain._pad(frm), chain._pad(to)]}

    def get_logs(self, lo, hi, group, direction="in"):
        self.asked.append((lo, hi, direction, tuple(group)))
        want, i = {chain._pad(a) for a in group}, 2 if direction == "in" else 1
        return [lg for lg in self.logs if lo <= int(lg["blockNumber"], 16) <= hi and lg["topics"][i] in want]

    def as_the_old_code_left_it(self):
        """A tracked long enough to have everything; NEW first read 10 days ago, so back to 13 days ago. Every
        payment dated as if blocks took 2 seconds. Money out read for the last 5 days only."""
        c = self.conn
        for a, days, seen in ((A, 60, 30), (NEW, 10, 13)):
            c.execute("INSERT INTO endpoints (resource, host, first_seen, last_seen, method, network, asset, pay_to, "
                      "catalog_json) VALUES (?,?,?,?,'GET',?,?,?,'{}')",
                      (f"https://{a[2:6]}.example/x", f"{a[2:6]}.example", iso(self.now - days * DAY), iso(self.now),
                       chain.CHAIN, chain.USDC_BASE, a))
            c.execute("INSERT INTO chain_addresses VALUES (?,?,?)", (a, self.head - 1000, iso(self.now - days * DAY)))
            c.execute("INSERT INTO chain_out_sync VALUES (?,?)", (a, self.head - 1000))
            for lg in self.logs:
                b, tx = int(lg["blockNumber"], 16), lg["transactionHash"]
                age = (self.head - b) / 5 / DAY
                wrong = iso(self.now - min(age * 86400 * 1.02, 34 * DAY))
                if lg["topics"][2] == chain._pad(a) and age < seen:
                    c.execute("INSERT INTO chain_transfers VALUES (?,0,?,?,?,?,1000000)", (tx, b, wrong, a, PAYER))
                if lg["topics"][1] == chain._pad(a) and age < 5:
                    c.execute("INSERT INTO chain_outgoing VALUES (?,0,?,?,?,?,1000000)", (tx, b, wrong, a, PAYER))
        c.execute("INSERT INTO chain_meta VALUES ('head', ?)", (str(self.head - 1000),))
        c.commit()

    def test_missing_days_are_read_and_dates_put_right(self):
        self.as_the_old_code_left_it()
        self.assertEqual(chain.summaries(self.conn)[NEW]["payments"], 13)
        chain.run(self.conn, log=lambda *_: None)
        s = chain.summaries(self.conn)
        self.assertEqual((s[A]["payments"], s[NEW]["payments"]), (29, 29))
        d = chain.outside_buyers(self.conn)
        self.assertEqual((d[A]["sent_out"], d[NEW]["sent_out"]), (29, 29))
        clk = chain.clock(self.conn)
        for table in ("chain_transfers", "chain_outgoing"):
            for block, ts in self.conn.execute(f"SELECT block, ts FROM {table}"):
                self.assertEqual(ts, clk.iso(block))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM chain_gaps").fetchone()[0], 0)
        # Money in was never read again for the address that already had it all.
        early = [q for q in self.asked if q[2] == "in" and q[0] < self.head - 20 * 5 * DAY]
        self.assertTrue(early and all(q[3] == (NEW,) for q in early))
        self.asked.clear()
        chain.run(self.conn, log=lambda *_: None)
        self.assertLessEqual(len(self.asked), 2, "the repair happens once")

    def test_no_time_left_keeps_the_place_and_todays_payments_come_first(self):
        self.as_the_old_code_left_it()
        chain.run(self.conn, log=lambda *_: None, budget_seconds=0)
        self.assertGreater(self.conn.execute("SELECT COUNT(*) FROM chain_gaps").fetchone()[0], 0)
        self.assertEqual(chain.outside_buyers(self.conn), {}, "not shown while days are missing")
        self.assertIn(NEW, chain.summaries(self.conn), "still on the board meanwhile")
        chain.run(self.conn, log=lambda *_: None)
        self.assertLess(self.asked[0][1] - self.asked[0][0], 500_000)
        self.assertGreater(self.asked[0][0], self.head - 5 * DAY)
        self.assertEqual(chain.summaries(self.conn)[NEW]["payments"], 29)

    def test_a_new_address_is_read_back_the_full_30_days(self):
        self.conn.execute("INSERT INTO endpoints (resource, host, first_seen, last_seen, method, network, asset, pay_to, "
                          "catalog_json) VALUES ('https://n.example/x','n.example',?,?,'GET',?,?,?,'{}')",
                          (iso(self.now), iso(self.now), chain.CHAIN, chain.USDC_BASE, NEW))
        chain.run(self.conn, log=lambda *_: None)
        self.assertEqual(chain.summaries(self.conn)[NEW]["payments"], 29)


if __name__ == "__main__":
    unittest.main()
