# x402 Payout Proofs (draft)

**Status:** draft for discussion · **Version:** `x402payto1` · **Reference verifier:**
[`x402trust/payout.py`](../x402trust/payout.py) · **Live data:** [payouts.json](https://settlewatch.com/payouts.json) ·
**License:** [Apache 2.0](LICENSE-payout-proof), for this spec and its [test vectors](payout-proof-vectors.json). For code to
reuse, take the MIT-licensed [guard](../packages/x402-trust-guard); `payout.py` is for reading only.

## 1. Problem

An x402 `402 Payment Required` response tells the client which address to pay (`payTo`). Nothing in
the protocol ties that address to whoever runs the endpoint. If the server, its hosting, a proxy in
front of it, or a catalog listing is compromised or simply wrong, clients pay a stranger, and the
payment is final.

This draft defines a small, optional, free way for a seller to publish **which addresses are theirs**,
in places an attacker who only controls the HTTP response can't change, plus a signature that shows
the wallet's holder agrees. Clients and facilitators can check it before paying.

It needs no change to x402 itself, no registry, and no transaction.

**What it doesn't prove.** `verified` means the domain declares this address, and nothing more. It doesn't say who
the business is, whether it is entitled to the money, or that a payment is approved. Those are separate checks (seller
onboarding, an approved beneficiary, the payer's own limits and compliance rules). This draft sits beside them and
replaces none of them. (Raised by skpanigrahy.)

## 2. Terms

- **Seller domain**: the DNS name the paid resource is served from (`api.example.com`), or a parent of
  it that the seller controls (`example.com`).
- **Payout address**: an address that appears in `accepts[].payTo`, or, for MPP (section 2.1), the
  `recipient` of a `WWW-Authenticate: Payment` challenge.
- **Proof**: a statement, in one of the locations below, that a payout address belongs to the seller domain.
- **Verifier**: anything that checks proofs (a client before paying, a facilitator, a catalog, a monitor).

The key words MUST, SHOULD and MAY are used as in RFC 2119.

### 2.1 MPP

The Machine Payments Protocol has the same gap: a `402` carries `WWW-Authenticate: Payment` challenges
whose `request` names a `recipient`, and nothing ties that recipient to the domain. Payout proofs cover
it unchanged. The record, file, signed message and outcomes are the same; the address checked is the
challenge's `recipient` instead of `payTo`. One record serves both protocols when a seller is paid at
the same address. Payment methods with no on-chain recipient (card payments through a processor) have
nothing to check and are out of scope.

## 3. Where proofs live

A seller MAY publish proofs in either or both places.

### 3.1 DNS (stronger)

One TXT record per address at `_x402-payto.<domain>`:

```
_x402-payto.example.com.  TXT  "v=x402payto1; a=0xAbC…; d=2026-11-04; s=0x…"
```

| Field | Required | Meaning |
|---|---|---|
| `v` | yes | Always `x402payto1`. Records with any other value MUST be ignored. |
| `a` | yes | The payout address, as it appears in `payTo`. |
| `d` | with `s` | Issue date, `YYYY-MM-DD` (UTC), used in the signed message. |
| `s` | no | Signature over the message in section 4, hex with `0x`. |
| `n` | see below | The address's chain family: a CAIP-2 namespace (`eip155`, `solana`, `algorand`, ...). |
| `c` | no | The payout network, a full CAIP-2 chain ID (`eip155:8453`). Scopes the proof to that one network. |

- **`n`, the chain family.** Every new proof for an address that isn't a `0x` address SHOULD carry `n`. A
  verifier infers the family in exactly one case, a `0x` address with 40 hex digits, which is `eip155`; for
  anything else, only `n` says it. `n` MUST match `[-a-z0-9]{3,8}` (the CAIP-2 namespace grammar), and a
  record whose `n` is `eip155` but whose `a` isn't a `0x` address is `malformed`. Records published before
  `n` existed keep working as before (section 6.2). (Raised by GentechLabs and iris: a multi-chain seller's
  forgotten Algorand address read `mismatch` against its EVM proofs.)
- **`c`, the network scope.** `c` MUST be a CAIP-2 chain ID: a namespace as for `n`, a colon, and a reference
  matching `[-_a-zA-Z0-9]{1,32}`. Its namespace is the proof's family; a record whose `c` doesn't parse, or whose
  `n` names a different family, is `malformed`. A proof with `c` counts only for a quote whose `network` is
  exactly `c`; for any other quote, including one with no `network`, it is as if not published. A proof without
  `c` counts across its family, as before. A seller paying out to a contract wallet SHOULD set `c`, one record
  per network: the same address on another chain of the family can be undeployed, or deployed by someone else,
  and funds have been lost that way. (Raised by Romeo Reynolds.)

- Fields are separated by `;`, keys are case-insensitive, whitespace around keys and values is ignored.
- A record that carries the same key twice is `malformed`: two verifiers could otherwise keep different values.
- A record with no `n` or `c` whose `a` is neither a `0x` address nor a base58 string of 32 to 44 characters
  is `malformed`. This checks the alphabet and the length only; verifiers don't decode the string. The same
  rule covers a well-known file entry with neither `namespace` nor `network` (3.2). (Both raised by x402warehouse.)
- Verifiers MUST join a TXT record's character strings before parsing (signatures exceed 255 bytes).
- DNS-over-HTTPS resolvers differ in how they print TXT data: some return each character string quoted
  (RFC 1035 presentation format), others the bare text. Normalize to the joined, unquoted strings before
  parsing or comparing answers from more than one resolver. (Found by AgentBadge while dogfooding.) This
  belongs to the lookup, not to the decision: the test vectors in section 9.1 hold records already
  normalized, so a verifier that feeds raw resolver output to its parser can pass them all and still misread
  a live record.
- A domain MAY have several records, one per address (e.g. one per network, or old and new during a
  rotation).
- A record on `example.com` covers `example.com` and all its subdomains. Verifiers SHOULD look up the
  resource's host and each parent up to, but not including, the registrable suffix, computed from the full
  Public Suffix List (ICANN and private sections). A short hand-maintained list fails open: it misses suffixes
  such as `co.za` or a hosting platform's domain, and the verifier then reads records on a parent the seller
  doesn't control. (Raised by GentechLabs while implementing against a live seller.)
- Verifiers MUST NOT accept a record on a shared-hosting parent (anything in the private section of
  the Public Suffix List, e.g. `onrender.com`, `workers.dev`, `vercel.app`), because one customer's
  record there says nothing about another's subdomain. Sellers on shared hosting use 3.2.

- `_x402-payto.<domain>` MAY be a CNAME. This is for sellers whose zone someone else runs (an ops team,
  an agency, a registrar panel no deploy pipeline can reach): they point that one label at a zone they do
  control and publish the TXT records there. Verifiers MUST follow the chain, up to 3 links, and evaluate
  the TXT records at its end. Recursive resolvers and DNS-over-HTTPS do this already; an implementation
  that checks each answer's owner name must accept records at the chain's end rather than report
  `malformed`. A chain that ends at a name that exists but has no `x402payto1` record is `absent`. A chain
  whose target doesn't exist (NXDOMAIN reached through the CNAME: a typo, or a deleted zone) is `unchecked`,
  never `absent`, and verifiers SHOULD report it to the seller, who set up DNS and believes it is
  protecting them. A DNS answer with any other error status is `unchecked` too. Whoever controls the target zone
  controls the proofs, which is the same trust as the domain owner delegating the label. Nothing else lives
  at `_x402-payto`, so a CNAME there displaces no other record. Cache for the shortest TTL in the chain.
  (Raised by iris while deploying 3.2.)

DNS is preferred because someone who takes over a web server or a deployment usually can't change the
domain's DNS.

### 3.2 Well-known file

`https://<host>/.well-known/x402-payto.json`, served from the exact host of the paid resource:

```json
{
  "version": 1,
  "domain": "api.example.com",
  "payTo": [
    {"address": "0xAbC…", "issued": "2026-11-04", "signature": "0x…"},
    {"address": "7xKX…", "network": "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"}
  ]
}
```

- `domain` MUST equal the host it is served from. A file covers only that host.
- Entries MAY be bare strings (`"0xAbC…"`), meaning unsigned.
- `namespace` is an entry's chain family, the same as `n` in 3.1, and follows the same rules. `network`
  (a CAIP-2 chain ID) is optional and scopes the entry the same way as `c` in 3.1; when an entry has `network`
  but no `namespace`, the part before the colon is its family, and a `namespace` that disagrees with `network`
  makes the entry `malformed`.
- Verifiers MUST NOT follow redirects, SHOULD cap the response (64 KB is plenty), and SHOULD read at
  most 20 entries.

#### Forwarded addresses (relays)

A host that serves 402s on behalf of others (a marketplace or relay whose listings pay their publishers,
not the host) quotes addresses it doesn't own and can't prove. It declares them in the same file, under one
signature from a wallet the domain has already proven:

```json
{
  "version": 1,
  "domain": "relay.example",
  "payTo": [{"address": "0xAbC…", "issued": "2026-11-04", "signature": "0x…"}],
  "forwarded": {
    "addresses": ["0x1111…", "0x2222…", "7xKX…"],
    "issued": "2026-12-05",
    "signer": "0xAbC…",
    "signature": "0x…"
  }
}
```

- `signature` is the signer's signature over the message in section 4.4. `signer` MUST be an address the
  domain proves at its deciding level: one of its DNS proofs when it publishes any, otherwise one of the
  file's own `payTo` entries. Only `0x` signers are defined in this version (EIP-191, as in 4.1).
- A forwarded list with no signature, a signature that doesn't verify for `signer`, or a `signer` the domain
  doesn't prove MUST be ignored, as if absent. Verifiers SHOULD report why, as they do for a proof's
  signature (6.2).
- At most 256 addresses, counted as listed (before duplicates are removed). A list over the cap is invalid and ignored as a whole, before any address in it
  is looked at, and never cut short by the verifier; a relay with more payees than that lists the ones it needs, and an address it leaves out reads as
  if no list named it. (If relays outgrow the cap, a later version can allow several lists.)
- A host's own addresses are its proof set at the deciding level: its DNS proofs when it publishes any,
  otherwise the file's `payTo` entries. They don't belong in the list; one that appears in both is the host's
  own. A wallet the host holds but doesn't prove is checked like any other address.
- A relay SHOULD re-sign the list whenever its membership changes: until it does, a new payee reads
  `mismatch` and a removed one still reads `forwarded`. The age rule for proofs (6.2) applies to lists too: a
  list isn't ignored for its age alone, and a client that applies its own maximum age treats the listed
  addresses as `absent` past it, never as `mismatch`. (Raised by iris, from a run against a live relay.)
- `forwarded` says the host's signer declared this address as one it pays on someone's behalf. It doesn't say that the
  seller behind it was vetted, is owed the money or is still approved. A marketplace stays responsible for checking its
  sellers and for keeping the list current. (Raised by skpanigrahy.)
- There is no host-wide "I am a relay" flag: a relay's own routes keep the full check, and only the
  addresses in the signed list are treated differently (6.2). (Shape proposed by iris.)

## 4. The signed message

A signature shows that whoever holds the payout wallet agrees it serves this domain. The message is
UTF-8, lines separated by `\n`, no trailing newline:

```
x402 payout verification

Domain: <domain, lowercase>
Pay-to: <address, lowercase for 0x addresses>
Network: <CAIP-2 chain ID>
Issued: <YYYY-MM-DD>
```

The `Network:` line is present only for a network-scoped proof (`c`, or a file entry's `network`), so an
unscoped proof's message is unchanged.

**The message is fixed for a given version.** `v=x402payto1` (and `"version": 1` in the file) means exactly the
text above and in 4.4. Any change to either text needs a new version tag, so a verifier can tell "signed under
an older text" from "signed by the wrong wallet". One change was made before this rule: the `Network:` line was
added on 2026-12-17. A network-scoped proof signed before then, without that line, reads as an invalid
signature and has to be signed again. Unscoped proofs aren't affected. (Raised by naxytra and iris.)

`<domain>` is the name the proof is published on: the DNS name the TXT record sits under (without
`_x402-payto.`), or the file's `domain`.

### 4.1 EVM addresses

- Sign with EIP-191 `personal_sign` (`"\x19Ethereum Signed Message:\n" + len + message`).
- **Externally owned accounts:** valid if `ecrecover` returns the address.
- **Smart-contract wallets:** valid if `isValidSignature(hash, signature)` (ERC-1271) returns `0x1626ba7e`
  on the network the proof names (`c`, or the entry's `network`): usually Base for x402 sellers, Tempo (chain
  4217) for MPP payees. A proof without a network names no chain to check on: verifiers MUST report a contract
  wallet's signature on it as `unverifiable`, and MUST NOT check it on the quote's network, which a hijacked
  server chooses.
- **Undeployed smart wallets** (ERC-6492 wrapped signatures) are out of scope for v1: verifiers MAY
  report them as unverifiable rather than invalid. Sellers should deploy the wallet or sign with an EOA.

### 4.2 Solana addresses (proposed)

Ed25519 signature over the same UTF-8 message (as produced by wallet `signMessage`), base58-encoded,
verified against the address's public key. Not yet checked by the reference verifier.

### 4.3 Date

`Issued` MUST NOT be more than one day in the future. It is not an expiry; it records when the
seller made the statement, so verifiers can show its age and sellers can re-issue after a rotation.
Sellers are never required to re-sign an unchanged address, and verifiers MUST NOT downgrade a proof for
its age alone (section 6.2).

### 4.4 Forwarded list

The `forwarded` list (3.2) is signed with EIP-191 `personal_sign` over:

```
x402 payout forwarding

Domain: <domain, lowercase>
Issued: <YYYY-MM-DD>
Forwarded:
<address>
<address>
```

The addresses follow `Forwarded:` one per line, built in this order: lower-case the `0x` addresses (others
stay exactly as quoted), remove duplicates, then sort by UTF-8 bytes. Lower-casing comes first because
checksummed addresses can sort differently. Signer and verifier then build the same text whatever order and
case the file lists them in. Removing duplicates is part of building the text, not a validity rule: a list
that repeats an address, in any case, verifies against the same signature as the list without the repeat. No trailing newline. `Issued` follows 4.3. Changing the list means re-signing it.

## 5. Verification levels

From strongest to weakest:

| Level | Meaning |
|---|---|
| `dns_signed` | DNS record + valid signature |
| `site_signed` | Well-known file + valid signature |
| `dns` | DNS record, no or invalid signature |
| `site` | Well-known file, no or invalid signature |

A signature that fails to verify MUST NOT raise the level; verifiers SHOULD report it so the seller can
fix it.

## 6. Using proofs before paying

Given an `accepts` entry with `payTo = P` and its `network`, for a resource on host `H`:

The input is one `accepts` entry, not the whole 402. A document that offers several networks or addresses gets one
outcome for each entry the client is willing to pay. A `verified` on one entry says nothing about another, and a
`mismatch` on an entry the client won't use doesn't block the one it will. (Raised by iris.)

`H` is the host the client sent its request to. It MUST NOT be taken from the 402 itself (`resource.url` or anything else
in the response): whoever swapped `payTo` on a hijacked server can also name a host that publishes no proof. When the
request was redirected, `H` is the host it was first sent to, and clients SHOULD also check the host that answered.

1. Collect proofs for `H` (sections 3.1 and 3.2). Cache for at most 24 hours. **DNS decides when it exists:**
   if the domain publishes any DNS proof, only addresses in DNS count, and a well-known file entry for any
   other address is ignored. Whoever takes over the web server can rewrite that file and sign it with a
   wallet of their own; they can't change the DNS. The file is for sellers who can't publish DNS (shared
   hosting), and verifiers should label it as the weaker level. "No DNS proof" means every name looked up
   gave a clean answer with no `x402payto1` record (NOERROR with no matching record, or NXDOMAIN). Any
   inconclusive lookup (SERVFAIL, REFUSED, a timeout, an answer that can't be parsed, a dangling CNAME) makes
   the check `unchecked`, and MUST NOT let the file stand in for DNS: otherwise a resolver failure routes the
   payer back to the surface DNS exists to replace. (Raised by GentechLabs, with a measurement.)
2. If no proofs exist: proceed under the client's normal policy. Absence proves nothing.
3. If `P` is in the proofs: proceed. Clients MAY show the level. Compare `0x` addresses case-insensitively
   (all 40 hex digits); compare other addresses as exact strings. An address that matches a listed one only in
   its leading and trailing characters, all a shortened display such as `0xabc…1234` shows, is a different
   address: a mismatch, never verified.
4. If proofs exist and `P` is **not** among them: this is a **payout mismatch**. Clients SHOULD NOT pay
   without explicit confirmation. Catalogs and monitors SHOULD flag the listing. Only proofs in `P`'s chain
   family count here, and an address in the host's signed forwarded list is `forwarded`, not a mismatch
   (6.2).

**Tie the result to the payment.** An outcome is for one `payTo` on one `network`. Clients MUST rely on it only for a payment to that address on that
network: compare both with the payment about to be signed or sent, and check again if either has changed since (a new
402, a retry with fresh requirements, an intermediary that supplies the destination). The proof doesn't cover the
amount. A client that approves an amount SHOULD tie that approval to the same payment.

**An outcome isn't an approval.** When software such as an AI agent drives the payment, an outcome SHOULD NOT by itself add a payee to an approved
list or change one already on it. That stays with whoever set the agent's limits. (Both raised by
skpanigrahy.)

Step 4 is the point of this spec: once a seller publishes a proof, a hijacked endpoint can no longer
silently redirect payments.

### 6.1 Caching

A live DNS lookup should not sit in front of every payment. Clients SHOULD:

1. Cache a domain's proof set for **min(record TTL, 24 hours)**. When no record exists, cache that answer
   for the negative TTL (the SOA minimum), capped the same way. The well-known file has no TTL: cache it
   for at most 24 hours, and record when it was last fetched successfully, meaning a 200 with a body, or
   a 304 answering a strong `ETag` the client already holds (sent as `If-None-Match`). Clients MUST NOT
   revalidate the file by date (`If-Modified-Since`): a deploy that keeps file times changes the body
   without changing `Last-Modified`, and the old claim would be kept forever. With no strong `ETag`, fetch the
   whole file again; it is at most 64 KB. A seller that wants cheaper revalidation has to serve one. A 304 that doesn't answer a held `ETag` is a failed fetch, not a pass.
2. When the quoted `payTo` **is** in the cached set, pay. No lookup.
3. When it **isn't**, look up DNS live (bypassing the cache) before deciding. An address swapped on a
   compromised server fails this re-check, because the attacker can't change the domain's DNS. An address
   that passes it but is new to the domain's record is still inside the hold (section 7): a verifier with
   history (directly, or through a monitor) SHOULD report it as `verified` with `held` and not pay on it until
   the hold ends. This is the only
   path that pays for a round trip.
4. Rate-limit those re-checks per domain (for example, at most one a minute), so a hostile server
   quoting random addresses can't make the client hammer DNS.
5. Treat a failed lookup as no evidence either way: never block on DNS being unreachable alone.

Revocation is the one case the cache bounds: after a seller removes an address, a client may still
match it until its cached copy expires (at most 24 hours, or the record's TTL if shorter). Sellers who
may need to revoke under pressure should keep the TTL short.

The reference implementation is `proofs.js` in `x402-trust-guard`, shared with the Settle Watch check
API.

### 6.2 Outcomes

A check reports exactly one of these. Most checks today end in `absent`, so the distinction matters most
there.

| Outcome | When | What the client does |
|---|---|---|
| `verified` | A proof that counts for the quote lists `P` (level per section 5). A verifier that keeps history reports `held` while `P` is still inside the hold (section 7) | This check doesn't stop the payment, unless `held`: then don't pay without confirmation (step 4). May show the level and the proof's `Issued` date |
| `mismatch` | Proofs in `P`'s family exist and `P` isn't in any of them, nor in a valid forwarded list, after the live re-check (6.1, step 3). A listed address inside the hold is never a `mismatch` | Don't pay without confirmation (step 4) |
| `forwarded` | `P` isn't one of the host's own addresses, but is in its validly signed forwarded list (3.2) | Normal policy, as for `absent`. Never shown as `verified`: the host declares it pays this address on someone's behalf, which says nothing about who that is |
| `malformed` | A `_x402-payto` record or file exists but can't be parsed or names another domain | Report it to the seller; decide as if `absent`. It never blocks on its own |
| `absent` | No proof published, or none that counts for this quote (another family or network). Reported with `uncovered` when the domain has proofs | Normal policy, except `uncovered: network` (below). Not a verdict on the seller |
| `unchecked` | The check didn't run or couldn't finish (offline, policy, DNS timeout) | Normal policy. Never reported as `absent` or `mismatch` |

A record that can't be used is skipped, and the rest decide. The outcome is `malformed` only when the domain has
no usable proof at all: beside a usable proof, an address that proof doesn't cover still reads `mismatch`, or
`absent` when the proof is for another family or network. A verifier SHOULD still tell the seller about the broken
record. (Raised by iris.) A domain whose only DNS records are broken still uses DNS, so the well-known file
doesn't stand in for them (section 6, step 1) and the outcome is `malformed`, whatever the file lists.

Every result also reports `history`, the verifier's mode: `none` when it had no record of the domain's
earlier addresses to consult, `local` when it kept its own, `monitor` when it consulted a monitor's. `held` can
only appear with `local` or `monitor`. Two verifiers may then return different outcomes for the same address
during a hold, and a consumer comparing them can tell "the address is in a hold" from "this verifier had no
history to consult". (Raised by septagos.)

Results that rest on DNS also report `dnssec`: `validated` when every DNS answer the outcome rests on was
validated by a DNSSEC-validating resolver (the AD bit, which DNS-over-HTTPS resolvers return), `insecure` when
any came back unvalidated from such a resolver, and `unknown` when the resolver doesn't say. Like `history`, it
changes no outcome; a consumer can weigh a `dns` result on a signed zone differently from one on an unsigned
zone. (Raised by Romeo Reynolds.)

**Chain family.** The proofs that count for `P` are those in `P`'s family. `P`'s family is the namespace of
the quote's `network` (the part before the colon of a CAIP-2 id); when the quote has no CAIP-2 network, a
`0x` address is `eip155` and anything else is unknown. A proof's family is its `n` (or `namespace`), else
`eip155` for a `0x` address, else unknown. A proof of unknown family (an untagged non-`0x` record published
before `n` existed) counts for every quote, which is the behaviour it had before; and a quote of unknown
family counts every proof. So a seller that publishes only EVM proofs and quotes an Algorand address reads
`absent` for that quote, not `mismatch`, while a swapped address in the same family as the seller's proofs
still reads `mismatch`. Which proofs exist is decided before families are compared: when the domain publishes
any DNS proof, file entries don't count for any family (section 6, step 1).

**Network scope.** A proof with `c` (or a file entry with `network`) counts only for a quote on that network.
On any other network it is as if not published: it doesn't verify `P` there, even though it lists `P`, and it
never counts toward a `mismatch` there. A quote whose only proofs are scoped to other networks reads `absent`.

**Uncovered quotes.** When the domain publishes proofs but none counts for the quote, the outcome is `absent` and a
verifier SHOULD report `uncovered` beside it:

- `network`: a proof in the quote's family exists, scoped to another network (`c`). The buyer's key can sign on every
  network of its family, so a hijacked server can quote its own address on a network the proof leaves out, and any
  buyer can pay it. Quoting the seller's own address there is no safer: if it is a contract wallet, the same address
  on another network can be undeployed, or someone else's. A client SHOULD NOT pay without confirmation. It isn't a `mismatch`: the seller said nothing
  about this network, so the message to the seller is "add a record for it", not "this address is wrong".
- `family`: the proofs are all for other families. Normal policy, as for a seller with no proof. A client MAY note
  it, but MUST NOT treat the seller worse than one that published nothing: many sellers prove one family first, and
  penalising them for it would discourage publishing at all.

When both apply (one proof scoped to another network of the quote's family, another for a different family), report
`network`, the stricter one.

`uncovered` changes no outcome, so a verifier that doesn't report it still agrees on the outcome. (Raised by Andrii
Barabash, whose DNS checker flagged the first case, along with the rule for both, the contract-wallet reason and the
next paragraph.)

**Confirmation** means a person, or a rule the client's operator set in advance for this case, says yes. When there is
no one to ask and no such rule, as with an agent running unattended, "don't pay without confirmation" means don't pay.

`absent` must never be treated as `mismatch`: proofs are opt-in, and blocking the sellers who haven't
published one would stop anyone from adopting them. `unchecked` must never be reported as `verified`.

**Signature status is reported alongside the outcome, not as one.** A record that parses and lists
addresses binds them to the domain whatever its signature says, because the binding comes from whoever
controls the DNS (or the site). So `verified` and `mismatch` are decided on the address list, and each
proof carries its own signature status:

| Signature | Meaning | Effect |
|---|---|---|
| `valid` | Recovers to the listed address (or passes ERC-1271 for a contract wallet) | Raises the level to `*_signed` |
| `invalid` | Checked, and doesn't verify for the listed address | Level stays unsigned; report it to the seller |
| `unverifiable` | Couldn't be checked here (a contract wallet and no chain access) | Level stays unsigned; not a failure |
| `none` | No signature | Level stays unsigned |

An `invalid` signature is worth surfacing, and a client MAY treat it more strictly than an unsigned proof.
It is rarely an attack, though: someone who controls the domain can sign with a wallet of their own and
pass. In practice it means the seller signed with the wrong wallet or the wrong message. Clients without
chain access MUST report a contract wallet's signature as `unverifiable`, never `invalid`.

The age of a proof is information, not an outcome. A verifier SHOULD report `Issued` with a `verified`
result and MUST NOT downgrade the outcome or the level for age alone. A client MAY apply its own maximum
age; a proof older than that is then treated as `absent` under the client's policy, never as `mismatch`.
That age is measured from the client's last successful fetch of the proof (6.1), never from `Issued`, the
response's `Date` or its `Last-Modified`: re-signing an unchanged address is never required (4.3), so
`Issued` can be old forever and stays informational. (Raised by iris.)
In the other direction, age MUST NOT soften a `mismatch`: a record that is
still published and doesn't list `P` looks the same whether the seller rotated carelessly or the endpoint
was hijacked, and the second is what the proof exists to catch. Sellers avoid the false alarm by adding
the new address before switching (section 7).

Exceptions verifiers should handle:

- **Per-payment addresses.** Some sellers quote a fresh address every time (deposit-address or payment
  processor flows). A mismatch is meaningless for them; verifiers SHOULD only flag a mismatch when the
  quoted address is stable across checks. A future version may define a proof for an address
  *factory* or processor.
- **Weaker hints.** Addresses mentioned in other files (e.g. a general service manifest at
  `/.well-known/x402`) MAY confirm a match but MUST NOT, on their own, cause a mismatch.

## 7. Rotation and revocation

- To rotate: add the new address **alongside** the old one (a second record, or a second entry in the
  file), wait until clients have it, switch `payTo`, then remove the old one. For DNS the wait is one TTL.
  For a seller with only the file, the file is the deciding authority, so the wait is its 24-hour cache
  cap (6.1). Replacing instead of adding causes a `mismatch` on both sides of the switch: before it, a
  fresh verifier sees only the new address while the old one is still quoted; after it, a verifier still
  holding the old set can get the old answer back. (Raised by iris.)
- **When different people run the DNS and the site**, change DNS first: add the new address there, wait
  one TTL plus however long the DNS change takes to land, then switch `payTo`, then remove the old
  address. Update the file too, but its timing doesn't matter: because DNS decides when it exists
  (section 6, step 1), the file never overrides DNS, so a verifier holding a day-old copy of the file
  reaches the same answer as one that fetched it a second ago. The file's cache lifetime is a
  performance setting, never a correctness one. The order matters only the other way round: a `payTo`
  switched before DNS lists the new address is a `mismatch`, whatever the file says.
- Publishing any DNS proof is a commitment: from then on only addresses in DNS count for that domain, and
  file-only addresses stop counting. A seller whose DNS changes slowly should plan rotations around that,
  or publish only the file. (Both points raised by iris.)
- TTL: **300 seconds** is the suggested default. Clients cache for min(TTL, 24 h), so the TTL is also
  the worst-case window for revoking an address after a compromise, which nobody plans for. The cost
  is a few more DNS lookups.
- To revoke: remove the record or entry. Verifiers SHOULD re-check at least daily.
- Verifiers that keep history SHOULD remember the addresses a domain has proven (trust on first use, like
  SSH host keys) and hold a newly listed address for a while before it counts (Settle Watch: 72 hours),
  trusting the earlier ones meanwhile and alerting anyone watching the seller. This applies to DNS and the
  file alike. A quote of a held address is reported as `verified` with `held` (section 6.2): the address is
  bound to the domain, and the hold, not a failed binding, is what stops the payment. (Changed 2026-12-08: it
  was reported as `mismatch` with `held`, which a method that maps outcomes to bound / excluded would read as
  excluded; raised on wg-identity #52.) A client with no history can't apply the hold and reports `verified`
  without `held`; the two answers differ because one verifier knows more, not because the rules conflict,
  and a stateless client gets the hold by checking
  against a monitor that keeps history. A planned rotation passes untouched: list the new address next to the old one, wait out the
  hold, switch `payTo`, then remove the old one.
- A domain's first proof has no earlier proof to compare against, but a monitor may still have the
  addresses the endpoint quoted before it. If the first proof names an address the endpoint wasn't already
  asking for, Settle Watch holds it the same way (a hijacker could swap the address and publish a "first"
  proof in one move). A first proof for the address already in use, or from a host with no history, counts
  at once. A proof binds an address to whoever runs the domain; it says nothing about whether that party is
  honest, which is what the rest of the board's record is for.
- **The hold buys time. It doesn't prove the address is right.** It gives a seller or a monitor the chance to notice a
  wrong one. On a domain taken over before any verifier had history, the first address seen may already be the wrong one,
  and staying published for the length of the hold doesn't change that. A payer that onboarded the seller SHOULD check
  the first payout address against the details it collected then, and rely on the hold for later changes. (Raised by skpanigrahy.)
- There is no expiry field: a stale proof is removed, not timed out.
- A relay's forwarded list changes with its listings. Each change is a new signed list (4.4); there is no
  hold for forwarded addresses, because `forwarded` never counts as `verified`. Verifiers with history MAY
  alert watchers when the list changes.

## 8. Security considerations

- **Server or deployment compromise:** defeated by DNS proofs; the well-known file is only as strong as
  the web server.
- **DNS or registrar compromise:** someone who takes over the domain can publish their own record and sign
  it with their own wallet, so a signature alone doesn't stop them; it proves the listed wallet agreed, not
  that it's the same wallet as last week. What catches it is continuity: a verifier that remembers the
  domain's earlier addresses sees a new one appear and holds it (section 7), and watchers are alerted while
  the board still trusts the old address. Clients without history (a fresh process) can't tell, which is
  one reason to check against a monitor that keeps it. Registrar lock and 2FA on the registrar account
  remain the seller's first defense.
- **Server compromise plus a self-signed file:** an attacker who controls the web server can publish their
  own address in the well-known file, signed by their own wallet. That's why DNS takes precedence (section 6,
  step 1): with a DNS proof in place, a file-only address is a mismatch, not a match. A seller with no DNS
  proof has no such anchor, so the best a verifier can do is notice the change: hold the new file address
  (section 7) and alert the people watching that seller. Publishing a DNS record is the real fix, and it
  takes effect for that seller on the next check, with no migration step.
- **Where the signing key lives:** the signature comes from the payout wallet itself, not from a key on the
  API server. Receiving x402 payments never needs that key (the facilitator settles to the address), so it
  belongs off the request path entirely: cold storage, a hardware wallet or a multisig. Signing a proof is a
  one-time, offline step, repeated only when rotating.
- **Forwarded lists:** a list signed by a wallet the domain proves can't be extended by someone who only
  controls the web server, because they don't hold that wallet. A relay that keeps the signing wallet on the
  server gets nothing from the list: whoever takes the server can sign their own address into it, and it reads
  `forwarded` instead of `mismatch`. This is the same limit as any site-signed proof, and the re-signing that
  churning listings need is pressure to put the key online. Binding each publisher's address to its own domain
  (payee-domain binding, x402-foundation/wg-identity#36) is the end state; the signed list is an interim that
  keeps `mismatch` working on the relay's own routes.
- **Quoting an unproven family:** the family rule means a quote in a family the seller has no proof for reads
  `absent`. Someone who controls the server can switch a route to such a family with their own address and
  get `absent` (`uncovered: family`) rather than `mismatch`. Only a buyer that holds a wallet of that family can
  pay it. Sellers close this by publishing a proof for every family they quote
  (tagged, per 3.1); verifiers with history SHOULD alert when a host starts quoting a family it didn't before.
- **Contract wallets across chains:** an EOA's key controls its address on every chain of the family; a
  contract wallet's address on another chain can be undeployed, or deployed by someone else. Without `c`, a
  hijacked server that moves a route to another chain can quote the seller's own proven address and read
  `verified`. A network-scoped proof reads `absent` with `uncovered: network` there instead, and verifiers with history SHOULD alert when
  a proven address starts being quoted on a new network.
- **Replay across domains:** the signed message names the domain; a signature for `a.com` does not
  verify for `b.com`.
- **Lookalike domains:** proofs bind an address to a domain, not to a brand. Clients still need to call
  the domain they meant to call.
- **Addresses copied from transaction history:** a proof protects a client that checks the quoted `payTo` against
  it, not an agent, cache or script that takes an address from past transfers. Address poisoning fills those
  histories with look-alikes (same leading and trailing characters, often the same amount, sent minutes after a
  real payment). An hourly reading on Base found them at 46 of 117 listed sellers that received $10 or more, in
  the seven days to 12 December 2026, with no payment to a copy found
  ([rule](https://agenticfinancegraph.com/def/poison.watch.extra.v2); the live count is
  `poison_sellers_targeted_7d` in https://agenticfinancegraph.com/api/state; see #4320). An address seen before is
  not a verified one: payment destinations, including a seller's own payouts, SHOULD come from a proof or another
  verifiable source.
- **Rollback:** a wallet signature stays valid after the seller retires that address, so anyone who can write the
  record or the file can restore an old, honestly signed entry, and the most tempting one to restore is an
  address retired because its key leaked. A client that remembers a domain's addresses catches a restore it has
  already seen superseded; a client with no prior state can't. A signed manifest with a sequence floor, proposed
  as a separate profile in #4320, addresses this.
- **A valid signature isn't a current one.** It shows that the key holder signed, not that this is the latest address the
  seller approved. A verifier with no history can't tell the two apart, so on a first check `verified` means the address
  is bound to the domain in the record as served now. `history: none` is how a consumer sees that this is all it has. (Raised by skpanigrahy.)
- **Privacy:** proofs publish an association between a domain and an address. That association is
  already public in every 402 response.
- **Resolver trust:** verifiers SHOULD use DNSSEC-validating resolvers or DNS-over-HTTPS to a resolver
  they trust, and report whether the answers were validated (`dnssec`, 6.2).
- **Key custody:** a proof says an address is the seller's, not how its key is kept. The rollback note
  handles a key that has leaked; how it is kept before that is outside what any outside check can see.

## 9. Making a proof (seller how-to)

1. Sign the message in section 4 with the payout wallet (any wallet that supports `personal_sign`).
2. Add the DNS record at your DNS provider, or publish the file.
3. Check it with a verifier, for example Settle Watch's
   [verify page](https://settlewatch.com/verify.html).

### 9.1 Implementations

Shared test vectors for the chain-family rule, `n`, `c`, repeated keys, the forwarded list and look-alike addresses:
[`payout-proof-vectors.json`](payout-proof-vectors.json) (41 cases since version 1.3.0, `uncovered` added in 1.4.0, real EIP-191 signatures from test keys whose
seeds are public). x402-trust-guard runs them, along with deliberate breaks of the rules that must each fail
exactly the cases written to catch them.

Verifiers:

- [x402-trust-guard](https://www.npmjs.com/package/x402-trust-guard) and the Settle Watch check API
  (reference implementation; sections 6, 6.1 and 6.2).
- [teppi-check](https://www.npmjs.com/package/teppi-check) 0.6.0 and later (`--payout-proof`): reports the
  section 6.2 outcome per payTo, beside its own checks. Contract-wallet signatures read as `unverifiable`
  for now.
- The Settle Watch board, which also keeps the history behind section 7's hold.

Independent checkers, built from this spec by other teams. Results against the shared cases are their own reports:

- [x402warehouse](https://x402warehouse.com/methodology): 41 of 41 on version 1.3.0.
- minia2a (`minia2a.uk`): 41 of 41 on version 1.3.0.
- naxytra, in its `x402.preflight` service: all 36 cases of version 1.2.0.
- [x402 Verify](https://verify.micropay.kr): 36 of 41 on version 1.3.0. The other five differ on purpose. In three, the address
  matches a record without a valid wallet signature, so it reports unsigned instead of verified. In one, an untagged
  Solana record is compared only with Solana quotes. In one, a different address is asked for on a network the proof
  doesn't cover, so it says not to pay. If an unsigned record lists a different address, it reports a mismatch. It reads
  forwarded lists.
- Andrii Barabash's checker, which runs inside a paying agent: 23 of the 25 DNS-only cases on version 1.3.0. DNS only, no
  signature check. In a live test with small payments on Base Sepolia it paid while the record listed the seller, refused
  before signing once the record named another address, and paid again, noted as not published, after the record was
  deleted.

Sellers publishing a DNS proof: `madebydevx.com` (signed, covers its 10 services), `api.settlewatch.com` (signed),
`api.teppi.xyz` (signed), `agentbadge.xyz` (signed, DNS and well-known file). Live list: [settlewatch.com/proofs.html](https://settlewatch.com/proofs.html).

## 10. Relation to the Offer and Receipt extension

The [Offer and Receipt extension](https://github.com/x402-foundation/x402/blob/main/specs/extensions/extension-offer-and-receipt.md)
binds a server's **signing key** to its domain (`_controllers.<domain>` TXT, or `did:web`) so offers and receipts
can be verified. That proves the terms came from the server's key, not that the **payout address** in them
belongs to the domain's owner: a server whose key is in use by an attacker can still sign an offer naming the
attacker's address. Payout proofs bind the address itself, with the wallet's own signature. The two compose: a
verifier can require both. If preferred, the DNS form here could be expressed in the same `_controllers` syntax
(`controller=did:pkh:eip155:8453:<payTo>`) with a marker for payout use.

## 11. Open questions

- Should `PaymentRequirements.extra` carry a hint (e.g. `"payToProof": "dns"`) so clients know to look?
- Should facilitators check proofs at `/verify` and refuse a mismatch?
- A proof form for per-payment addresses (processor or factory signing on behalf of the seller).
- Registering `_x402-payto` in the IANA underscored DNS node names registry (RFC 8552).
