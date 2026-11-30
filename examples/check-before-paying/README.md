# Check the seller before paying

An x402 client that asks [Settle Watch](https://settlewatch.com) about a seller before it signs a payment.
It's the standard `@x402/fetch` client plus three lines from
[x402-trust-guard](https://www.npmjs.com/package/x402-trust-guard).

```bash
npm install
npx tsx index.ts check https://some-seller.com/api/data   # free, no wallet needed
EVM_PRIVATE_KEY=0x... npx tsx index.ts pay https://some-seller.com/api/data
```

`check` asks the seller for its price without paying, then looks up the endpoint and the address it wants paid:

```
AVOID  https://seller.example/hijacked
  - The address you're about to pay isn't in the payout proof this seller published.
  pays 0xdddd…dddd
```

`pay` pays only if the check passes. The lines that matter:

```ts
withTrustGuard(client, { mode: "free" });             // refuses "avoid" sellers before signing
reusePaymentOnRetry(client);                           // a timed-out retry can't charge twice
const limit = limitPayments(client, { perTurn: 1 });   // one purchase per agent turn
```

## What gets refused

A payment is refused when the endpoint has switched to a different wallet, when it asks to be paid at a burn address,
or when the address isn't in the payout proof the seller published in DNS. That last one catches a hijacked server:
an attacker can change where the server says to send money, but not the seller's DNS. Overcharges, flaky uptime and
thin history come back as `caution`. They're allowed by default; set `onCaution: "block"` to refuse them too.

`mode: "free"` reads the board's public files and decides locally. `mode: "paid"` asks the check API instead
(one cent, at most once a day per endpoint) and returns a signed receipt you can keep as proof the payee was checked.

## Test

`npm test` runs the example against a fake seller and a fake board: no network, no wallet, no money. A good seller
gets paid; one asking to be paid somewhere its proof doesn't list is refused.
