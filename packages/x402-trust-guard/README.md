# x402-trust-guard

Check an x402 seller before your agent pays it. One line on top of `@x402/fetch`. Free, no account.

Built on payout proofs: sellers publish their payout wallet in their own DNS (`_x402-payto`), so a hijacked
server can't send your agent's payment somewhere else. [What a payout proof is](https://settlewatch.com/x402-payout-proof.html).

```js
import { wrapFetchWithPayment, x402Client } from "@x402/fetch";
import { ExactEvmScheme } from "@x402/evm/exact/client";
import { withTrustGuard } from "x402-trust-guard";

const client = new x402Client().register("eip155:*", new ExactEvmScheme(account));
withTrustGuard(client);                       // ← the one line
const pay = wrapFetchWithPayment(fetch, client);

await pay("https://api.some-seller.com/v1/data"); // throws instead of paying if the seller looks unsafe
```

Before your client signs a payment, the guard reads the seller's own DNS record and its public file on
[Settle Watch](https://settlewatch.com/), decides on your side, and **stops the payment** when the answer is `avoid`:

- the endpoint switched to a different wallet, or asks to be paid at a burn address
- the payment request doesn't name a wallet at all
- the address isn't in the payout proof the seller published (a hijacked server can change where money goes; it can't change the seller's DNS)
- the seller's proof covers one network, say Base, and the payment is on another one your wallet can also sign for, say
  Polygon: that's how a hijacked server would get around the proof. `onUncovered: "allow"` turns this into `caution`. A
  proof for a different kind of chain (an EVM proof, a Solana payment) only adds a note

It also reads the seller's payout proof straight from DNS (`_x402-payto` TXT records), so an address swapped
on a compromised server is caught even between the board's refreshes, without asking anyone. The lookup is
cached by the record's TTL (at most 24 hours) and only repeated live when the quoted address isn't in the
cached set, so the normal path adds no DNS round trip. An address that isn't in the seller's DNS
proof is blocked. One that is, but is new to the seller's record (listed in the last 72 hours), is blocked too
by default: a domain takeover looks exactly like a wallet change at first, so new payout addresses wait out a
hold (`onNewPayout: "allow"` turns that into `caution`). Sellers who list a new address first and switch after
the hold never hit it. If DNS can't be reached, it never blocks
on that alone. [Cache policy](https://github.com/benmcalillycreative/x402-trust-board/blob/main/docs/payout-proof-spec.md#61-caching).
The result says what the DNS check found in the spec's terms: `dns_outcome` is `verified`, `mismatch`,
`malformed`, `absent` or `unchecked` (with `pay_to.uncovered` when the seller has a proof but not for this payment), with the proof's `dns_signature` (`valid`, `invalid`, `unverifiable`
or `none`) and `dns_issued` date when it's verified. Of the outcomes, only `mismatch` blocks; the
hold and an uncovered network, above, block separately.
[Outcomes](https://github.com/benmcalillycreative/x402-trust-board/blob/main/docs/payout-proof-spec.md#62-outcomes).

In paid mode, an endpoint whose 402 declares an ENS **payee-name** (the Identity working group's
[draft](https://github.com/x402-foundation/wg-identity/issues/36)) is checked too: an address or origin the
name doesn't list is `avoid`, a lapsed name is `caution`, and a read that fails changes nothing. The result
carries it as `payee_name`. Settle Watch checks both ways of proving a payout address; it doesn't pick one.

Price problems (asking well above the listing), flaky uptime, low grades and thin history come back as `caution`,
which you can choose to block too (`onCaution: "block"`).

The board checks every listing in Coinbase's x402 Bazaar, Circle's Agent Marketplace and the MPP directory about once a day,
without paying, and counts real payments on Base and Solana.

## Which site gets checked

The one your agent asked. A 402 says which site it's for, but the seller's server writes that, so a hijacked server
could swap the wallet and also name some other site that has no proof. **Versions before 0.20.0 went by the name in the
reply and could be fooled that way. Please update.**

On Node there's nothing to set up: Node announces each HTTP response, and the guard matches the payment to the address
the request went to, for `fetch`, axios and anything else built on `node:http`. Redirects are followed back to where they
started. If the reply names a different site, or the agent was redirected, a proof that rules the wallet out at any of
them stops the payment.

Cloudflare Workers, Deno, Bun and browsers don't announce responses, so wrap your fetch there:

```js
import { withTrustGuard, watchFetch } from "x402-trust-guard";
const pay = wrapFetchWithPayment(watchFetch(fetch), client);
```

Without that the guard warns once and falls back to the name in the reply. Each result says which it used: `site` is
`"asked"` or `"claimed"`. A request to your own proxy on localhost or a bare IP address also reads `"claimed"`.

## Cost

Nothing, by default.

- **`mode: "free"`** (default): reads the seller's DNS and the board's public seller files, and decides locally. Settle
  Watch sees a request for the seller's host name, not the full URL, the amount or your wallet. If the board can't be
  reached, the DNS check still runs and still blocks a wallet that isn't in the seller's proof.
- **`mode: "paid"`**: asks the check API, $0.01 per check, paid by your own client over x402. It adds a
  [signed receipt](#signed-receipts-paid-mode) for each check and the ENS payee-name check. Each endpoint is checked at
  most once a day (`cacheSeconds`), so an agent calling a seller 500 times a day pays one cent. Passing `onReceipt`
  without a `mode` picks this one.
- **`apiKey: "..."`** (platforms): wallets, facilitators and agent toolkits on a
  [Settle Watch platform pilot](https://settlewatch.com/platforms.html) get a key. Checks go to the check API
  with signed receipts, and nothing is paid per check. Keep the key in your server's secrets.

**Before 0.21.0 the default was `paid`.** If you relied on that, set `mode: "paid"`. If you pass `onReceipt`, nothing changes.

To check the wallet against the seller's DNS and nothing else, with no request to Settle Watch at all, use
`checkPayTo(url, payTo)` from `x402-trust-guard/payout-proof`.

## Options

```js
withTrustGuard(client, {
  mode: "free",          // "free" | "paid" (a cent a check, with a signed receipt)
  onCaution: "allow",    // "allow" | "block": works, but warnings / low grade / little history
  onUnknown: "allow",    // "allow" | "block": a seller the board has never seen
  onError: "allow",      // "allow" | "block": the check itself failed (network, board down)
  cacheSeconds: 86400,
  dnsProofs: true,       // read the seller's DNS payout proof live (cached by its TTL)
  onProofMismatch: "block", // "allow" only for sellers that quote a fresh address for every payment
  onUncovered: "block",  // the seller's proof covers other networks of this chain family, not the one being paid on
  onNewPayout: "block",  // a new address inside the 72-hour hold (see "Wallet changes" below)
  newPayoutAllowUsd: 0,  // inside the hold, let payments up to this many dollars through
  onNewPayoutReview: undefined, // inside the hold, ask a person about anything bigger
  refundTo: undefined,   // your wallet, for cross-chain payments (see "Cross-chain payments" below)
  onUnprovenDeposit: "block", // a cross-chain deposit address that couldn't be confirmed
  manifests: false,      // also check the seller's signed payout manifest (see below)
  // d.action is what the agent then did ("proceed", "block", "continue") and d.policy the setting that
  // decided it, like "onUnknown: allow", so a log never counts an unchecked payment as a checked one.
  // d.answer_sha256 is the hash of the answer acted on; on a paid answer it equals receipt.result_sha256,
  // so the agent's record joins to the board's signed verdict. It is null when the check itself failed.
  // d.answer_signed only means the answer carried a receipt, not that the receipt is valid: the guard
  // doesn't verify receipts while paying, so compare the two hashes (or run verifyReceipt) before relying on it.
  onResult: (r, d) => console.log(r.verdict, d.action, d.policy, r.url, r.reasons),
});
```

`checkFree(url, payTo?)` checks one URL yourself, for free, and returns the full result.

## Wallet changes: a waiting list

When a seller adds a new wallet to its DNS proof, the guard holds that address for 72 hours before paying it,
because a domain takeover looks exactly like a wallet change at first. Blocking every payment during the hold
is safe but blunt. Ishween Kaur's model is three lists, allowed, blocked and waiting: a seller that changed
something waits, small amounts still go through, and a person looks at anything bigger.

```js
withTrustGuard(client, {
  newPayoutAllowUsd: 0.10,                 // up to 10 cents goes through during the hold
  onNewPayoutReview: async ({ host, payTo, usd }) =>
    askOnCall(`${host} wants $${usd} paid to a new wallet ${payTo}. Allow?`),   // true allows; anything else blocks
  newPayoutReviewTimeoutMs: 120_000,       // no answer in two minutes blocks
});
```

It only applies when the hold is the one thing wrong: the address is in the seller's proof, just new, and the
endpoint has no other red flag. A switched or burn wallet, or an address the proof doesn't list, is blocked
whatever these options say. Only USDC on the networks x402 pays on has a dollar value here, so any other asset
goes to the reviewer (or is blocked without one). A payment let through is `caution`, so `onCaution: "block"`
still stops it, and the result says how it was decided in `hold_decision`: `small_amount`, `reviewed`,
`review_declined` or `blocked`. A seller that lists its new wallet first and switches after the hold never
reaches any of this.

## When you can't reach the client (AgentKit)

Some frameworks build the x402 client inside their own code. AgentKit's x402 action provider is one, and it's
gaining a `beforePayment` option for exactly this ([coinbase/agentkit#1577](https://github.com/coinbase/agentkit/pull/1577)).
`trustGuardHook()` is the same check as a bare hook you can hand to it:

```js
import { trustGuardHook } from "x402-trust-guard";

x402ActionProvider({ beforePayment: trustGuardHook() });          // once #1577 is merged
someX402Client.onBeforePaymentCreation(trustGuardHook());         // or any client you can reach
```

It runs in free mode by default. For paid mode, with a signed receipt per check, pass `client`: a separate
x402Client that pays the cent, so the check never counts against the agent's own limits.

### Cloudflare Agents (paid MCP tools)

`withX402Client` from `agents/x402` builds its x402 client internally, and a paid tool's 402 names the
tool (`x402://<tool>`), not the server. But `callTool` takes a confirmation callback per call, and you know
which server you're calling, so build the callback from the server URL in your own config:

```js
import { withX402Client } from "agents/x402";
import { trustGuardHook } from "x402-trust-guard";

const guard = trustGuardHook(); // one per process: it caches

// Approves the payment only if every option the server offers passes the guard for that server.
function guardedPayment(serverUrl, onBlocked = console.warn) {
  return async (accepts) => {
    for (const req of accepts) {
      const r = await guard({ requestUrl: serverUrl, paymentRequired: { resource: { url: serverUrl } }, selectedRequirements: req });
      if (r?.abort) { onBlocked(r.reason); return false; }
    }
    return true;
  };
}

const client = withX402Client(mcpClient, { account, network: "eip155:8453" });
await client.callTool(guardedPayment("https://mcp.example.com/mcp"), { name: "forecast", arguments: { city: "Tupelo" } });
```

A blocked payment comes back as the tool result `"User declined payment"`, with nothing signed. The callback
sees every option before the client picks one, which is why it checks them all. Most MCP servers aren't on
the board, so the check that matters here is the server's own DNS payout proof. `onUnknown: "block"` pays
only sellers the board knows, which also turns away a server whose proof checks out but isn't listed. Tested against `agents` 0.35 with a
`withX402` server: a payee in the server's proof is paid, one that isn't is declined before signing.

## Cross-chain payments (NEAR Intents)

With x402's NEAR Intents scheme the agent pays a new, single-use address every time, so it's never in the seller's
payout proof. The guard checks the wallet the seller is finally paid at instead, then asks NEAR Intents, which made
the address, whether it really pays that wallet and sends refunds back to you. It refuses if either is wrong, if
the address was already used, or if more than 5% would go to someone else as fees.

```js
withTrustGuard(client, { refundTo: "0xYourWallet" });   // the refund address you give for quotes
```

The label alone gets a seller nothing: a hacked server can name the real wallet and still ask for its own address,
so an address that can't be confirmed is blocked (`onUnprovenDeposit`). This follows the published spec; no x402
client library ships the scheme yet. `depositOf` and `checkDeposit` are exported for use on their own.

## When a payment is blocked

The x402 client turns a blocked payment into a plain `Error` (and `@x402/fetch` wraps it again), so
`instanceof PaymentBlocked` won't match what your code catches. `blockedBy(error)` gives back the guard's
result, with the verdict and reasons, or `null` if the error was something else:

```js
import { blockedBy } from "x402-trust-guard";

try {
  await pay(url);
} catch (e) {
  const blocked = blockedBy(e);
  if (blocked) console.log("not paid:", blocked.reasons.join(" "));
  else throw e;
}
```

## Rules your client enforces itself

None of these asks the board anything, so they work on sellers it has never seen.

### `expectPurchase`: pay only for what the agent meant to buy

The board knows the sellers it watches. For the rest, the strongest check is the one only your agent can
make: is this 402 asking for what the listing or the task said? `expectPurchase` holds every payment to
standing rules, and each purchase to what you tell it before you make it.

```js
import { withTrustGuard, expectPurchase } from "x402-trust-guard";

withTrustGuard(client);
const expect = expectPurchase(client, {
  networks: ["eip155:8453"],      // where this agent pays (USDC there is the default asset)
  maxAmount: "50000",             // never more than $0.05 a payment (USDC has 6 decimals)
});

expect.next({ url, maxAmount: listing.amount, payTo: listing.payTo });   // before each purchase
await pay(url);

expect.next({ url, maxAmount: "20000", budget: "100000" });   // a task of several paid calls: 2 cents each, 10 in all
```

Standing rules, on every payment: the network and asset are ones you pay with, payTo isn't a burn address
or on the US Treasury's OFAC sanctions list,
the amount is under the ceiling, the authorization doesn't stay valid for more than ten minutes
(`maxTimeoutSeconds`; Circle Gateway batched offers, named `GatewayWalletBatched` and signed against Circle's
GatewayWallet contract, get the week their scheme requires plus an hour; nothing a seller declares, such as
`minValiditySeconds`, widens it further; turn it off with `gatewayBatched: false`), and the quote is for an https URL. After `next()`, also: the 402 is for the host you
asked (a redirect to a look-alike, or a "free" link that lands on another seller, is refused), the amount
is no more than you expected, payTo is the listed one when you know it, and everything signed since
`next()` stays within its `budget` (forty 2-cent pages pass a per-call check one at a time; the budget
stops the sixth on a 10-cent task). A signed payment counts as spent whatever the seller answers. When a seller offers several
options, the first one that passes is chosen instead of the seller's first choice. Fields you leave out of
`next()` aren't checked; `clear()` goes back to the standing rules.

The sanctions list is OFAC's "Digital Currency Address" entries for EVM chains, bundled with each release
(`SANCTIONS_AS_OF` gives its date). It only changes when you update the package, so for screening that
must be current pass your own: `sanctioned: myAddressSet` or `sanctioned: (addr) => myScreen(addr)`.

### Two rules from the 6 attacks talk

Both come from Ishween Kaur's talk [6 Attacks on x402 Payments](https://sessionize.com/s/ishween-kaur/your-agent-just-paid-for-nothing-6-attacks-on-x402/188990).

![Where each of the six attacks enters an x402 payment: malicious discovery on the first request, price manipulation on the 402, one payment with many outcomes and right payment with the wrong item on the signed retry, free shopping during verify and settle, and prompt injection on the delivered resource. A buyer check sits before signing and a seller check before delivering.](https://raw.githubusercontent.com/benmcalillycreative/x402-trust-board/main/packages/x402-trust-guard/docs/six-attacks.png)

*Diagram after Ishween Kaur's, from [Your Agent Paid. That Does Not Mean It Should Have.](https://dev.to/dailycontext/your-agent-paid-that-does-not-mean-it-should-have-2dnd), used with her permission.*

| Attack | Who can stop it | What this package does |
|---|---|---|
| Malicious discovery | Buyer | Flags sellers that copy an established seller's name or domain (`caution`), and checks the payout address against the seller's own DNS proof |
| Price manipulation | Buyer | `expectPurchase` refuses a price, payee, network or host the agent didn't plan for; the board flags endpoints that ask more than they list |
| One payment, many outcomes | Both | Buyer side: `reusePaymentOnRetry` resends the signed payment instead of signing a second. Seller side: accept each payment once |
| Right payment, wrong item | Seller | Bind each payment to one item on the seller's server |
| Free shopping | Seller | Settle before delivering. The board flags listings that are paid but answer for free |
| Prompt injection | Buyer | `limitPayments` caps purchases per turn; `expectPurchase` keeps to the plan; the board flags listings that give agents instructions |

```js
import { withTrustGuard, limitPayments, reusePaymentOnRetry } from "x402-trust-guard";

withTrustGuard(client);
reusePaymentOnRetry(client);
const limit = limitPayments(client, { perTurn: 1 });   // register after withTrustGuard

limit.newTurn();            // when the agent starts its next task
await limit.turn(() => runAgentStep());   // or wrap one step
```

- **`limitPayments`: one purchase per turn.** A seller's reply can try to talk the agent into paying again
  ("the full version is at /premium"). Filters on the reply catch some of these, not all. A hard limit
  refuses the second payment even when the model decides to make it. A payment that was sent keeps its slot
  even if the seller answers "refused, pay again": the seller still holds a signature it can settle, and
  that answer is how a seller collects twice (`returnSlotOnRefusal: true` restores the pre-0.8 behaviour).
  The guard's own one-cent check never counts.
- **`reusePaymentOnRetry`: a retry can't charge twice.** Until a receipt says a payment settled, a retry
  of the same purchase resends the payment already signed for it instead of signing a new one: after a
  timeout, a dropped connection, a fresh 402 or a failed settlement. Its nonce can settle only once. A
  payment refused again after a resend is one the seller won't take, so the purchase after that is
  signed fresh.

**`limitSpending`: a daily limit that remembers what's still out.** A signed payment works like a hold on a
card: the money is spoken for until it's charged or the hold runs out. Most x402 signatures last minutes, but a
Circle Gateway one lasts a week, and a limit that forgets it at midnight lets an agent sign a full day's budget
every day.

```js
import { limitSpending } from "x402-trust-guard";

const budget = limitSpending(client, {
  max: "5000000",                       // $5 in USDC base units, over a rolling 24 hours
  state: load(),                        // holds outlast the process, so save them
  onChange: (state) => save(state),
});                                     // register it last
budget.held; budget.spent; budget.remaining;
```

A payment counts from the moment it's signed. A receipt saying it settled turns the hold into ordinary spend;
with no receipt it stays held for as long as it can be collected. Receipts come from the seller, so
`trustReceipts: false` keeps every hold until its signature expires. It counts USDC on Base by default and
refuses other assets; pass `assets` for more. (Suggested by PayAgentic.)

Two x402 payment types don't sign for the exact price, and the limit handles each:

- **A signed maximum (`upto`)** counts in full. To free the part the seller didn't take, give the limit a node to
  ask: `rpc: { "eip155:8453": "https://your-node" }`. It checks that this signature was used up and how much moved
  in that block. The seller's own figure frees nothing, and if the node can't confirm, the maximum stays counted.
- **A running total (`batch-settlement`)** counts by how much each voucher raises what the seller may claim.
  Vouchers never expire, so one that got no receipt stays held until a later one on that channel is accepted, or
  until you close the channel, have the money back, and call `budget.release(channelId)`. With
  `trustReceipts: false` that's the only way a voucher's hold ends.

The first running-total payment also moves a deposit, several times the price, into the channel. What isn't claimed
can be withdrawn, so it doesn't count as spending, but `maxDeposit` (default: `max`) refuses one that's too big.
Save the state if you use these: it remembers what was already signed for on each channel.

For a cap on each payment's size, use the x402 client's own `spendControls` (`$1` per payment by default).

## Payout proofs on their own (for any client, wallet or checker)

Building your own checker, wallet policy or facilitator? Use just the payout-proof check, with no Settle Watch
service involved and no dependencies. It reads the seller's `_x402-payto` DNS records over DNS-over-HTTPS and
says whether the payTo a 402 quotes is one the seller has proven.

```js
import { checkPayTo } from "x402-trust-guard/payout-proof";

const r = await checkPayTo(url, quote.payTo, { network: quote.network });
if (r.outcome === "mismatch") throw new Error("payTo isn't in the seller's payout proof");
```

| `outcome` | Meaning | What to do |
|---|---|---|
| `verified` | The address is in the seller's proof (`level`: `dns` or `dns_signed`) | Pay under your normal rules |
| `absent` | The seller publishes no proof (most don't yet) | Absence proves nothing: use your normal rules |
| `mismatch` | The seller publishes proofs and this address isn't in them | Don't pay without a person's OK |
| `forwarded` | On the seller's signed forwarded list (a relay paying a publisher) | Pay under your normal rules |
| `malformed` | The seller's records are broken | Treat as unproven |
| `unchecked` | The lookup failed | Decide in advance: block, or pay small amounts only |

Every result also reports `dnssec` (`validated`, `insecure` or `unknown`). It changes no outcome: a `dns`-level
`verified` rests on the DNS-over-HTTPS resolver that answered. If you need cryptographic evidence that the seller
vouched for the address, require `level: "dns_signed"` (the payout wallet signed the record) or pass your own
`verify`. Signed records are checked with viem when it's installed. The lower-level pieces (`decide`, `parseRecord`, `ProofCache`) are exported too, and the
shared test vectors in [docs/payout-proof-vectors.json](https://github.com/benmcalillycreative/x402-trust-board/blob/main/docs/payout-proof-vectors.json)
let you check your own implementation. What a payout proof is: [settlewatch.com/x402-payout-proof](https://settlewatch.com/x402-payout-proof.html).

## Signed payout manifests (rollback protection)

A DNS payout proof stays valid after a seller retires an address, so someone who can write the record can
put an old one back. The signed manifest profile ([x402-foundation/x402#4564](https://github.com/x402-foundation/x402/issues/4564))
closes that gap with a sequence number: a manifest older than one the client has already seen is refused.

```js
withTrustGuard(client, { manifests: true });
```

The guard reads `/.well-known/x402-payto-manifest.json` and the key record at its `kid`, and blocks only two
results: `refused-rollback` (older than a floor) and `excluded` (a complete manifest that doesn't list the
address). Everything it can't check falls back to the rest of the guard, and a key record it can't verify never counts
against the address. `binding` combines the manifest with the seller's plain DNS payout proof: a DNS mismatch is never
lifted (over a manifest that verified, the outcome is `binding-mismatch`), only a refusal or an exclusion adds one,
and anything the manifest can't settle passes the DNS result through.
Each result reports two fields,
`binding` and `rollback`, and a first-time ("cold") client whose only floor is DNS gets
`not-checked-cold-floor`, never `verified`. The highest sequence seen is keyed by the origin of the fetched URL
and kept in memory, so a restarted process is a cold client. Pass `manifestState` (a Map-like store you persist,
scoped to the account that signs payments and shared by every replica that signs for it) to keep the floor across
restarts, or `pinnedFloors` for origins whose sequence you know already. Nothing lowers or clears it.
A client that holds a floor but can't check this manifest's key record or signature (no valid key record, or
`refused-signature`) reports `rollback: refused` with `rollback_reason: floor-unverifiable`, and a stored floor
that isn't an integer in 0..2^53−1 reports `floor-unreadable`; neither changes `outcome` or `binding`, so neither
counts against the address.

Ed25519 manifests work out of the box. ML-DSA-65 needs `@noble/post-quantum` installed; without it they read
`not-checked`, never refused. `verifyManifest` is exported for checking a manifest you already have. It passes
all 91 shared vectors of [johnInarti/x402-payto-manifest-vectors](https://github.com/johnInarti/x402-payto-manifest-vectors)
v1.5.0, and each of the suite's twelve sabotages
(`node test/sabotage.mjs`) fails exactly the cases it fails in the reference verifiers.

## Signed receipts (paid mode)

Each paid answer carries a `receipt` signed by Settle Watch (Ed25519): what was checked (the URL, the payout
address, and the quote's amount, network and asset), when, the verdict, a hash of the whole answer and the
wallet that paid. Keep it as proof that your agent checked this payment before making it. Because it names the
quote, it can't be reused to vouch for a different amount or chain to the same address. The guard sends the
quote it's about to pay and refuses an answer whose receipt names anything else. The free tool and free mode
don't include one.

```js
import { withTrustGuard, verifyReceipt } from "x402-trust-guard";

withTrustGuard(client, { mode: "paid", onReceipt: (receipt) => auditLog.write(receipt) });

// Pin the key before your first payment: save the public keys document once
// (https://api.settlewatch.com/.well-known/settlewatch-keys.json), check it out of band, and keep it.
const keys = JSON.parse(await readFile("settlewatch-keys.json", "utf8"));

// Later, anyone can check a receipt against it, and that it's about the payment in question:
const { valid, reason, retired } = await verifyReceipt(answer, { keys, expect: { url, payTo, amount, network, asset } });
```

A receipt carries a key id, never a key, so a verifier only ever uses keys it already holds. Pin by saving
the document itself, as above, never by copying a key or key id by hand: a typo makes every honest receipt read
invalid, which looks the same as a forged one. Without `keys`,
`verifyReceipt` fetches the published document at verification time, which trusts whatever that URL serves
then. A receipt stays valid as a record however old it is; if you use one as a gate before paying, bound it
with `maxAgeSeconds` (for example 600), so a verdict from last month can't stand in for today's. `retired` is true for a receipt signed by a key Settle Watch has since retired; it was valid when issued,
and old receipts keep verifying.

What each verdict is based on, and what a pre-payment check can't promise (it never pays, so it can't test delivery):
[method and limits](https://settlewatch.com/method.html).

## Also available

- **HTTP:** `GET https://api.settlewatch.com/v1/check?url=…&payTo=…` ($0.01, x402); add `&amount=…&network=…&asset=…`
  from the same 402 to have the receipt name them
- **MCP:** add `https://api.settlewatch.com/mcp` as a remote MCP server; tool `check_payment`, 100 free checks a day
- **Sellers:** prove your payout address with a DNS record and a signature: [how](https://settlewatch.com/verify.html)

MIT licensed.
