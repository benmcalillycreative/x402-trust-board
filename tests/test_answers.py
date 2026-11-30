"""A directory can list an endpoint under one protocol while its live 402 uses another.

The 402 Index lists some x402 routes as L402. Pages must describe what a buyer is actually asked for
(protocol), while still saying where the endpoint is listed (listed_on)."""
import tempfile
import unittest
from pathlib import Path

from x402trust import db, report, score


def probe(resource, ts, protocol, outcome="healthy", pay_to="0x30797b9C2860B182e17223c4dB5c4eEa45E69C4A"):
    return {"resource": resource, "ts": ts, "outcome": outcome, "protocol": protocol, "quoted_pay_to": pay_to,
            "status_code": 402, "latency_ms": 100, "quoted_amount": "2000", "quoted_usd": 0.002,
            "quoted_network": "eip155:8453", "quoted_asset": None, "payto_matches": None, "price_matches": None,
            "error": None, "quoted_example": None}


class Answers(unittest.TestCase):
    def test_latest_healthy_check_decides(self):
        r = "https://api.example.com/uuid"
        self.assertEqual(score.answers([probe(r, "t1", "v2")]), "x402")
        self.assertEqual(score.answers([probe(r, "t1", "l402"), probe(r, "t2", "v2")]), "x402")
        self.assertEqual(score.answers([probe(r, "t1", "v2"), probe(r, "t2", "none", outcome="broken_402")]), "x402")
        self.assertEqual(score.answers([probe(r, "t1", "mpp")]), "mpp")
        self.assertIsNone(score.answers([probe(r, "t1", "none", outcome="unreachable")]))
        self.assertIsNone(score.answers([]))

    def test_listed_as_l402_answering_x402(self):
        with tempfile.TemporaryDirectory() as d:
            conn = db.connect(Path(d) / "t.db")
            now = db.now()
            for path, answers in (("/uuid", "x402"), ("/lightning", "l402"), ("/never", None)):
                res = f"https://api.example.com{path}"
                conn.execute("INSERT INTO endpoints (resource, host, first_seen, last_seen, protocol) VALUES (?,?,?,?,?)",
                             (res, "api.example.com", now, now, "l402"))
                conn.execute("INSERT INTO scores (resource, computed_at, probes, score, grade, flags, answers) "
                             "VALUES (?,?,?,?,?,?,?)", (res, now, 3, 90, "A", "[]", answers))
            conn.commit()
            rows = {r["resource"].rsplit("/", 1)[-1]: r for r in report.load(conn)}
            self.assertEqual(rows["uuid"]["protocol"], "x402", "labelled by what the live 402 asks for")
            self.assertEqual(report.listed_on(rows["uuid"]), ["l402"], "still listed in the 402 Index")
            self.assertEqual(rows["lightning"]["protocol"], "l402")
            self.assertEqual(rows["never"]["protocol"], "l402", "no healthy check yet: fall back to the listing")


if __name__ == "__main__":
    unittest.main()
