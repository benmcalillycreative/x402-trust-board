import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class PublishCopiesEveryPage(unittest.TestCase):
    """Every top-level page the engine writes must be copied by publish.sh, or it 404s on the site."""

    def test_pages_written_are_published(self):
        src = "".join((ROOT / "x402trust" / f).read_text() for f in ("pages.py", "report.py", "stats.py"))
        written = set(re.findall(r'(?:outdir|config\.REPORT_DIR) / "([\w-]+\.(?:html|json))"', src))
        written.discard("leaderboard.html")  # published as index.html
        publish = (ROOT / "publish.sh").read_text()
        missing = sorted(f for f in written if f'"$REPORTS/{f}"' not in publish)
        self.assertEqual(missing, [], "publish.sh doesn't copy: " + ", ".join(missing))

    def test_private_numbers_are_never_published(self):
        publish = (ROOT / "publish.sh").read_text()
        self.assertNotIn("stats.json", publish, "usage numbers stay on this computer")


if __name__ == "__main__":
    unittest.main()
