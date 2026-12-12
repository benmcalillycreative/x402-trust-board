"""A site build keeps only this run's seller files: sellers that are no longer listed don't pile up in
seller/ and badge/ (Cloudflare Pages caps a deployment at 20,000 files), and other files are left alone."""

import tempfile
import unittest
from pathlib import Path

from x402trust import crawl, db, pages, report, score


class Prune(unittest.TestCase):
    def test_old_seller_files_are_removed(self):
        conn = db.connect(Path(tempfile.mkdtemp()) / "t.db")
        crawl.upsert(conn, {"resource": "https://api.example.com/v1/x", "type": "http", "x402Version": 2,
                            "accepts": [{"scheme": "exact", "network": "eip155:8453", "asset": "0x" + "1" * 40,
                                         "amount": "1000", "payTo": "0x" + "a" * 40}]}, "2026-11-01T00:00:00Z")
        score.run(conn, log=lambda *_: None)
        out = Path(tempfile.mkdtemp())
        (out / "seller").mkdir()
        (out / "badge").mkdir()
        for name in ("gone.example.com.html", "gone.example.com.json", "gone.example.com.md", "notes.txt"):
            (out / "seller" / name).write_text("old")
        (out / "badge" / "gone.example.com.svg").write_text("old")
        pages.build(conn, report.load(conn), out, log=lambda *_: None)
        left = sorted(p.name for p in (out / "seller").iterdir())
        self.assertNotIn("gone.example.com.html", left)
        self.assertNotIn("gone.example.com.md", left)
        self.assertIn("notes.txt", left)  # not a seller file: left alone
        self.assertIn("api.example.com.html", left)
        self.assertEqual([p.name for p in (out / "badge").iterdir()], ["api.example.com.svg"])


if __name__ == "__main__":
    unittest.main()
