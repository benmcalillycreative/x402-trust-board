# Settle Watch

Check an agent-payable API before your agent pays it.

[Settle Watch](https://settlewatch.com) is an independent monitor of APIs that AI agents pay per call over x402, MPP (Machine Payments Protocol) and L402. It probes every listing in Coinbase's x402 Bazaar, Circle's Agent Marketplace, the MPP directory and L402 indexes several times a day, without paying, and reads the payout proof each seller publishes. This plugin lets Claude ask it one question before a payment goes out: is this seller answering reliably, do its payment terms match its listing, and is the address it wants paid one the seller has proven is theirs?

## What's included

- **Settle Watch connector** (`https://api.settlewatch.com/mcp`): a hosted, read-only MCP server with two tools, `check_payment` and `check_listing`. No account and no sign-in.
- **check-before-paying** skill: before paying an x402, MPP or L402 endpoint, Claude checks it and acts on the verdict. On `avoid` it stops and shows you why; on `caution` it asks you first; on `unknown` it tells you the seller has no history; on `ok` it carries on in one line.
- **seller-listing-check** skill: for people who sell a paid API. Finds out why an endpoint isn't in Coinbase's Bazaar, with a fix for each problem, and explains how to publish a payout proof so agents can verify your wallet.

## Use it

In Claude Code, install it with:

```
/plugin install settle-watch --marketplace benmcalillycreative/x402-trust-board
```

On claude.ai and in Cowork, add it from the directory, then connect the Settle Watch connector from the plugin's Connectors tab (in Claude Code it connects on its own). Then:

- "Before you pay https://api.example.com/v1/data, check it with Settle Watch."
- "Is this x402 seller safe to pay? It's asking for 0x…"
- "Why isn't my endpoint showing in the Bazaar?" (give the URL)
- "How do I prove which wallet my API gets paid to?"

When Claude is about to pay a 402 on its own, the check-before-paying skill runs first.

A check never moves money and never pays the seller. It informs your decision about a payment you're about to make. Settle Watch can't see what a paid call delivers, and its data refreshes about every six hours, so treat a verdict as one input, not a guarantee. How grades and verdicts work: https://settlewatch.com/method.html

## Limits and the paid check

The connector's checks are free, up to 100 a day per session. The same verdict is also sold per call for $0.01 USDC on Base at `https://api.settlewatch.com/v1/check`, with a receipt signed by Settle Watch. The skill only uses the paid check if you ask for a signed record or run out of free checks, and only after telling you the cost, with a wallet you already use.

## Data

When Claude checks a payment, the plugin sends the URL about to be paid and, when known, the payment address from its 402 response to `api.settlewatch.com`. To answer, Settle Watch may read the seller's payout-proof DNS record through a public DNS-over-HTTPS resolver. For a seller check, the plugin sends the endpoint URL and HTTP method, and Settle Watch passes them to Coinbase's public x402 validator and looks the endpoint's payout address up in Coinbase's merchant list. Nothing else from your conversation is sent, and the plugin stores nothing on your machine.

Settle Watch keeps a daily count of checks per seller domain (no path, no payment address, nothing about who asked) and aggregate usage counts, and counts calls per network address or session for one day to enforce the free limit. Full details: https://settlewatch.com/privacy.html

## Support

ben@settlewatch.com · https://settlewatch.com

## License

MIT. See [LICENSE](LICENSE). The license covers the files in this plugin folder. The Settle Watch service and the rest of this repository are not covered by it.
