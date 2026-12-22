/**
 * x402-trust-guard/payout-proof: the payout-proof check on its own, for any x402 client, wallet, facilitator
 * or checker. No dependencies; no Settle Watch service involved. It reads the seller's `_x402-payto` DNS
 * records over DNS-over-HTTPS and tells you whether the payTo a 402 quotes is one the seller has proven.
 *
 *   import { checkPayTo } from "x402-trust-guard/payout-proof";
 *   const r = await checkPayTo("https://api.seller.example/v1/thing", quote.payTo, { network: quote.network });
 *   if (r.outcome === "mismatch") refuse();   // the seller publishes proofs and this address isn't in them
 *
 * Outcomes (spec: x402-foundation/x402#4524):
 *   verified   the address is in the seller's proof (r.level says how strongly: dns or dns_signed)
 *   absent     the seller publishes no proof (most don't yet): absence proves nothing, use your normal rules
 *   mismatch   the seller publishes proofs and this address isn't one of them: don't pay without a person's OK
 *   forwarded  not the seller's own wallet, but on its signed forwarded list (a relay paying a publisher)
 *   malformed  the seller's records are broken
 *   unchecked  the lookup failed (timeout, DNS error): decide in advance what your client does then
 * Every result also carries `dnssec` ("validated", "insecure" or "unknown"), which changes no outcome.
 */
import { ProofCache } from "./proofs.js";

export { depositOf, checkDeposit } from "./deposit.js";
export { ProofCache, decide, parseRecord, message, registrable, dnsNames, appliesTo } from "./proofs.js";

// Signature check for signed records, when viem is installed (it comes with @x402/evm). A smart-contract
// wallet's signature doesn't recover to its address without a chain call: that counts as unknown, not invalid.
let viem;
export async function verifySignature(address, message, signature) {
  if (!String(address).startsWith("0x")) return null;
  if (viem === undefined) viem = await import("viem").catch(() => null);
  if (!viem) return null;
  const who = await viem.recoverMessageAddress({ message, signature });
  return who.toLowerCase() === String(address).toLowerCase() ? true : null;
}

const OUTCOME = { match: "verified", mismatch: "mismatch", none: "absent", error: "unchecked" };
let shared;

/**
 * Is `payTo` an address the seller behind `urlOrHost` has proven?
 * @param {string} urlOrHost  the URL being paid, or its host
 * @param {string} payTo      the payTo from the 402
 * @param {{ network?: string, fresh?: boolean, cache?: ProofCache, fetch?: typeof fetch, doh?: string,
 *           verify?: Function | null }} [opts]
 */
export async function checkPayTo(urlOrHost, payTo, opts = {}) {
  let host = String(urlOrHost || "").trim();
  try { if (/^[a-z]+:\/\//i.test(host)) host = new URL(host).hostname; } catch { host = ""; }
  host = host.toLowerCase();
  const own = opts.fetch || opts.doh || opts.verify !== undefined;
  const cache = opts.cache || (own
    ? new ProofCache({ fetch: opts.fetch, doh: opts.doh, verify: opts.verify === undefined ? verifySignature : opts.verify })
    : (shared ||= new ProofCache({ verify: verifySignature })));
  const r = await cache.check(host, payTo, { network: opts.network || null, fresh: !!opts.fresh });
  return { ...r, outcome: r.outcome || OUTCOME[r.status] || "unchecked", host };
}
