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
from x402trust.ethsig import personal_hash, recover_address  # noqa: E402

SITE = "https://settlewatch.com"
SERVERS = {}   # host -> addresses its own openapi.json says it is served from


def get(path):
    req = urllib.request.Request(SITE + path, headers={"User-Agent": config.USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read())


def read(host):
    try:
        doc, problem = sitesig.fetch(host)
    except Exception as exc:  # one odd site must not stop the count
        return host, None, type(exc).__name__
    if doc is None:
        return host, None, problem
    urls = [s.get("url") for s in doc.get("servers") or [] if isinstance(s, dict)] if isinstance(doc.get("servers"), list) else []
    SERVERS[host] = {"/".join(u.split("/")[:3]) for u in urls if isinstance(u, str) and u.startswith("http")}
    return host, sitesig.proofs_in(doc), problem


def explain(host, proofs, wallets, peers=(), copies=0):
    """Why a signature matched none of the site's wallets."""
    if not any(a.startswith("0x") for a, _ in wallets):
        return "no 0x wallet listed"
    apex = ".".join(host.split(".")[-(psl.public_suffix(host)[0].count(".") + 2):])
    said = {"http://": f"http://{host}", "bare host name": host, "bare host name and slash": host + "/",
            "main domain": f"https://{apex}", "www": f"https://www.{apex}", "api": f"https://api.{apex}",
            "openapi.json address": f"https://{host}/openapi.json", "new line at the end": f"https://{host}\n",
            "capital letters": f"HTTPS://{host.upper()}"}
    ours = {a.lower() for a, _ in wallets}
    sigs = [s for s in (sitesig._evm_sig(p) for p in proofs) if s]
    for name, text in said.items():
        for s in sigs:
            if len(s) == 65 and recover_address(personal_hash(text), s) in ours:
                return f"right wallet, signed the wrong text ({name})"
    for origin in SERVERS.get(host, set()) - {f"https://{host}"}:
        for s in sigs:
            if len(s) == 65 and recover_address(personal_hash(origin), s) in ours:
                return "right wallet, signed the address its openapi.json names, which isn't this one"
    for peer in peers:
        for s in sigs:
            if len(s) == 65 and recover_address(personal_hash(f"https://{peer}"), s) in ours:
                return "right wallet, signed for another of its sites"
    if copies > 1:
        return "same signature on several sites, none of them matching"
    if any(s.endswith(payout.ERC6492_SUFFIX) for s in sigs):
        return "smart wallet that isn't set up on the chain yet"
    contract = trouble = False
    for a, net in {(a, n) for a, n in wallets if a.startswith("0x")}:
        url = payout.SIGNATURE_RPCS().get(payout.network_id(net)) if net else None
        if url:
            try:
                contract |= payout._rpc("eth_getCode", [a, "latest"], url) not in (None, "0x", "0x0")
            except Exception:
                trouble = True
    size = "65 bytes" if any(len(s) == 65 for s in sigs) else f"{len(sigs[0])} bytes" if sigs else "not an 0x one"
    same = {recover_address(personal_hash(f"https://{host}"), s) for s in sigs if len(s) == 65} - {None}
    copied = "" if not same else ", signer has an address"
    return (f"signature {size}, " + ("wallet is a contract" if contract else "couldn't ask the chain" if trouble
                                     else "ordinary wallet") + copied)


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

    uses = Counter(p for _, ps in fields for p in set(ps))
    by_apex = {}
    for h in hosts:
        by_apex.setdefault(".".join(h.split(".")[-(psl.public_suffix(h)[0].count(".") + 2):]), []).append(h)
    status, signed, no_record, why_other = Counter(), [], 0, Counter()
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
        if kind == "other":
            apex = ".".join(host.split(".")[-(psl.public_suffix(host)[0].count(".") + 2):])
            same = [h for h, ps in fields if h != host and set(ps) & set(proofs)]
            why_other[explain(host, proofs, wallets, (by_apex[apex] + same)[:60], max(uses[p] for p in proofs))] += 1
        if kind == "signed":
            signed.append((host, found, rec))
    print("  different signatures among them:", len({p for _, ps in fields for p in ps if sitesig.looks_signed(p)}))
    print("  results:", dict(status.most_common()), f"; no board record: {no_record}")

    wallets = {a.lower() if a.startswith("0x") else a for _, f, _ in signed for a, _ in f}
    domains = {h if any(h.endswith("." + s) for s in payout.SHARED_SUFFIXES) else ".".join(
        h.split(".")[-(psl.public_suffix(h)[0].count(".") + 2):]) for h, _, _ in signed}
    for reason, n in why_other.most_common():
        print(f"    other: {n:>3}  {reason}")
    print("  sites with one matching wallet / more than one:", sum(len(f) == 1 for _, f, _ in signed),
          "/", sum(len(f) > 1 for _, f, _ in signed))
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
