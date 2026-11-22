# PR draft for x402-foundation/x402 (not submitted)

**Title:** spec: add `payout-proof` extension (prove `payTo` belongs to the seller's domain)

**Body:**

Adds `specs/extensions/payout-proof.md`, following the discussion in #4320.

**Problem.** Nothing in core x402 ties `accepts[].payTo` to whoever runs the endpoint. A compromised server,
deployment, proxy or catalog listing can quote an attacker's address, and the payment is final.

**What this adds.** An opt-in proof a seller publishes where an HTTP-only attacker can't reach it: a
`_x402-payto` DNS TXT record (or a well-known file for shared hosting), optionally signed by the payout wallet.
Clients check it before paying and get one of five outcomes (`verified`, `mismatch`, `malformed`, `absent`,
`unchecked`); only `mismatch` should stop a payment, and an absent proof is never a verdict against a seller.
The `PaymentRequired` advertisement is a hint only; no change to `PaymentPayload` or settlement.

**Review so far.** Iterated in public in #4320 and elsewhere: DNS precedence over the file, a caching policy
that keeps DNS off the hot path, named outcomes with signature status as a separate axis, and a hold on new
addresses so a registrar takeover is caught while honest rotations pass.

**Implementations.** x402-trust-guard (client hook), teppi-check 0.6.0+ (independent verifier), Settle Watch
(monitor and seller tooling). Three seller domains publish DNS proofs today (two signed, one covering ten services), and one more publishes
the well-known file across nine hosts; the live list is at settlewatch.com/proofs.html.

Happy to rename, trim, or restructure to fit how the maintainers want extensions shaped.
