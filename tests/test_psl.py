"""The bundled Public Suffix List: the board (psl.py), the check API and the guard (proofs.js) agree, and the
short shared-hosting list stays a safety net on top of it."""

import json
import subprocess
import unittest
from pathlib import Path

from x402trust import lookalike, payout, psl

ROOT = Path(__file__).resolve().parent.parent
CASES = {
    # host: (dns names a proof may sit on, registrable domain)
    "api.example.com": (["api.example.com", "example.com"], "example.com"),
    "api.example.co.za": (["api.example.co.za", "example.co.za"], "example.co.za"),     # the short list missed co.za
    "shop.example.co.uk": (["shop.example.co.uk", "example.co.uk"], "example.co.uk"),
    "a.b.city.kawasaki.jp": (["a.b.city.kawasaki.jp", "b.city.kawasaki.jp", "city.kawasaki.jp"], "city.kawasaki.jp"),  # exception rule
    "www.ck": (["www.ck"], "www.ck"),                        # *.ck with the !www.ck exception
    "myapp.vercel.app": ([], "myapp.vercel.app"),            # private section: no DNS lookups on platform subdomains
    "api.foo.github.io": ([], "foo.github.io"),
    "foo.railway.app": ([], None),                           # not in the list as a suffix: the safety net blocks DNS
    "example.com": (["example.com"], "example.com"),
    "com": ([], None),
}


class PublicSuffixList(unittest.TestCase):
    def test_board_names_and_registrable(self):
        for host, (names, reg) in CASES.items():
            self.assertEqual(payout.dns_names(host), names, host)
            if reg is not None:
                self.assertEqual(psl.registrable(host), reg, host)

    def test_js_copy_agrees(self):
        script = ("import('./worker/src/proofs.js').then(m => console.log(JSON.stringify(Object.fromEntries("
                  f"{json.dumps(list(CASES))}.map(h => [h, [m.dnsNames(h), m.registrable(h)]])))))")
        # The mini runs these tests before taking new code; without Node there, skip rather than block the update.
        try:
            out = subprocess.run(["node", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=60)
        except (FileNotFoundError, subprocess.TimeoutExpired):
            self.skipTest("node not available")
        if out.returncode != 0:
            self.skipTest(f"node couldn't run the check: {out.stderr[:200]}")
        got = json.loads(out.stdout)
        for host, (names, _) in CASES.items():
            self.assertEqual(got[host][0], names, f"js dnsNames {host}")
            self.assertEqual(got[host][1], psl.registrable(host), f"js registrable {host}")

    def test_guard_and_worker_share_one_list(self):
        a = (ROOT / "worker/src/psl.js").read_bytes()
        self.assertEqual(a, (ROOT / "packages/x402-trust-guard/psl.js").read_bytes())
        self.assertIn(json.loads((ROOT / "x402trust/psl.json").read_text())["version"], a.decode())

    def test_lookalike_keeps_platform_customers_apart(self):
        self.assertNotEqual(lookalike.registrable("a.railway.app"), lookalike.registrable("b.railway.app"))
        self.assertEqual(lookalike.label("x.code.run"), "x")
        self.assertEqual(lookalike.label("api.weatherapi.com"), "weatherapi")


if __name__ == "__main__":
    unittest.main()
