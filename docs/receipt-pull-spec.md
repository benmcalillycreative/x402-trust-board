# x402 Receipt Pull (draft)

**Status:** draft for discussion · **Version:** `x402receipt1` · **Companion to:** [x402 Payout Proofs](payout-proof-spec.md)

**Authors:** Ben McAlilly (Settle Watch), Paul Spread (AgentBadge)

## 1. Problem

A buyer pays, the seller settles, and then the response never arrives. The `PAYMENT-RESPONSE` header dies in
transit, the connection drops, or the seller's process crashes between settlement and writing anything. The
buyer's money has moved and its authorization nonce is spent, but it holds nothing that proves the payment or
gets it what it paid for.

The obvious recovery is the wrong one. Re-sending the paid request, with the old payment or a new one, is
exactly what can trigger a second delivery or a second charge. The buyer may not even have the settlement
transaction hash, because on facilitator-settled schemes the facilitator submitted it.

Sellers who hit this build their own recovery route (`/api/v1/payments/:id/receipt`, a support inbox, manual
reconciliation against the chain), and no two match. This draft defines one: a side-effect-free lookup that a
buyer can call any time after paying, keyed on what the buyer always has, and safe against replay.

It needs no change to x402 itself and no new transaction.

## 2. Terms

- **Payer**: the address that signed the payment authorization.
- **Authorization nonce**: the nonce the payer signed. For the `exact` scheme on EVM chains this is the
  EIP-3009 `nonce` (32 bytes).
- **Settlement transaction**: the on-chain transaction that moved the funds. The payer may or may not know it.
- **Pull**: a request to the seller's receipt endpoint for one payment.
- **Receipt**: the seller's record of one payment and what it delivered for it.

The key words MUST, SHOULD and MAY are used as in RFC 2119.

## 3. Discovery

A seller that supports receipt pulls MUST serve them at `/.well-known/x402-receipt` on the origin of the paid
resource, and SHOULD advertise it on every `402` and every paid response:

```
Link: </.well-known/x402-receipt>; rel="x402-receipt"
```

A seller MAY point the `Link` at another path on the same origin. A buyer MUST NOT follow a receipt link to a
different origin than the resource it paid.

**Why a well-known endpoint and not a header-level pull.** Retrying the original request with a "just send my
receipt" header looks simpler, but a retry-shaped request is exactly what can cause a second delivery, and it
needs the buyer's original request context, which may be gone. A plain `GET` to a separate endpoint has no
side effects and works any time, from any process.

## 4. The lookup key

A pull identifies one payment by **(network, payer, nonce)**, with the settlement transaction hash optional.

The buyer always has its own address and the nonce it signed, even when the response died and the facilitator
holds the hash. The nonce is enough to check the chain directly: for EIP-3009 tokens (USDC among them),
`authorizationState(payer, nonce)` says whether that nonce is spent.

**Spent is not the same as paid.** `authorizationState` also returns `true` after the payer calls
`cancelAuthorization`, and it doesn't say who was paid or how much. So `true` alone MUST NOT be read as a payment
to this seller. A nonce that is `true` is read from the token contract's logs for that `(authorizer, nonce)`:

- **`AuthorizationUsed`:** money moved. It is this payment only if the `Transfer` made by that authorization, in the
  same transaction, goes from the payer to the seller's `payTo` for the expected amount. Otherwise the payer spent
  the nonce somewhere else.
- **`AuthorizationCanceled`:** no money moved, and this authorization can never settle.

In this document a nonce is **paid** when the first case holds with a matching transfer, and **cancelled** in the
second. A reader that can't get the logs doesn't know which one it is, and treats the answer as unknown.

Both are read at a block with the confirmation depth the reader's own policy requires. A reorg can drop a
cancellation, and the first authorization can then settle after all, until its `validBefore`.

### 4.1 Normalization per scheme

| Scheme | `payer` | `nonce` | `tx` |
|---|---|---|---|
| `exact`, EVM (EIP-3009) | authorization `from`, lowercase 0x hex | authorization `nonce`, 0x + 64 lowercase hex | optional, 0x + 64 lowercase hex |
| `exact`, Solana | the buyer's signing address, base58 | the buyer's own transaction signature, base58 (see below) | optional |
| Buyer-settled schemes (the buyer submits the transaction itself) | sending address | the transaction hash | same as `nonce` |

**The Solana nonce.** The transaction ID on Solana is the fee payer's signature, which the buyer may never
see when a facilitator pays the fee. But a transaction the buyer signed always carries the buyer's own
signature too, and that signature is a unique 64-byte value both sides already hold: the buyer knows it
before broadcast, the seller sees it once the transaction lands. So the nonce is the buyer's own signature.

The used-on-chain check is a scan of the buyer's address, not a single lookup. Transactions the buyer signed
index under the buyer's address, but `getSignaturesForAddress` returns only each transaction's first
signature (its ID, the fee payer's), so the seller fetches each candidate with `getTransaction` and matches the
nonce against its full signature list. A match proves `used`. It is a payment to this seller only if that
transaction succeeded and transferred the expected amount to the seller's `payTo`. The scan SHOULD be bounded by time, from shortly
before the payment to the blockhash expiry below, so a busy address isn't walked without end.

A miss proves `unused` only once the transaction can no longer land. A Solana transaction is valid only while
its recent blockhash is (about 150 slots, roughly a minute). Until that blockhash has expired, a seller with no
match answers `pending`; once it has expired and a scan covering the window finds no match, the nonce can never
be used and `not_found` is safe. The seller reads the blockhash from the payment payload it verified. If it
kept no record of the payload, it answers `pending` until at least two minutes after the first pull for that
nonce: the buyer signed before it pulled, so by then any blockhash it used has expired. A transaction built on
a durable nonce has no such expiry; it stays valid until the nonce account advances, so the seller answers
`pending` until it sees that advance.

`network` is the CAIP-2 identifier from the payment requirements (`eip155:8453`, `solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp`).

Sellers SHOULD key their own payment records the same way, with the settlement transaction as the deduplication
anchor: two payments can share a request ID, never a transaction. The same transaction under two usage records
is a replay and SHOULD be flagged.

## 5. Request

```
GET /.well-known/x402-receipt?network=eip155:8453&payer=0x…&nonce=0x…[&tx=0x…]
X402-Receipt-Auth: <base64url JSON>
```

`X402-Receipt-Auth` carries the payer's signature over the query plus a freshness window (section 6):

```json
{ "issuedAt": 1764480000, "expiresAt": 1764480300, "challenge": null, "signature": "0x…" }
```

Receipts can reveal what a payer bought, so a seller MUST NOT answer a pull without a valid signature from the
payer named in it. A seller MAY answer `401` with a hint, but MUST NOT confirm or deny that a payment exists.

## 6. Signature and freshness

A signature proves who is asking, not when. Without a freshness bound, anyone who sees one signed pull (in a log, a
proxy, a shared trace) can replay it forever. So the signed message binds the full query to a short time window.

### 6.1 Signed message (EIP-712)

```
domain: { name: "x402 receipt pull", version: "1", chainId: <chain id of network> }

ReceiptPull(
  string  origin,      // "https://api.example.com"
  string  network,     // CAIP-2
  address payer,
  bytes32 nonce,
  bytes32 tx,          // 0x00…00 when absent
  uint64  issuedAt,    // unix seconds
  uint64  expiresAt,   // unix seconds
  bytes32 challenge    // 0x00…00 unless the seller issued one (6.3)
)
```

EIP-712 is preferred so a wallet can show the user each field before signing. A seller MAY also accept EIP-191
`personal_sign` over the canonical JSON of the same fields (keys sorted, no whitespace) for signers without
typed-data support.

### 6.2 Seller checks

The seller MUST reject a pull when any of these fail:

1. `origin` is its own origin, and `network`, `payer`, `nonce` and `tx` match the query exactly.
2. `expiresAt - issuedAt` is at most 300 seconds, `expiresAt` has not passed, and `issuedAt` is no more than 60
   seconds in the future (clock skew).
3. The signature is from `payer`: recovered for an EOA, **ERC-1271** `isValidSignature` for a deployed contract
   wallet, and **ERC-6492** for a smart wallet that isn't deployed yet. Many agent wallets are smart contract
   accounts, so a verifier that only recovers EOA signatures will wrongly refuse them.
4. The signature has not been seen before. The seller keeps a cache of signature hashes until their
   `expiresAt`, so a captured pull can't be replayed even inside its window.

### 6.3 Strict one-time pulls (optional)

A seller that wants each pull to be single-use answers an unsigned (or challenge-less) pull with:

```
401 Unauthorized
X402-Receipt-Challenge: 0x<32 random bytes>; max-age=60
```

The buyer signs again with that `challenge`. The seller accepts each challenge once.

## 7. Response

`200` with JSON. Every answer carries one of four verdicts:

| `verdict` | Meaning | What the buyer does |
|---|---|---|
| `delivered` | Settled, and the seller has a record of delivering. | Keep the receipt. Fetch the content again through `redelivery` if offered. |
| `pending` | Verified but not yet settled, the window in a two-phase settle. | Wait for `Retry-After` and pull again. **Don't pay again.** |
| `credited` | Settled, but no delivery was recorded (the process died, or settlement succeeded after the handler failed). The seller makes the buyer whole. | Use the `credit`: a refund transaction, or a balance or one-time token for the same resource. |
| `not_found` | No record, and the chain shows no payment to this seller for the nonce: it is **unused**, or it was cancelled, or it paid somebody else (section 4). Nothing was settled here. | If the nonce is unused, it's safe to retry the purchase, ideally re-sending the same signed authorization so it can settle at most once. |

```json
{
  "version": "x402receipt1",
  "verdict": "delivered",
  "network": "eip155:8453",
  "payer": "0x…",
  "nonce": "0x…",
  "tx": "0x…",
  "resource": "https://api.example.com/v1/report",
  "amount": "10000",
  "asset": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
  "settledAt": "2026-11-30T03:12:09Z",
  "paymentResponse": "<the original PAYMENT-RESPONSE value, if kept>",
  "redelivery": { "url": "https://api.example.com/v1/report", "token": "…", "expiresAt": "…" },
  "credit": null
}
```

`redelivery` and `credit` are optional and seller-defined. A seller that also implements the x402 Offer and
Receipt extension SHOULD include its signed receipt.

**The `credit` object**, when present, has this shape:

```json
{
  "kind": "refund_tx",
  "amount": "10000",
  "asset": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
  "tx": "0x…",
  "status": "final"
}
```

- `kind` is one of `refund_tx`, `balance` or `token`, and says how the buyer is made whole: `refund_tx` is a
  separate transaction back to the payer, `balance` is credit on the seller's books, `token` is a one-time
  bearer for the same resource.
- `amount` and `asset` use the same atomic-unit scale as the response `amount`/`asset`.
- `status` is `pending` or `final`; absent means `final`. `pending` means the credit exists but its detail
  isn't final yet, for example while the seller is still confirming which transaction settled the payment or
  the refund transaction hasn't landed. A `credited` verdict with a pending credit is a valid answer; the
  buyer polls again instead of assuming the credit failed.
- `tx` carries the refund transaction hash. It MUST be present when `kind` is `refund_tx` and `status` is
  `final`; while `pending` it MAY be present (sent, not yet confirmed) or absent (not yet sent).
- `token` carries the one-time bearer and MUST be present when `kind` is `token` and `status` is `final`.
- `expiresAt` SHOULD be set for `balance` and `token` credits.

**The rule that makes `not_found` trustworthy.** Before answering `not_found`, a seller MUST check the chain for
the nonce (`authorizationState` on EIP-3009 tokens, or the transaction for schemes keyed on it). If the chain
says the nonce was paid (section 4) but the seller has no record, which is the crashed-after-settle case, the
answer is never `not_found`. The seller records the payment and answers `delivered` (if it can still serve) or
`credited`. A nonce that was cancelled, or that paid somebody else, is not a payment to this seller: the answer is
`not_found`, and the seller MUST NOT serve or credit it. Without this check, a buyer could cancel an authorization,
or spend it elsewhere, and pull a credit for money that never arrived. If the seller can't read the logs, the
answer is `pending`.
Where the chain can't show a nonce is unused yet (on Solana, before the transaction's blockhash expires; see
section 4.1), the answer is `pending`, never `not_found`.

Errors: `400` for a malformed query, `401` for a missing, expired, replayed or wrong signature (or a required
challenge), `429` when rate-limited. None of these say whether the payment exists.

## 8. Seller behavior around settlement

These aren't required to serve pulls, but they keep the number of pulls low:

- Write the payment record (payer, nonce, and the transaction once known) before or atomically with
  settlement, and stamp `PAYMENT-RESPONSE` before the resource handler runs, so a crash downstream can't
  lose it.
- After settlement, always serve the resource. If accounting fails, log a reconciliation record instead of
  failing the delivery.
- If settlement fails after a valid verify, answer `503` (retry), never `402` (pay again). The pull is the
  retry path.

## 9. Buyer behavior after a lost response

1. Don't re-send the paid request with a **new** payment.
2. Pull the receipt. On `pending`, wait and pull again. On `delivered` or `credited`, you're done.
3. Only on `not_found`, retry the purchase, re-sending the **same** signed authorization if the client kept it
   (it can settle at most once). The `x402-trust-guard` npm package does this with `reusePaymentOnRetry`.

Steps 1 to 3 assume the buyer still knows the nonce it signed. Section 9.1 is for the harder case: the buyer's
process died after signing, and the signed authorization and its nonce went with it.

### 9.1 Recovery after the buyer itself crashes (EIP-3009)

A buyer that picks its nonce at random can lose it. If the process dies between signing and recording the
payment, the journal knows what it meant to buy but not which nonce it signed, so it can't ask the chain or the
seller whether the payment happened. Guessing wrong is expensive: assuming "not paid" and buying again with a
fresh nonce is the double charge this draft exists to prevent.

A buyer that wants to recover from its own crashes SHOULD derive the nonce from the purchase instead, so it can
compute the same nonce again from its journal.

**The purchase id.** Before signing, the buyer gives the purchase a canonical **purchase id** and records it
durably. One purchase id names one intended purchase: every attempt at that purchase, including retries after a
crash, uses the same id. A new purchase of the same resource, even an identical one, gets a new id. This is what
keeps repeat purchases from colliding: two real purchases never share an id, so they never share a nonce, and
the second can't be mistaken for a retry of the first.

**The derivation.** The nonce is a keyed SHA-256 (HMAC-SHA256) over the purchase. The full 32-byte output is
the EIP-3009 nonce.

```
nonce = HMAC-SHA256(K, "x402receipt1:eip3009-nonce\n" || JCS([chainId, token, payer, payTo, value, purchaseId]))
```

- `chainId` is the decimal chain id, `token` the EIP-3009 contract (`verifyingContract`), `payer` and `payTo`
  lowercase 0x hex, `value` the authorized amount in atomic units as a decimal string, all as JSON strings.
  JCS is RFC 8785. The domain string keeps this derivation from colliding with any other use of the key.
- `K` is a secret held only by the buyer, at least 32 bytes, stable for the life of the journal it recovers. A
  buyer SHOULD derive it from its own secret material with a labelled KDF (for example HKDF with the info
  `"x402receipt1 nonce key"`), and MUST NOT use a wallet's private key directly. A buyer with several payer
  addresses MAY use one key for all of them, since `payer` is an input.

**Why keyed.** Nonces are public once settled. An unkeyed hash of the purchase would let anyone who can guess a
purchase's details (a common price to a known seller, a plausible purchase id) test the guess against the chain,
so the nonce would become a fingerprint of what was bought. Keyed with a secret only the buyer holds, the nonce
is indistinguishable from random to everyone else. A derivation whose key is published, such as a fixed string
in a library, gives none of this protection and SHOULD NOT be used.

**Recovering.** After a crash, for each journal entry that was signed or about to be signed and has no recorded
outcome:

1. Recompute the nonce from the purchase id and ask the token contract `authorizationState(payer, nonce)`. If it
   is `true`, read the logs to tell a payment from a cancellation (section 4).
2. **Paid:** the payment happened. Pull the receipt (section 5) with that nonce. Never pay again for this
   purchase id. If the logs can't be read, treat it as paid.
   **Cancelled:** no money moved and that nonce can never settle. Once the
   cancellation has the confirmation depth in section 4, the buyer MAY pay again, under a new purchase id.
3. **Unused:** the payment hasn't settled, and it may still be in flight: an authorization signed before the
   crash can land until its `validBefore`. Either re-send the same signed authorization if it survived, or wait
   until the latest `validBefore` the buyer could have signed has passed. To try again, sign a new authorization
   for the same purchase id, which gives the **same nonce**, so at most one of the two can ever settle.
   **Never rotate to a fresh nonce** to work around an unused one: that is the one move that makes a double
   charge possible.

A buyer that can't recompute the nonce (it lost `K`, or never recorded the purchase id) is back to the random
case: it can only pull with a transaction hash it learned some other way, or ask the seller out of band.

## 10. Security considerations

- **Replay:** handled by the time window, the seen-signature cache, and optional challenges (section 6).
- **Enumeration and privacy:** pulls require the payer's signature and never reveal whether a payment exists
  to anyone else. Sellers SHOULD rate-limit per payer and per source.
- **Cross-origin:** the signature binds `origin`, and buyers don't follow receipt links off-origin, so a pull
  signed for one seller can't be used at another.
- **A hijacked seller server** can answer pulls falsely. It can't change the chain, so a buyer that doubts a
  `not_found` can check the nonce itself.

## 11. Open questions

- Format of `redelivery` tokens, and whether one should be single-use by default.
- Mapping for MPP and L402 (payment hash as the nonce looks natural for L402).
- Whether the 402's `Link` should be per resource or per origin.

## Acknowledgments

Shaped by a public discussion of production cases with the AgentBadge team, including the four-verdict split,
the `(payer, nonce)` key, the freshness requirement, the credit object, the Solana nonce, and the two
constraints on buyer-side nonce derivation in section 9.1 (a canonical purchase id, and a keyed derivation so the
nonce isn't a purchase fingerprint). AgentBadge serves
`/.well-known/x402-receipt` with all four verdicts on Arc mainnet (`eip155:5042`, USDC), the first live implementation of this draft.
