"""The code behind each Base payout address: classified, stored once a day, and a change kept with what
came before and shown as information on the endpoints that quote the address."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from x402trust import chain, db, score, walletcode

A = "0x" + "a" * 40
D1 = "0x" + "1" * 40
D2 = "0x" + "2" * 40


def delegation(d):
    return "0xef0100" + d[2:]


class Classify(unittest.TestCase):
    def test_kinds(self):
        self.assertEqual(walletcode.classify("0x"), ("account", None, None))
        self.assertEqual(walletcode.classify(None), ("account", None, None))
        self.assertEqual(walletcode.classify(delegation(D1)), ("eip7702", D1, None))
        kind, delegate, h = walletcode.classify("0x6080604052")
        self.assertEqual((kind, delegate), ("contract", None))
        self.assertEqual(len(h), 64)


class Record(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(Path(tempfile.mkdtemp()) / "t.db")

    def test_first_reading_is_not_a_change(self):
        self.assertIsNone(walletcode.record(self.conn, A, delegation(D1), ts="2026-12-01T00:00:00Z"))
        self.assertIsNone(walletcode.record(self.conn, A, delegation(D1), ts="2026-12-02T00:00:00Z"))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM payto_code_history").fetchone()[0], 1)

    def test_new_delegate_is_a_change_and_keeps_history(self):
        walletcode.record(self.conn, A, delegation(D1), ts="2026-12-01T00:00:00Z")
        before = walletcode.record(self.conn, A, delegation(D2), ts="2099-01-01T00:00:00Z")
        self.assertEqual(before, ("eip7702", D1, None))
        rows = self.conn.execute("SELECT delegate FROM payto_code_history WHERE address=? ORDER BY ts", (A,)).fetchall()
        self.assertEqual([r[0] for r in rows], [D1, D2])

    def test_recent_changes_names_before_and_after(self):
        walletcode.record(self.conn, A, "0x", ts="2026-12-01T00:00:00Z")
        walletcode.record(self.conn, A, delegation(D1), ts=db.now())
        ch = walletcode.recent_changes(self.conn)
        self.assertEqual(ch[A]["before"], ("account", None))
        self.assertEqual(ch[A]["now"], ("eip7702", D1))

    def test_old_change_drops_off(self):
        walletcode.record(self.conn, A, "0x", ts="2026-01-01T00:00:00Z")
        walletcode.record(self.conn, A, delegation(D1), ts="2026-01-02T00:00:00Z")
        self.assertEqual(walletcode.recent_changes(self.conn), {})


class Run(unittest.TestCase):
    def test_reads_due_addresses_and_stops_cleanly_when_rate_limited(self):
        conn = db.connect(Path(tempfile.mkdtemp()) / "t.db")
        B = "0x" + "b" * 40
        calls = []

        def read(a):
            calls.append(a)
            if a == B:
                raise chain.RateLimited("slow down")
            return "0x"

        with mock.patch.object(chain, "tracked_addresses", return_value=[A, B]):
            walletcode.run(conn, log=lambda *_: None, read=read)
            self.assertEqual(calls, [A, B])
            self.assertIsNotNone(conn.execute("SELECT 1 FROM payto_code WHERE address=?", (A,)).fetchone())
            calls.clear()
            walletcode.run(conn, log=lambda *_: None, read=read)
            self.assertEqual(calls, [B])  # A was read within the day; B is still due


class Flag(unittest.TestCase):
    def test_changed_code_on_latest_quote_is_information(self):
        ctx = type("C", (), {"code_changes": {A: {}}})()
        self.assertEqual(score.code_flags([{"quoted_pay_to": A.upper().replace("0X", "0x")}], ctx), {"payto_code_changed"})
        self.assertEqual(score.code_flags([{"quoted_pay_to": D1}], ctx), set())
        self.assertEqual(score.severity("payto_code_changed"), "info")


if __name__ == "__main__":
    unittest.main()
