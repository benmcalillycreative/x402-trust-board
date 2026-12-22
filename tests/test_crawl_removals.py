"""A listing is only called removed once the Bazaar's own list for that wallet doesn't have it. No network."""

import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("X402T_DATA_DIR", tempfile.mkdtemp())

from x402trust import config, crawl, db  # noqa: E402

W1, W2 = "0x" + "11" * 20, "0x" + "22" * 20


def ago(**kw):
    return (datetime.now(timezone.utc) - timedelta(**kw)).strftime("%Y-%m-%dT%H:%M:%SZ")


class Removals(unittest.TestCase):
    def setUp(self):
        self.old = config.DATA_DIR, config.DB_PATH
        config.DATA_DIR = Path(tempfile.mkdtemp())
        config.DB_PATH = config.DATA_DIR / "trust.db"
        self.conn = db.connect()
        self.addCleanup(self.restore)

    def restore(self):
        self.conn.close()
        config.DATA_DIR, config.DB_PATH = self.old

    def add(self, name, pay_to, last_seen, delisted=0):
        self.conn.execute("INSERT INTO endpoints (resource, host, first_seen, last_seen, pay_to, delisted, source, protocol) "
                          "VALUES (?,?,?,?,?,?,'bazaar','x402')",
                          (f"https://s.example/{name}", "s.example", ago(days=30), last_seen, pay_to, delisted))

    def crawl(self, answers):
        """One crawl whose pages hold only an unrelated listing; `answers` = wallet -> listed names, or None."""
        page = [({"resource": "https://other.example/x", "accepts": []}, 1)]
        def merchant(pay_to, wanted):
            a = answers.get(pay_to)
            return None if a is None else {r for r in wanted if r.rsplit("/", 1)[1] in a}
        with mock.patch.object(crawl, "iter_catalog", lambda log: iter(page)), \
                mock.patch.object(crawl, "listed_by_merchant", merchant), mock.patch.object(crawl, "MERCHANT_DELAY", 0):
            crawl.run(self.conn, log=lambda *_: None)

    def delisted(self, name):
        return self.conn.execute("SELECT delisted FROM endpoints WHERE resource=?", (f"https://s.example/{name}",)).fetchone()[0]

    def test_skipped_by_paging_is_not_removed(self):
        self.add("tts", W1, ago(hours=49))
        self.add("left", W1, ago(hours=49))
        self.crawl({W1: {"tts"}})
        self.assertEqual((self.delisted("tts"), self.delisted("left")), (0, 1))
        seen = self.conn.execute("SELECT last_seen FROM endpoints WHERE resource LIKE '%/tts'").fetchone()[0]
        self.assertGreater(seen, ago(hours=1))

    def test_no_answer_waits_then_gives_up_after_a_week(self):
        self.add("new", W2, ago(hours=49))
        self.add("old", W2, ago(days=8))
        self.crawl({W2: None})
        self.assertEqual((self.delisted("new"), self.delisted("old")), (0, 1))

    def test_wrong_recent_removal_is_put_back(self):
        self.add("tts", W1, ago(days=3), delisted=1)
        self.add("gone", W1, ago(days=3), delisted=1)
        self.crawl({W1: {"tts"}})
        self.assertEqual((self.delisted("tts"), self.delisted("gone")), (0, 1))


class MerchantList(unittest.TestCase):
    def ask(self, pages, wanted):
        import io, json
        calls = iter(pages)
        def open_(req, timeout):
            p = next(calls)
            if isinstance(p, Exception):
                raise p
            return io.BytesIO(json.dumps(p).encode())
        with mock.patch.object(crawl.urllib.request, "urlopen", open_):
            return crawl.listed_by_merchant(W1, wanted)

    def page(self, names, total):
        return {"resources": [{"resource": n} for n in names], "pagination": {"total": total}}

    def test_reads_every_page_and_never_guesses(self):
        self.assertEqual(self.ask([self.page(["a"], 2), self.page(["b"], 2)], {"b", "c"}), {"b"})
        self.assertEqual(self.ask([self.page([], 0)], {"b"}), set())
        self.assertIsNone(self.ask([self.page(["a"], 9), self.page([], 9)], {"b"}))
        self.assertIsNone(self.ask([OSError("down")], {"b"}))
        self.assertIsNone(self.ask([{"error": "x"}], {"b"}))


if __name__ == "__main__":
    unittest.main()
