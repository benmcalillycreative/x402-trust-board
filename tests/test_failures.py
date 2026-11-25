"""`failures HOST` lists the checks a seller failed, with times, for lining up with their logs."""

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from x402trust import db, failures

NOW = datetime.now(timezone.utc)


def ts(hours_ago):
    return (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


class Failures(unittest.TestCase):
    def setUp(self):
        self.conn = db.connect(Path(tempfile.mkdtemp()) / "t.db")
        add = lambda url, h, outcome, code=None, err=None: self.conn.execute(
            "INSERT INTO probes (resource, ts, outcome, status_code, error) VALUES (?,?,?,?,?)",
            (url, ts(h), outcome, code, err))
        add("https://www.kog.example/v1/video", 50, "healthy", 402)
        add("https://www.kog.example/v1/video", 30, "unreachable", None, "timed out")
        add("https://www.kog.example/v1/image", 20, "http_error", 530)
        add("https://www.kog.example/v1/image", 10, "healthy", 402)
        add("https://www.kog.example/v1/image", 5, "unreachable", None, "PROTOCOL_VERSION")  # ours: not counted
        add("https://other.example/v1/video", 30, "unreachable", None, "timed out")
        add("https://www.kog.example/v1/video", 24 * 40, "unreachable", None, "timed out")  # too old

    def test_lists_failures_for_host_only(self):
        checks, failed = failures.find(self.conn, "https://www.kog.example/anything")
        self.assertEqual([f[1] for f in failed], ["/v1/video", "/v1/image"])
        self.assertEqual(checks, {"/v1/video": [2, 1], "/v1/image": [2, 1]})

    def test_text(self):
        out = failures.text(self.conn, "www.kog.example")
        self.assertIn("/v1/video  no answer", out)
        self.assertIn("/v1/image: 1 / 2", out)
        self.assertIn("No checks", failures.text(self.conn, "nobody.example"))


if __name__ == "__main__":
    unittest.main()
