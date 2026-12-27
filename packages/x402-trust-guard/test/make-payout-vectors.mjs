// Builds docs/payout-proof-vectors.json: shared cases for spec sections 3.1 (n=, c=), 3.2 (forwarded list, entry
// network), 4 and 4.4 (signed messages) and 6.2 (chain family, network scope, forwarded). Signatures come from fixed test keys whose seeds are public on purpose.
// Run: node test/make-payout-vectors.mjs (from packages/x402-trust-guard)
import { createHash } from "node:crypto";
import { writeFileSync } from "node:fs";
import { privateKeyToAccount } from "viem/accounts";
import { message, forwardedMessage } from "../proofs.js";

const key = (name) => "0x" + createHash("sha256").update(`x402 payout-proof test key: ${name}`).digest("hex");
const acct = (name) => { const pk = key(name); return { name, private_key: pk, account: privateKeyToAccount(pk) }; };
const SELLER = acct("seller"), RELAY = acct("relay"), THIEF = acct("thief"), PUB1 = acct("publisher-1"), PUB2 = acct("publisher-2");
const addr = (a) => a.account.address;
const ISSUED = "2026-12-05";
const BASE = "eip155:8453";
const ALGO_NET = "algorand:wGHE2Pwdvd7S12BL5FaOP20EGYesN73k";
const SOL_NET = "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp";
const ALGO_SELLER = "6IXPRMSYQBZSP2KIPH6BQ7MP4XN7VP6MWGHCLLF52K5R4IYCPA74TU2MTI";   // format only; never signed
const ALGO_OTHER = "LCRDY3LYAANTVS3XRHEHWHGXRTRRTPFP2FRWPFPCJ5WJHHZTHXQTLXXXXQ";
const SOL_SELLER = "Hv2N2XJT9QXNZeo7FjtNZdL3Ms4iqj1mKy75dGCh57Ru";

const sign = (a, domain, net = null) => a.account.signMessage({ message: message(domain, addr(a), ISSUED, net) });
const OPT = "eip155:10";
const scoped = async (a, domain, net, sigNet = net) => `v=x402payto1; a=${addr(a)}; c=${net}; d=${ISSUED}; s=${await sign(a, domain, sigNet)}`;
const record = async (a, domain, extra = "") => `v=x402payto1; a=${addr(a)}; d=${ISSUED}; s=${await sign(a, domain)}${extra}`;
const fwd = async (signer, domain, addresses, issued = ISSUED) =>
  ({ addresses, issued, signer: addr(signer), signature: await signer.account.signMessage({ message: forwardedMessage(domain, issued, addresses) }) });

const S = "seller.example", R = "relay.example";
const cases = [];
const add = (id, why, input, expected) => cases.push({ id, why, input, expected });

// ---- chain family and n= (3.1, 6.2)
add("evm-own-address", "The seller's signed EVM proof lists the quoted address.",
  { host: S, quote: { payTo: addr(SELLER), network: BASE }, dns: [await record(SELLER, S)], file: null },
  { outcome: "verified", level: "dns_signed", forwarded_list: "none" });
add("evm-swapped-address", "Same family as the proof, address not in it: the case the proof exists for.",
  { host: S, quote: { payTo: addr(THIEF), network: BASE }, dns: [await record(SELLER, S)], file: null },
  { outcome: "mismatch", forwarded_list: "none" });
const LOOKALIKE = (addr(SELLER).slice(0, 5) + addr(THIEF).slice(5, 38) + addr(SELLER).slice(-4)).toLowerCase();
add("evm-lookalike-address", "A look-alike of the proven address: same first 3 hex digits after 0x and same last 4, different in between (how address-poisoning copies are built, and all a shortened 0xabc…1234 display shows). Every hex digit is compared, so it is a mismatch, never verified.",
  { host: S, quote: { payTo: LOOKALIKE, network: BASE }, dns: [await record(SELLER, S)], file: null },
  { outcome: "mismatch", forwarded_list: "none" });
add("algorand-quote-evm-only-proofs", "Only EVM proofs, and the quote is on Algorand: no proof in its family, so absent, not mismatch.",
  { host: S, quote: { payTo: ALGO_SELLER, network: ALGO_NET }, dns: [await record(SELLER, S)], file: null },
  { outcome: "absent", uncovered: "family", forwarded_list: "none" });
add("algorand-tagged-proof", "A record tagged n=algorand proves the Algorand address (unsigned: non-EVM signatures aren't defined here).",
  { host: S, quote: { payTo: ALGO_SELLER, network: ALGO_NET },
    dns: [await record(SELLER, S), `v=x402payto1; a=${ALGO_SELLER}; n=algorand; d=${ISSUED}`], file: null },
  { outcome: "verified", level: "dns", forwarded_list: "none" });
add("algorand-tagged-proof-other-address", "An Algorand proof exists and the quoted Algorand address isn't in it.",
  { host: S, quote: { payTo: ALGO_OTHER, network: ALGO_NET },
    dns: [await record(SELLER, S), `v=x402payto1; a=${ALGO_SELLER}; n=algorand; d=${ISSUED}`], file: null },
  { outcome: "mismatch", forwarded_list: "none" });
add("legacy-untagged-solana-record", "An untagged non-EVM record from before n= counts for every family, as it did before: today's result.",
  { host: S, quote: { payTo: ALGO_OTHER, network: ALGO_NET },
    dns: [await record(SELLER, S), `v=x402payto1; a=${SOL_SELLER}; d=${ISSUED}`], file: null },
  { outcome: "mismatch", forwarded_list: "none" });
add("evm-quote-without-network", "No CAIP-2 network on the quote: a 0x address is eip155, and only a Solana-tagged proof exists.",
  { host: S, quote: { payTo: addr(THIEF), network: null }, dns: [`v=x402payto1; a=${SOL_SELLER}; n=solana; d=${ISSUED}`], file: null },
  { outcome: "absent", uncovered: "family", forwarded_list: "none" });
add("solana-tagged-proof", "A tagged Solana record proves the Solana quote.",
  { host: S, quote: { payTo: SOL_SELLER, network: SOL_NET }, dns: [`v=x402payto1; a=${SOL_SELLER}; n=solana; d=${ISSUED}`], file: null },
  { outcome: "verified", level: "dns", forwarded_list: "none" });
add("eip155-tag-on-non-0x", "n=eip155 on an address that isn't 0x is malformed; with no other record, decide as if absent.",
  { host: S, quote: { payTo: addr(SELLER), network: BASE }, dns: [`v=x402payto1; a=${SOL_SELLER}; n=eip155`], file: null },
  { outcome: "malformed", forwarded_list: "none" });
add("bad-namespace-tag", "n= that isn't a CAIP-2 namespace is malformed.",
  { host: S, quote: { payTo: addr(SELLER), network: BASE }, dns: [`v=x402payto1; a=${addr(SELLER)}; n=Not A Namespace`], file: null },
  { outcome: "malformed", forwarded_list: "none" });
add("untagged-not-base58", "No n= or c=, and the address is neither 0x nor base58 (an Algorand address without its tag): malformed.",
  { host: S, quote: { payTo: ALGO_SELLER, network: ALGO_NET }, dns: [`v=x402payto1; a=${ALGO_SELLER}`], file: null },
  { outcome: "malformed", forwarded_list: "none" });

// ---- the same key twice in one record (3.1)
add("duplicate-address-key", "Two a= values in one record: malformed. A verifier that keeps the last value would call this verified; one that keeps the first would call it a mismatch.",
  { host: S, quote: { payTo: addr(THIEF), network: BASE }, dns: [`v=x402payto1; a=${addr(SELLER)}; a=${addr(THIEF)}`], file: null },
  { outcome: "malformed", forwarded_list: "none" });
add("duplicate-key-other-case", "Keys are case-insensitive, so a= and A= are the same key twice: malformed.",
  { host: S, quote: { payTo: addr(SELLER), network: BASE }, dns: [`v=x402payto1; a=${addr(SELLER)}; A=${addr(THIEF)}`], file: null },
  { outcome: "malformed", forwarded_list: "none" });
add("duplicate-key-same-value", "The same key twice with the same value is malformed too: the rule doesn't look at the values.",
  { host: S, quote: { payTo: addr(SELLER), network: BASE }, dns: [`v=x402payto1; a=${addr(SELLER)}; a=${addr(SELLER)}`], file: null },
  { outcome: "malformed", forwarded_list: "none" });
add("duplicate-key-beside-good-record", "Beside a good record, the one with the repeated key proves nothing: the address it adds is still a mismatch.",
  { host: S, quote: { payTo: addr(THIEF), network: BASE },
    dns: [await record(SELLER, S), `v=x402payto1; a=${addr(SELLER)}; a=${addr(THIEF)}`], file: null },
  { outcome: "mismatch", forwarded_list: "none" });

// ---- network scope: c= and a file entry's network (3.1, 3.2, 4, 6.2)
add("scoped-own-network", "A proof scoped with c= to Base, signed over the message with its Network line, proves the address on Base.",
  { host: S, quote: { payTo: addr(SELLER), network: BASE }, dns: [await scoped(SELLER, S, BASE)], file: null },
  { outcome: "verified", level: "dns_signed", forwarded_list: "none" });
add("scoped-other-network", "The same Base-scoped proof, and the quote moves the seller's own address to another EVM chain: as if no proof were published there, so absent, not verified.",
  { host: S, quote: { payTo: addr(SELLER), network: OPT }, dns: [await scoped(SELLER, S, BASE)], file: null },
  { outcome: "absent", uncovered: "network", forwarded_list: "none" });
add("scoped-quote-without-network", "A scoped proof can't apply to a quote that names no network.",
  { host: S, quote: { payTo: addr(SELLER), network: null }, dns: [await scoped(SELLER, S, BASE)], file: null },
  { outcome: "absent", uncovered: "network", forwarded_list: "none" });
add("scoped-swapped-same-network", "On the proof's own network, an address it doesn't list is a mismatch.",
  { host: S, quote: { payTo: addr(THIEF), network: BASE }, dns: [await scoped(SELLER, S, BASE)], file: null },
  { outcome: "mismatch", forwarded_list: "none" });
add("scoped-swapped-other-network", "On another network, the scoped proof doesn't count toward a mismatch either.",
  { host: S, quote: { payTo: addr(THIEF), network: OPT }, dns: [await scoped(SELLER, S, BASE)], file: null },
  { outcome: "absent", uncovered: "network", forwarded_list: "none" });
add("scoped-beside-unscoped", "An unscoped proof still counts across the family, so a swapped address on another chain is a mismatch.",
  { host: S, quote: { payTo: addr(THIEF), network: OPT }, dns: [await scoped(SELLER, S, BASE), await record(RELAY, S)], file: null },
  { outcome: "mismatch", forwarded_list: "none" });
add("scoped-signed-without-network-line", "c= is set but the signature is over the message without its Network line: the signature doesn't verify, so the proof stands unsigned.",
  { host: S, quote: { payTo: addr(SELLER), network: BASE }, dns: [await scoped(SELLER, S, BASE, null)], file: null },
  { outcome: "verified", level: "dns", forwarded_list: "none" });
add("scope-family-disagrees", "n= names a different family from c=: malformed.",
  { host: S, quote: { payTo: addr(SELLER), network: BASE }, dns: [`v=x402payto1; a=${addr(SELLER)}; n=solana; c=${BASE}`], file: null },
  { outcome: "malformed", forwarded_list: "none" });
add("scope-not-caip2", "c= that isn't a CAIP-2 chain ID is malformed.",
  { host: S, quote: { payTo: addr(SELLER), network: BASE }, dns: [`v=x402payto1; a=${addr(SELLER)}; c=base`], file: null },
  { outcome: "malformed", forwarded_list: "none" });
const scopedFile = async (net) => ({ version: 1, domain: S, payTo: [{ address: addr(SELLER), network: net, issued: ISSUED, signature: await sign(SELLER, S, net) }] });
add("file-network-scoped-own", "A file entry's CAIP-2 network scopes it like c=, and its signature covers the Network line.",
  { host: S, quote: { payTo: addr(SELLER), network: BASE }, dns: [], file: await scopedFile(BASE) },
  { outcome: "verified", level: "site_signed", forwarded_list: "none" });
add("file-network-scoped-other", "The same file entry, quoted on another network: absent.",
  { host: S, quote: { payTo: addr(SELLER), network: OPT }, dns: [], file: await scopedFile(BASE) },
  { outcome: "absent", uncovered: "network", forwarded_list: "none" });
add("file-namespace-disagrees-network", "An entry whose namespace disagrees with its network is malformed.",
  { host: S, quote: { payTo: addr(SELLER), network: BASE }, dns: [],
    file: { version: 1, domain: S, payTo: [{ address: addr(SELLER), namespace: "solana", network: BASE }] } },
  { outcome: "malformed", forwarded_list: "none" });

// ---- forwarded list (3.2, 4.4, 6.2)
const own = [await record(RELAY, R)];
const list = [addr(PUB1), addr(PUB2)];
const relayFile = (forwarded, payTo = []) => ({ version: 1, domain: R, payTo, forwarded });
add("forwarded-address", "A publisher's address in the relay's list, signed by the relay's DNS-proven wallet.",
  { host: R, quote: { payTo: addr(PUB1), network: BASE }, dns: own, file: relayFile(await fwd(RELAY, R, list)) },
  { outcome: "forwarded", forwarded_list: "valid" });
add("forwarded-list-any-order", "The list is signed sorted (4.4), so the file may list it in any order.",
  { host: R, quote: { payTo: addr(PUB2).toLowerCase(), network: BASE }, dns: own,
    file: relayFile({ ...(await fwd(RELAY, R, list)), addresses: [addr(PUB2), addr(PUB1)] }) },
  { outcome: "forwarded", forwarded_list: "valid" });
add("relay-own-route-swapped", "An address in neither the relay's own proofs nor its signed list: still mismatch, no host-wide relay pass.",
  { host: R, quote: { payTo: addr(THIEF), network: BASE }, dns: own, file: relayFile(await fwd(RELAY, R, list)) },
  { outcome: "mismatch", forwarded_list: "valid" });
add("relay-own-address", "The relay's own address reads as before, whatever the list says.",
  { host: R, quote: { payTo: addr(RELAY), network: BASE }, dns: own, file: relayFile(await fwd(RELAY, R, [...list, addr(RELAY)])) },
  { outcome: "verified", level: "dns_signed", forwarded_list: "valid" });
add("forwarded-list-unsigned", "A forwarded list with no signature is ignored.",
  { host: R, quote: { payTo: addr(PUB1), network: BASE }, dns: own,
    file: relayFile({ addresses: list, issued: ISSUED, signer: addr(RELAY) }) },
  { outcome: "mismatch", forwarded_list: "invalid" });
add("forwarded-list-tampered", "An address added after signing breaks the signature; the list is ignored.",
  { host: R, quote: { payTo: addr(THIEF), network: BASE }, dns: own,
    file: relayFile({ ...(await fwd(RELAY, R, list)), addresses: [...list, addr(THIEF)] }) },
  { outcome: "mismatch", forwarded_list: "invalid" });
add("forwarded-list-unproven-signer", "Signed by a wallet the domain doesn't prove (someone with only the web server): ignored.",
  { host: R, quote: { payTo: addr(THIEF), network: BASE }, dns: own, file: relayFile(await fwd(THIEF, R, [addr(THIEF)])) },
  { outcome: "mismatch", forwarded_list: "unproven-signer" });
add("forwarded-signer-only-in-file", "With DNS proofs, a signer the file lists but DNS doesn't isn't proven at the deciding level.",
  { host: R, quote: { payTo: addr(PUB1), network: BASE }, dns: own,
    file: relayFile(await fwd(THIEF, R, list), [{ address: addr(THIEF), issued: ISSUED, signature: await sign(THIEF, R) }]) },
  { outcome: "mismatch", forwarded_list: "unproven-signer" });
add("forwarded-file-only-relay", "No DNS proof: the file's own signed entry is the deciding level, so its wallet can sign the list.",
  { host: R, quote: { payTo: addr(PUB1), network: BASE }, dns: [],
    file: relayFile(await fwd(RELAY, R, list), [{ address: addr(RELAY), issued: ISSUED, signature: await sign(RELAY, R) }]) },
  { outcome: "forwarded", forwarded_list: "valid" });
add("forwarded-list-other-domain", "A list signed for another domain doesn't verify here.",
  { host: R, quote: { payTo: addr(PUB1), network: BASE }, dns: own, file: relayFile(await fwd(RELAY, "other.example", list)) },
  { outcome: "mismatch", forwarded_list: "invalid" });
const big = [...list, ...Array.from({ length: 257 - list.length }, (_, i) => "0x" + (i + 1).toString(16).padStart(40, "0"))];
add("forwarded-list-over-cap", "A validly signed list of 257 addresses is over the cap: ignored as a whole, not cut to 256.",
  { host: R, quote: { payTo: addr(PUB1), network: BASE }, dns: own, file: relayFile(await fwd(RELAY, R, big)) },
  { outcome: "mismatch", forwarded_list: "invalid" });
// Checksummed, these two sort the other way round ("0xD" < "0xa"): lower-case first, then sort (4.4).
const CASE_A = "0xaB240eCC05997b7F8Deb5fD0F3c904b796a18377", CASE_B = "0xDf3912e6eD3410037227164Db1aD2d5dAA6Fd42A";
add("forwarded-list-case-order", "Lower-case the 0x addresses before sorting: as quoted (checksummed) these sort the other way, and the signature only verifies over lower-then-sort.",
  { host: R, quote: { payTo: CASE_B, network: BASE }, dns: own, file: relayFile(await fwd(RELAY, R, [CASE_A, CASE_B])) },
  { outcome: "forwarded", forwarded_list: "valid" });
add("forwarded-list-duplicate-address", "Duplicates are collapsed, not an error: the list repeats an address in another case, and the signature over the deduped text still verifies it.",
  { host: R, quote: { payTo: addr(PUB1), network: BASE }, dns: own,
    file: relayFile({ ...(await fwd(RELAY, R, list)), addresses: [...list, addr(PUB1).toLowerCase()] }) },
  { outcome: "forwarded", forwarded_list: "valid" });

const out = {
  name: "x402 payout proof vectors",
  version: "1.4.0",
  spec: "docs/payout-proof-spec.md, sections 3.1 (n=, c=, repeated keys), 3.2 (forwarded, entry network), 4 and 4.4, and 6.2 (chain family, network scope, forwarded)",
  notes: "Stateless verifier (history: none), proofs given as found: dns lists the TXT record texts for the host " +
    "([] = a clean answer with no record), file is the parsed well-known file or null. Signatures are EIP-191 by EOAs; " +
    "a verifier recovers the signer. expected.uncovered (since 1.4.0) goes with an absent outcome when the domain has proofs that " +
    "don't count for the quote; a verifier that doesn't report it still passes on outcome, level and forwarded_list. The keys are test keys, seeds public on purpose: sha256('x402 payout-proof test key: <name>').",
  keys: [SELLER, RELAY, THIEF, PUB1, PUB2].map((a) => ({ name: a.name, private_key: a.private_key, address: addr(a) })),
  cases,
};
writeFileSync(new URL("../../../docs/payout-proof-vectors.json", import.meta.url), JSON.stringify(out, null, 2) + "\n");
console.log(`${cases.length} cases`);
