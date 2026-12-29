"""Check that the wallet in a 402 belongs to the site your agent asked, before it pays.

    from x402_payout_proof import ProofChecker, refusal
    why = refusal(ProofChecker().check("https://api.example.com/data", "0x...", "eip155:8453"))
    if why: ...  # don't pay

The rules are docs/payout-proof-spec.md in
https://github.com/benmcalillycreative/x402-trust-board."""

from .core import decide, dns_names, host_of, refusal
from .lookup import ProofChecker

__version__ = "0.1.0"
__all__ = ["ProofChecker", "decide", "dns_names", "host_of", "refusal"]
