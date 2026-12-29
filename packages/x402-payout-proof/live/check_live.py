"""The checker against live DNS: every seller on Settle Watch's public proof list, and one wallet nobody published.

Reads public records only and pays nothing. Run it with the package installed: python live/check_live.py"""

import json
import sys
import urllib.request

from x402_payout_proof import ProofChecker
from x402_payout_proof.agentcore import PayoutMismatch, payout_proof_policy
from x402_payout_proof.lookup import AGENT

LIST = "https://settlewatch.com/payouts.json"
STRANGER = "0x" + "d1" * 20
HOME = "https://api.settlewatch.com/v1/check"

with urllib.request.urlopen(urllib.request.Request(LIST, headers={"User-Agent": AGENT}), timeout=30) as r:
    listed = json.load(r)
checker = ProofChecker(timeout=10)
tally, odd, tied = {}, [], set()


def count(name):
    tally[name] = tally.get(name, 0) + 1


for host in listed["hosts"]:
    # 0x wallets only: the public list keeps every wallet in lower case, which other kinds can't be compared in.
    proofs = [p for p in host["proofs"] if p["source"] in ("dns", "site") and p["address"].startswith("0x")]
    if not proofs:
        continue
    source = "dns" if any(p["source"] == "dns" for p in proofs) else "site"
    for p in (p for p in proofs if p["source"] == source):
        got = checker.check(f"https://{host['host']}/", p["address"], p.get("network") or "eip155:8453")
        count(f"{source} listed wallet: {got['outcome']}")
        if got["outcome"] != "verified":
            odd.append((host["host"], source, "listed", got["outcome"], got.get("error", "")))
        if got["outcome"] == "verified" and checker.check(f"https://{host['host']}/", p["address"], "eip155:999999")["outcome"] == "absent":
            count(f"{source} listed wallet tied to one chain")
            tied.add((host["host"], source))
        if source == "dns" and got["outcome"] == "verified" and (p.get("signature") == "wallet") != (got["level"] == "dns_signed"):
            odd.append((host["host"], source, "signature", got["level"], p.get("signature")))
    got = checker.check(f"https://{host['host']}/", STRANGER, "eip155:8453")
    count(f"{source} stranger's wallet: {got['outcome']}")
    if got["outcome"] != "mismatch":
        odd.append((host["host"], source, "stranger", got["outcome"], got.get("error", "")))

print("Proof list from", listed["generated_at"])
for name in sorted(tally):
    print(f"  {tally[name]:3}  {name}")
for row in odd:
    print("  look at:", *row)

for host, source in sorted(tied):
    print("  tied to one chain:", host, source)

failed = []
if not tally.get("dns listed wallet: verified") or not tally.get("dns stranger's wallet: mismatch"):
    failed.append("no DNS proof was read")
if any(source == "dns" and what == "stranger" and outcome in ("verified", "absent") for _, source, what, outcome, _ in odd):
    failed.append("a stranger's wallet got past a DNS proof")

# The policy AgentCore would call, on Settle Watch's own 402.
own = next(p["address"] for h in listed["hosts"] if h["host"] == "api.settlewatch.com" for p in h["proofs"] if p["source"] == "dns")
policy = payout_proof_policy(HOME, checker=checker, require_proof=True)


def quote(wallet, network):
    return {"statusCode": 402, "headers": {}, "body": {"x402Version": 1, "accepts": [{"payTo": wallet, "network": network}]}}


for network in ("eip155:8453", "base", "EIP155:8453"):
    if policy(quote(own, network)) is not True:
        failed.append(f"own wallet refused on {network}")
    try:
        policy(quote(STRANGER, network))
        failed.append(f"swapped wallet allowed on {network}")
    except PayoutMismatch as e:
        print("  refused:", e)

for host in ("example.com", "cloudflare.com"):
    got = checker.check(f"https://{host}/", STRANGER, "base")
    print(f"  {host} (publishes nothing): {got['outcome']}")
    if got["outcome"] == "mismatch":
        failed.append(f"{host} has no proof and was refused")

print("FAILED: " + "; ".join(failed) if failed else "All good.")
sys.exit(bool(failed))
