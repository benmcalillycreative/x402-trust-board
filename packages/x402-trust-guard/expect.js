// Hold each payment to what the agent expected to buy, before it's signed. No board, no network call.
//
//   const expect = expectPurchase(client, { networks: ["eip155:8453"], maxAmount: "50000" });
//   expect.next({ url, maxAmount: "2000", payTo });   // before each purchase, from the listing or the task
//   await pay(url);
//
// Standing rules (every payment): the network and asset are ones you pay with, payTo isn't a burn address
// or on the OFAC sanctions list,
// the amount is under your ceiling, the authorization doesn't stay valid for days, and the quote came over https. Per purchase
// (after next()): the 402 is for the host you asked, the amount is no more than you were told, the
// payTo is the listed one when you know it, and the task's payments together stay within its budget. A seller that offers several options gets the first one that
// passes the standing rules instead of its own first choice.
//
// A 402's resource.url is the seller's own claim; this checks it against the URL you meant to buy from,
// which is what catches a redirect to a look-alike host or a "free" link that lands on a paid one.

import { OFAC_EVM } from "./sanctions.js";
import { depositOf, quoteOnly } from "./deposit.js";
import { whoAsked } from "./seen.js";
import { walletKey } from "./proofs.js";

// Circle's GatewayWallet contract, the same address on every EVM chain it supports (developers.circle.com/gateway/
// references/contract-addresses). The mainnet contract counts only on a mainnet, the testnet one only on a testnet,
// so a testnet GatewayWallet named in a Base mainnet offer doesn't get the week (after septagos, AgentKit #1576).
const GATEWAY_MAINNET = "0x77777777dcc4d5a8b6e418fd04d8997ef11000ee";
const GATEWAY_TESTNET = "0x0077777d7eba4688bdef3e311b846f25870a19b9";
// EVM testnets x402 sellers use: Sepolia and the Sepolia of each L2, Amoy, Fuji, and the other chains Circle
// lists Gateway testnets on.
const EVM_TESTNETS = new Set(["11155111", "84532", "421614", "11155420", "80002", "43113", "1301", "4801", "57054", "1328", "998"]);
const gatewayContractFits = (contract, network) => {
  const m = /^eip155:(\d+)$/.exec(String(network || ""));
  if (!m) return false;
  const testnet = EVM_TESTNETS.has(m[1]);
  return contract === (testnet ? GATEWAY_TESTNET : GATEWAY_MAINNET);
};
const GATEWAY_WINDOW = 604_800 + 3600; // the scheme's week, plus an hour of slack

/** USDC on the networks x402 sellers use most. Pass `assets` to pay with anything else. */
export const USDC = {
  "eip155:8453": "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",
  "eip155:84532": "0x036cbd53842c5426634e7929541ec2318f3dcf7e",
};

// Addresses nobody can spend from: a payment there is gone, whatever the seller says.
const BURN = new Set(["0x0000000000000000000000000000000000000000", "0x000000000000000000000000000000000000dead",
  // XRPL's black-hole accounts (ACCOUNT_ZERO, ACCOUNT_ONE), compared lower-cased like the rest
  "rrrrrrrrrrrrrrrrrrrrrholvtp", "rrrrrrrrrrrrrrrrrrrrbzbvji"]);

const finalWallet = (r) => depositOf(r)?.destination.recipient;   // where a cross-chain payment is delivered
const lower = (x) => String(x ?? "").toLowerCase();
const hostOf = (u) => { try { return new URL(u).hostname.toLowerCase(); } catch { return null; } };
const protoOf = (u) => { try { return new URL(u).protocol; } catch { return null; } };
const big = (x) => { try { return BigInt(String(x)); } catch { return null; } };

/**
 * @param {object} client  an x402Client (register after withTrustGuard, so a blocked seller is refused first)
 * @param {object} [opts]
 * @param {string[]} [opts.networks]  CAIP-2 networks this agent pays on (default: Base mainnet only)
 * @param {Record<string,string>|string[]} [opts.assets]  accepted asset contracts, per network or as a flat list
 *        (default: USDC on each of `networks`)
 * @param {string|number} [opts.maxAmount]  ceiling for any one payment, in the asset's base units (USDC: 1e6 = $1)
 * @param {number} [opts.maxTimeoutSeconds=600]  refuse authorizations meant to stay valid longer than this
 * @param {boolean} [opts.gatewayBatched=true]  allow Circle Gateway batched offers (extra.name GatewayWalletBatched,
 *        signed against Circle's GatewayWallet contract) the week their scheme requires, plus an hour. Those sign against a Gateway
 *        deposit and settle in batches; anything asking longer than the scheme needs is still refused
 * @param {boolean} [opts.httpsOnly=true]
 * @param {Iterable<string>|((address: string) => boolean)} [opts.sanctioned]  addresses never to pay: a list,
 *        or a function (for a live screen). Default: the OFAC SDN addresses bundled with this release.
 * @param {(info: {reason: string, url?: string}) => void} [opts.onBlocked]
 */
export function expectPurchase(client, opts = {}) {
  const networks = (opts.networks || ["eip155:8453"]).map(String);
  const assetsFor = (network) => {
    const a = opts.assets;
    if (Array.isArray(a)) return a.map(lower);
    if (a && typeof a === "object") return [lower(a[network])].filter(Boolean);
    return [lower(USDC[network])].filter(Boolean);
  };
  const ceiling = opts.maxAmount != null ? big(opts.maxAmount) : null;
  const maxTimeout = opts.maxTimeoutSeconds ?? 600;
  const gatewayBatched = opts.gatewayBatched ?? true;
  // Circle Gateway's batched scheme needs a week-long authorization by design. Only an offer that names that scheme
  // AND signs against Circle's own GatewayWallet contract gets it: that signature can only be redeemed by Gateway,
  // against the buyer's Gateway deposit. Anything a seller merely declares (minValiditySeconds, a name alone) does
  // not widen the window.
  const windowLimit = (r) => {
    const e = r && typeof r.extra === "object" && r.extra ? r.extra : {};
    const gateway = e.name === "GatewayWalletBatched" && gatewayContractFits(lower(e.verifyingContract), r.network);
    return gatewayBatched && gateway ? Math.max(maxTimeout, GATEWAY_WINDOW) : maxTimeout;
  };
  const httpsOnly = opts.httpsOnly ?? true;
  const sanctioned = typeof opts.sanctioned === "function" ? opts.sanctioned
    : ((set) => (a) => set.has(lower(a)))(opts.sanctioned ? new Set([...opts.sanctioned].map(lower)) : OFAC_EVM);
  let current = null;
  let spent = 0n;   // what this task (since next()) has signed for

  const standing = (r) =>
    !networks.includes(String(r.network)) ? `network ${r.network} isn't one this agent pays on` :
    !assetsFor(r.network).includes(lower(r.asset)) ? `asset ${r.asset} isn't one this agent pays with` :
    BURN.has(lower(r.payTo)) ? `payTo ${r.payTo} is a burn address` :
    sanctioned(r.payTo) ? `payTo ${r.payTo} is on a sanctions list` :
    finalWallet(r) && (BURN.has(lower(finalWallet(r))) || sanctioned(finalWallet(r))) ? `it ends up at ${finalWallet(r)}, a burn or sanctioned address` :
    big(r.amount) == null ? "amount isn't a whole number" :
    ceiling != null && big(r.amount) > ceiling ? `asks ${r.amount}, over the ceiling of ${ceiling}` :
    Number(r.maxTimeoutSeconds) > windowLimit(r) ? `the payment would stay valid for ${r.maxTimeoutSeconds}s` : null;

  // Choose among the seller's options: those that meet the standing rules (and this purchase's limits), else
  // leave the list alone so the check below refuses with a reason.
  client.registerPolicy((_v, reqs) => {
    const ok = reqs.filter((r) => !standing(r) && !(current?.max != null && big(r.amount) > current.max));
    return ok.length ? ok : reqs;
  });

  client.onBeforePaymentCreation(async ({ paymentRequired, selectedRequirements: r, requestUrl }) => {
    const url = paymentRequired?.resource?.url;
    const asked = whoAsked(paymentRequired, r, requestUrl);
    const from = asked?.certain ? hostOf(asked.chains[0][0]) : null;
    let why = standing(r);
    if (!why && httpsOnly && protoOf(url) !== "https:") why = "the quote isn't for an https URL";
    if (!why && current) {
      if (httpsOnly && current.proto !== "https:") why = "the URL asked for isn't https";
      else if (current.host && hostOf(url) !== current.host) why = `the 402 is for ${hostOf(url)}, not ${current.host}, the seller asked`;
      else if (current.host && from && from !== current.host) why = `it came from ${from}, not ${current.host}, though it says it's for ${current.host}`;
      else if (current.max != null && big(r.amount) > current.max) why = `asks ${r.amount}, expected at most ${current.max}`;
      else if (current.payTo && walletKey(r.payTo) !== current.payTo) why = `pays ${r.payTo}, not the listed ${current.payTo}`;
      else if (current.budget != null && spent + big(r.amount) > current.budget)
        why = `would bring this task to ${spent + big(r.amount)}, over its budget of ${current.budget}`;
    }
    if (why) {
      opts.onBlocked?.({ reason: why, url });
      return { abort: true, reason: `x402-trust-guard: refused a payment to ${url}: ${why}` };
    }
  });

  // Count what was signed toward the task's budget. A signature counts as spent: whoever holds it can settle
  // it until it expires, whatever the seller answers. (A retry that resends it doesn't sign again.)
  client.onAfterPaymentCreation(async ({ selectedRequirements: r }) => {
    if (current && !quoteOnly(r)) spent += big(r?.amount) ?? 0n;
  });

  return {
    /**
     * What the next purchase (or task) should look like. Fields you leave out aren't checked. `maxAmount`
     * caps each payment; `budget` caps everything signed until the next next() or clear(), for a task that
     * takes several paid calls.
     * @param {{url?: string, maxAmount?: string|number, budget?: string|number, payTo?: string}} e
     */
    next(e = {}) {
      current = {
        host: e.url ? hostOf(e.url) : null, proto: e.url ? protoOf(e.url) : "https:",
        max: e.maxAmount != null ? big(e.maxAmount) : null, payTo: e.payTo ? walletKey(e.payTo) : null,
        budget: e.budget != null ? big(e.budget) : null,
      };
      spent = 0n;
    },
    /** Back to the standing rules only. */
    clear() { current = null; spent = 0n; },
    get current() { return current; },
    /** What has been signed for since next(), in the asset's base units. */
    get spent() { return spent; },
  };
}
