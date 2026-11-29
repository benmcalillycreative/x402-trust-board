"""scores.json split for Cloudflare Pages' 25 MiB file limit: the index keeps generated_at and names every
part; joining the parts gives back every endpoint in order; a file that fits is left alone."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import split_scores  # noqa: E402


class Split(unittest.TestCase):
    def test_split_and_join(self):
        site = Path(tempfile.mkdtemp())
        eps = [{"resource": f"https://h{i}.example/x", "grade": "A", "pad": "x" * 200} for i in range(500)]
        (site / "scores.json").write_text(json.dumps({"generated_at": "T", "window_days": 7, "endpoints": eps}))
        old = split_scores.LIMIT
        split_scores.LIMIT = 30_000
        try:
            n = split_scores.split(site)
        finally:
            split_scores.LIMIT = old
        self.assertGreater(n, 1)
        idx = json.loads((site / "scores.json").read_text())
        self.assertEqual((idx["generated_at"], idx["endpoints_total"], len(idx["parts"])), ("T", 500, n))
        joined = []
        for url in idx["parts"]:
            f = site / url.split("settlewatch.com/", 1)[1]
            self.assertLessEqual(f.stat().st_size, 30_000 + 200, "a part stays near the limit")
            part = json.loads(f.read_text())
            joined += part["endpoints"]
        self.assertEqual(joined, eps)

    def test_small_file_untouched(self):
        site = Path(tempfile.mkdtemp())
        (site / "scores.json").write_text('{"generated_at":"T","endpoints":[]}')
        self.assertEqual(split_scores.split(site), 0)
        self.assertEqual((site / "scores.json").read_text(), '{"generated_at":"T","endpoints":[]}')


if __name__ == "__main__":
    unittest.main()
