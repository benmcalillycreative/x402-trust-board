// payee-name (Identity WG draft, x402-foundation/wg-identity#36): a 402 can declare an ENS name whose records
// list the origins allowed to use it and the payout addresses. The board records which endpoints declare a
// name (seller file: endpoints[].payee_name); this checks the binding live on Ethereum, next to the DNS payout
// proof. Settle Watch checks both methods and takes no side: a "false" verdict on an address or origin is
// treated like a proof mismatch, a misconfigured name is a caution, and a read that fails changes nothing.

import { verifyPayee, viemReader } from "@x402identity/payee";
import { createPublicClient, http } from "viem";
import { mainnet } from "viem/chains";
import { findEndpoint } from "./check.js";
import { walletKey } from "./proofs.js";

const DEFAULT_RPC = "https://ethereum-rpc.publicnode.com";
const CACHE_MS = 10 * 60 * 1000;
const TIMEOUT_MS = 8000;

// Reasons a buyer should not pay through (the address or origin isn't the name owner's).
const HIJACK = new Set(["payto-not-listed", "origin-not-listed"]);
const TEXT = {
  "payto-not-listed": "the address you're about to pay isn't listed under that name",
  "origin-not-listed": "this site isn't one of the origins that name allows",
  "name-expired": "the name has expired",
  "name-in-grace": "the name is in its grace period after expiring",
  "no-records": "the name has no payee records",
  "name-not-normalized": "the name isn't in normalized form",
};

let reader = null;
let readerUrl = null;
function defaultReader(env) {
  const url = env?.ETH_RPC_URL || DEFAULT_RPC;
  if (!reader || readerUrl !== url) {
    reader = viemReader(createPublicClient({ chain: mainnet, transport: http(url, { timeout: TIMEOUT_MS }) }));
    readerUrl = url;
  }
  return reader;
}

const cache = new Map();

function withTimeout(promise, ms) {
  return Promise.race([promise, new Promise((_, reject) => setTimeout(() => reject(new Error("timeout")), ms))]);
}

/**
 * Add a payee-name verdict to a check result when the endpoint declares a name.
 * The origin is the one the caller is about to contact (from the URL it passed), never resource.url.
 */
export async function withPayeeName(env, result, seller, target, payTo, deps = {}) {
  const ep = seller && target ? findEndpoint(seller, target) : null;
  const name = ep?.payee_name;
  if (!name || !payTo) return result;
  const network = ep.network || "eip155:8453";
  const origin = new URL(target.url).origin;
  const key = `${origin}|${name}|${network}|${walletKey(payTo)}`;
  const now = deps.now ?? Date.now();
  let v = cache.get(key);
  if (!v || v.until < now) {
    const verify = deps.verify || verifyPayee;
    const r = deps.reader || defaultReader(env);
    let out;
    try {
      const verdicts = await withTimeout(
        verify({ accepts: [{ network, payTo }], extensions: { "payee-name": { info: { name } } } }, origin, r), TIMEOUT_MS);
      out = verdicts?.[0] || null;
    } catch {
      out = { verdict: "inconclusive", reason: "resolution-failed" };
    }
    v = { out, until: now + (out && out.verdict !== "inconclusive" ? CACHE_MS : 60 * 1000) };
    cache.set(key, v);
  }
  const p = v.out;
  if (!p) return result;
  const next = {
    ...result,
    reasons: [...(result.reasons || [])],
    payee_name: { name, verdict: p.verdict, reason: p.reason, expires_at: p.expires_at ?? null,
                  parent_can_control: p.parent_can_control ?? null },
  };
  if (p.verdict === true) {
    next.reasons.push(`The address is bound to the ENS name ${name} (payee-name).`);
  } else if (p.verdict === false) {
    next.reasons.push(`This endpoint names ${name} as its payee, but ${TEXT[p.reason] || p.reason}.`);
    if (HIJACK.has(p.reason)) next.verdict = "avoid";
    else if (next.verdict === "ok") next.verdict = "caution";
  }
  return next;
}

export function _clearPayeeCache() {
  cache.clear();
}
