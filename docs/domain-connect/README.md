# One-click payout proofs (Domain Connect)

Domain Connect is the standard that lets a service set up DNS records on a customer's domain in one click:
the customer is sent to their own DNS provider, sees exactly which record will be added, and approves it.
Cloudflare supports it, so a seller whose DNS is on Cloudflare could publish their payout proof from
settlewatch.com/verify without touching DNS settings by hand.

The three templates here produce exactly the records the spec defines (all checked against the board's parser).
Submitted as Domain-Connect/Templates#4256.

| Template | Record at `_x402-payto.<domain>` |
| --- | --- |
| `settlewatch.com.payoutproof.json` | `v=x402payto1; a=<address>` |
| `settlewatch.com.payoutproof-network.json` | `v=x402payto1; a=<address>; c=<network>` |
| `settlewatch.com.payoutproof-signed.json` | `v=x402payto1; a=<address>; d=<issued>; s=<signature>` |

Applying one twice (say a Base wallet and a Solana wallet) adds two records; Cloudflare treats TXT records
as conflicting only when their content is identical. The signed template takes the signature the seller makes
in their wallet on settlewatch.com/verify, so the strongest level is one click too.

## Steps (Cloudflare's documented process)

1. Fork github.com/Domain-Connect/Templates, add both files, and run the Domain Connect linter with its
   `-cloudflare` option.
2. Open a pull request to that repository and wait for review and merge.
3. Make a signing key. Cloudflare only supports the synchronous flow and requires signed requests: the
   public key goes in TXT records on settlewatch.com (`syncPubKeyDomain`), the private key in the Worker as
   a secret, and the Worker signs each apply link (the signature is the last query parameter).
4. Email domain-connect@cloudflare.com with: links to the templates on GitHub, the names of the TXT records
   holding the public key, the logo (settlewatch.com/seal.svg), the default proxy status (not applicable:
   TXT only) and optionally a Cloudflare account ID for testing.
5. On settlewatch.com/verify: look up `_domainconnect.<domain>` to see whether the seller's DNS provider
   supports Domain Connect; if it does, show "Publish with one click", which sends them to their provider
   with a signed link for the template and their address.

Cloudflare polls template updates several times a day. Other DNS providers that support Domain Connect
have their own onboarding; the same templates work for them.

Source: developers.cloudflare.com/dns/reference/domain-connect/
