"""How many sellers on the public board already sign for their own site (see x402trust/sitesig.py).

Reads the public board and each seller's own openapi.json, once, and prints totals only: no seller is named.
Changes nothing.
"""

import json
import sys
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from x402trust import config, payout, psl, sitesig  # noqa: E402

SITE = "https://settlewatch.com"


def get(path):
    req = urllib.request.Request(SITE + path, headers={"User-Agent": config.USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read())


def read(host):
    try:
        doc, problem = sitesig.fetch(host)
    except Exception as exc:  # one odd site must not stop the count
        return host, None, type(exc).__name__
    return host, None if doc is None else sitesig.proofs_in(doc), problem


def main():
    scores = get("/scores.json")
    endpoints = scores.get("endpoints") or []
    for part in scores.get("parts") or []:  # split_scores.py: the full list comes in parts
        endpoints += get(part.removeprefix(SITE))["endpoints"]
    hosts = sorted({e["host"] for e in endpoints if e.get("host")})
    print(f"Board data from {scores['generated_at']}: {len(hosts):,} sellers")
    with ThreadPoolExecutor(max_workers=32) as pool:
        got = list(pool.map(read, hosts))
    readable = [(h, p) for h, p, _ in got if p is not None]
    print(f"Has a readable openapi.json: {len(readable):,}")
    why = Counter("HTTP 404" if x == "HTTP 404" else "other HTTP" if x.startswith("HTTP") else x if x in (
        "not JSON", "not a JSON object", "file too large") else "couldn't connect" for _, p, x in got if p is None)
    print("  not readable:", dict(why.most_common()))
    fields = [(h, p) for h, p in readable if p]
    print(f"Has something in the ownership field: {len(fields):,}")

    status, signed, no_record = Counter(), [], 0
    for host, proofs in fields:
        try:
            rec = get(f"/seller/{host}.json")
        except Exception:
            no_record += 1
            continue
        wallets = [(e.get("listed_pay_to"), e.get("network")) for e in rec.get("endpoints", []) if e.get("listed_pay_to")]
        kind, found = sitesig.check(host, proofs, wallets)
        if kind == "other" and not wallets:
            kind = "other, and no wallet on the board to compare"
        status[kind] += 1
        if kind == "signed":
            signed.append((host, found, rec))
    print("  results:", dict(status.most_common()), f"; no board record: {no_record}")

    wallets = {a.lower() if a.startswith("0x") else a for _, f, _ in signed for a, _ in f}
    domains = {h if any(h.endswith("." + s) for s in payout.SHARED_SUFFIXES) else ".".join(
        h.split(".")[-(psl.public_suffix(h)[0].count(".") + 2):]) for h, _, _ in signed}
    print(f"Correctly signed: {len(signed):,} sites, {len(wallets):,} different wallets, {len(domains):,} different domains")
    print("  signed by a smart wallet:", sum(any(k == "contract" for _, k in f) for _, f, _ in signed))
    proven = [r for _, _, r in signed if (r.get("payout") or {}).get("verified")]
    print("  already have a payout proof:", len(proven))
    can = [h for h, _, _ in signed if payout.dns_names(h)]
    print("  on their own domain, so they could add the DNS record:", len(can))
    chain = [r["onchain"] for _, _, r in signed if r.get("onchain")]
    print("  with 10 or more payers in 30 days:", sum(c["payers"] >= 10 for c in chain),
          "; with $100 or more:", sum(c["usd"] >= 100 for c in chain),
          "; with $1,000 or more:", sum(c["usd"] >= 1000 for c in chain))
    print("  grades:", dict(Counter(r.get("grade") for _, _, r in signed).most_common()))


if __name__ == "__main__":
    main()
