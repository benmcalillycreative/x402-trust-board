# PR draft for x402-foundation/x402

**Title:** spec: add `payout-proof` extension (prove `payTo` belongs to the seller's domain)

**Body:**

Adds `specs/extensions/payout-proof.md`, following the discussion in #4320.

**Problem.** Nothing in core x402 ties `accepts[].payTo` to whoever runs the endpoint. A compromised server,
deployment, proxy or catalog listing can quote an attacker's address, and the payment is final.

**What this adds.** An opt-in proof a seller publishes where an HTTP-only attacker can't reach it: a
`_x402-payto` DNS TXT record (or a well-known file for shared hosting), optionally signed by the payout wallet.
Clients check it before paying and get one of five outcomes (`verified`, `mismatch`, `malformed`, `absent`,
`unchecked`); only `mismatch` should stop a payment, and an absent proof is never a verdict against a seller.
It adds no wire fields: clients work from the resource URL and DNS alone, with no change to payloads or settlement.

**Review so far.** Iterated in public in #4320 and elsewhere: DNS precedence over the file, a caching policy
that keeps DNS off the hot path, named outcomes with signature status as a separate axis, a hold on new
addresses so a registrar takeover is caught while honest rotations pass, CNAME delegation for sellers whose
zone someone else runs, and no downgrade for a proof's age. A rollback profile (a signed manifest with a
sequence floor) is proposed separately in the issue and noted under security considerations.

**Implementations.** x402-trust-guard (client hook), teppi-check 0.6.0+ (independent verifier), Settle Watch
(monitor and seller tooling). Four seller domains publish wallet-signed DNS proofs today, covering 13 services, and
five more publish the well-known file, covering 19 more; the live list is at settlewatch.com/proofs.html.

Happy to rename, trim, or restructure to fit how the maintainers want extensions shaped.
