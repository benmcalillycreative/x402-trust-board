// x402-trust-guard: check a seller before your agent pays it.
//
//   import { withTrustGuard } from "x402-trust-guard";
//   withTrustGuard(client);                       // client = your x402Client
//   const pay = wrapFetchWithPayment(fetch, client);
//
// Before every payment the client is about to sign, the guard looks the seller up on Settle Watch
// (free, from the board's public files) and stops the payment on "avoid"
// (a switched or burn wallet, a 10x overcharge, an address that contradicts the seller's own
// payout proof). Answers are cached, so each endpoint is checked at most once a day.
//
// It also reads the seller's payout proof from DNS itself (_x402-payto TXT records, see
// docs/payout-proof-spec.md), so a payTo swapped on a compromised server is caught even between the
// board's refreshes. That lookup is cached by the record's TTL (at most 24 hours) and only repeated
// live when the quoted address isn't in the cached set: no DNS round trip on the normal path.
//
// The site it checks is the one the agent asked, not the one the seller's reply names (see seen.js).
//
// With `manifests: true` it also reads the seller's signed payout manifest (x402-foundation/x402#4564),
// which adds a sequence floor so an old, retired address can't be restored. See manifest.js.
import { parseTarget, verdict, RED } from "./verdict.js";
import { ProofCache, networkId, reconcile, walletKey } from "./proofs.js";
import { GUARD_API } from "./limits.js";
import { ManifestCache, manifestRequest } from "./manifest.js";
import { checkedMismatch, answerSha256 } from "./receipt.js";
import { depositOf, checkDeposit } from "./deposit.js";
import { watch, isWatching, whoAsked, trueUrl } from "./seen.js";

export { watchFetch } from "./seen.js";
export { limitPayments, limitSpending, reusePaymentOnRetry } from "./limits.js";
export { expectPurchase, USDC } from "./expect.js";
export { depositOf, checkDeposit } from "./deposit.js";
export { OFAC_EVM, SANCTIONS_AS_OF } from "./sanctions.js";
export { verifyReceipt, checkedMismatch } from "./receipt.js";
export { verifyManifest, checkManifest, manifestRequest, ManifestCache } from "./manifest.js";

// The most a payment for the guard's own check can ask (5 cents; a check costs one).
const CHECK_MAX = 50_000n;
export const DEFAULT_API = "https://api.settlewatch.com";
export const DEFAULT_BOARD = "https://settlewatch.com/";

export class PaymentBlocked extends Error {
  constructor(result) {
    super(`${BLOCK_MARK}${result.url}: ${result.reasons.join(" ")}`);
    this.name = "PaymentBlocked";
    this.result = result;
    remember(this.message, result);
  }
}

// The x402 client turns a hook's abort into a plain Error carrying only the message, and @x402/fetch
// wraps that again, so the PaymentBlocked object never reaches the caller. blockedBy() maps the
// message back to the guard's result. Recent blocks are kept for a while, newest first.
const BLOCK_MARK = "x402-trust-guard blocked a payment to ";
const BLOCKS_KEPT = 200;
const blocks = new Map();
function remember(message, result) {
  blocks.delete(message);
  blocks.set(message, result);
  if (blocks.size > BLOCKS_KEPT) blocks.delete(blocks.keys().next().value);
}

/**
 * The guard's result if `error` (or anything in its cause chain) is a payment the guard blocked, else null.
 * Works on the error @x402/fetch throws, the one the x402 client throws, and PaymentBlocked itself.
 */
export function blockedBy(error) {
  for (let e = error, depth = 0; e && depth < 8; e = e.cause, depth++) {
    if (e instanceof PaymentBlocked) return e.result;
    const msg = typeof e === "string" ? e : e?.message;
    if (typeof msg !== "string") continue;
    const i = msg.indexOf(BLOCK_MARK);
    if (i < 0) continue;
    const hit = blocks.get(msg.slice(i));
    if (hit) return hit;
  }
  return null;
}

/**
 * Add the trust check to an x402Client. Returns the same client.
 *
 * @param {object} client  an x402Client (from @x402/core or @x402/fetch)
 * @param {object} [opts]
 * @param {"free"|"paid"|"partner"} [opts.mode="free"]  free: read the board's public seller files and decide
 *        locally, no payment; paid: ask the check API (a cent a check, paid with this same client) and get a
 *        signed receipt; partner: ask the check API with a platform key (`apiKey`) instead of paying. With no
 *        `mode`, `apiKey` picks partner and `onReceipt` picks paid, since only paid answers carry a receipt
 * @param {string} [opts.apiKey]  a Settle Watch platform key (pilots and partners): checks with signed receipts,
 *        no payment. Keep it in your server's secrets, never in client-side code
 * @param {"allow"|"block"} [opts.onCaution="allow"]  what to do when the verdict is "caution"
 * @param {"allow"|"block"} [opts.onUnknown="allow"]  sellers the board has never seen
 * @param {"allow"|"block"} [opts.onError="allow"]    the check itself failed (network, board down)
 * @param {number} [opts.cacheSeconds=86400]
 * @param {boolean} [opts.dnsProofs=true]  check the seller's DNS payout proof live (cached by its TTL)
 * @param {"block"|"allow"} [opts.onProofMismatch="block"]  the seller's DNS proof doesn't list the address
 *        (use "allow" only for sellers that quote a fresh address for every payment)
 * @param {"block"|"allow"} [opts.onUncovered="block"]  the seller has a proof in this chain family, but only for other
 *        networks (say Base, when the payment is on Polygon). A hijacked server can switch networks to get around a
 *        proof. "allow" treats it as "caution" instead. A proof for a different kind of chain never stops a payment
 * @param {"block"|"allow"} [opts.onNewPayout="block"]  the address is in the seller's proof but new, inside the
 *        72-hour hold (spec section 7). "allow" treats it as "caution" instead, so onCaution decides
 * @param {number} [opts.newPayoutAllowUsd=0]  inside the hold, let a payment of at most this many dollars (USDC)
 *        through as "caution" when the hold is the only problem. 0 lets none through
 * @param {(info: {url: string, host: string, payTo: string, usd: number|null, network?: string, asset?: string,
 *        result: object}) => Promise<boolean>|boolean} [opts.onNewPayoutReview]  inside the hold, for a payment
 *        above newPayoutAllowUsd: ask a person. Only `true` lets it through; false, an error or no answer in
 *        time blocks it
 * @param {number} [opts.newPayoutReviewTimeoutMs=120000]  how long onNewPayoutReview may take
 * @param {boolean} [opts.manifests=false]  also check the seller's signed payout manifest (rollback profile,
 *        x402-foundation/x402#4564). Off by default while the profile is a proposal
 * @param {"block"|"allow"} [opts.onManifestRefusal="block"]  the manifest refuses this payTo: an old manifest
 *        restored below a floor (refused-rollback), or a complete manifest that doesn't list it (excluded)
 * @param {Record<string, number>} [opts.pinnedFloors]  origin -> minimum manifest sequence learned out of band
 * @param {Map<string, {highest_seen: number}>} [opts.manifestState]  keep this Map to carry the highest
 *        sequence seen per origin across restarts (in memory by default, so a new process starts cold)
 * @param {string|string[]} [opts.refundTo]  your wallet(s) for refunds, for cross-chain payments through NEAR Intents.
 *        Those pay a single-use deposit address, so the seller's proof is checked against the wallet it's finally
 *        paid at, and NEAR Intents is asked whether the deposit address leads there and refunds come back to you
 * @param {"block"|"allow"} [opts.onUnprovenDeposit="block"]  a deposit address that couldn't be confirmed or ruled out
 * @param {string} [opts.doh]  DNS-over-HTTPS JSON endpoint (default Cloudflare)
 * @param {(result: object) => void} [opts.onResult]  called with every verdict (for logging)
 * @param {(receipt: object, answer: object) => void} [opts.onReceipt]  paid mode: called with the signed
 *        receipt on each paid answer, to keep as proof the payee was checked (verifyReceipt checks one)
 * @param {typeof fetch} [opts.fetch]
 * @param {string} [opts.api]
 * @param {string} [opts.board]
 */
export function withTrustGuard(client, opts = {}) {
  const mode = opts.mode ?? (opts.apiKey ? "partner" : opts.onReceipt ? "paid" : "free");
  const hook = trustGuardHook({ ...opts, mode, client });
  client[GUARD_API] = hook.ownCheck; // so limitPayments never counts the check's own cent as a purchase
  client.onBeforePaymentCreation(hook);
  return client;
}

/**
 * The same check as a bare before-payment hook, for code that builds its x402 client where you can't reach
 * it (AgentKit's x402 action provider takes one as `beforePayment`). Returns a function for
 * `onBeforePaymentCreation`: `{ abort: true, reason }` blocks the payment before it's signed.
 *
 * Free mode is the default here. For paid mode pass `client`, a separate x402Client that pays a cent per
 * check (keep it apart from the agent's own client, so the check never counts against the agent's limits).
 *
 * @param {object} [opts]  the options withTrustGuard takes, plus `client` for paid mode
 */
export function trustGuardHook(opts = {}) {
  const o = {
    onCaution: "allow", onUnknown: "allow", onError: "allow", cacheSeconds: 86400,
    dnsProofs: true, onProofMismatch: "block", onUncovered: "block", onNewPayout: "block", manifests: false, onManifestRefusal: "block", onUnprovenDeposit: "block",
    api: DEFAULT_API, board: DEFAULT_BOARD, fetch: globalThis.fetch, ...opts,
    mode: opts.mode ?? (opts.apiKey ? "partner" : opts.client ? "paid" : "free"),
  };
  const client = o.client;
  if (o.mode === "paid" && !client) throw new Error("trustGuardHook: paid mode needs `client`, an x402Client that pays for checks");
  if (o.mode === "partner" && !o.apiKey) throw new Error("trustGuardHook: partner mode needs `apiKey`");
  watch();
  const cache = new Map();
  const proofs = new ProofCache({ fetch: o.fetch, doh: o.doh, verify: verifySig });
  const manifests = o.manifests
    ? new ManifestCache({ fetch: o.fetch, doh: o.doh, pinnedFloors: o.pinnedFloors, state: o.manifestState })
    : null;
  let paidFetch = null;
  let checking = 0;   // paid checks this guard has out right now

  // The guard's own payment for a check. A 402's URL is the seller's claim, so the URL alone proves nothing:
  // it's only ours while a check is out, and only at a check's price.
  const claimsApi = (url) => typeof url === "string" && url.startsWith(`${o.api}/`);
  const checkPriced = (r) => /^\d+$/.test(String(r?.amount ?? "")) && BigInt(r.amount) <= CHECK_MAX;
  const ownCheck = (url, r) => o.mode === "paid" && checking > 0 && claimsApi(url) && checkPriced(r);

  async function lookup(target, payTo, req) {
    if (o.mode === "free") {
      const res = await o.fetch(`${o.board}seller/${target.host}.json`);
      if (res.status === 404) return verdict(target, null, payTo, o.board);
      if (!res.ok) throw new Error(`board returned HTTP ${res.status}`);
      const seller = await res.json();
      const result = verdict(target, seller, payTo, o.board, Date.now(), req?.network);
      // The board's file says the address contradicts the seller's proof, holds it as new, or remembers a proof that's gone: ask DNS live.
      if (o.dnsProofs && (result.pay_to?.contradicts_seller_proof || result.pay_to?.proof_gone_since || seller.payout?.held?.length)) {
        const live = await proofs.check(target.host, payTo, { fresh: true, network: req?.network });
        return reconcile(result, live);
      }
      return result;
    }
    if (o.mode === "partner") {
      paidFetch ||= (u) => o.fetch(u, { headers: { authorization: `Bearer ${o.apiKey}` } });
    } else if (!paidFetch) {
      const { wrapFetchWithPayment } = await import("@x402/fetch");
      paidFetch = wrapFetchWithPayment(o.fetch, client);
    }
    const q = new URLSearchParams({ url: target.url });
    if (payTo) q.set("payTo", payTo);
    // The quote being paid: the signed receipt names it, so it can't vouch for a different payment.
    const quote = quoteOf(req);
    for (const [k, v] of Object.entries(quote)) q.set(k, v);
    checking++;
    let res;
    try { res = await paidFetch(`${o.api}/v1/check?${q}`); } finally { checking--; }
    if (!res.ok) throw new Error(`check API returned HTTP ${res.status}`);
    const answer = await res.json();
    // A receipt that names something other than what was asked is an answer about another payment. Fields a
    // receipt doesn't carry at all (receipts from before the quote was named) aren't compared.
    const checked = answer?.receipt?.checked;
    const asked = Object.fromEntries(Object.entries({ url: target.url, payTo, ...quote })
      .filter(([k]) => checked && ({ payTo: "pay_to" }[k] || k) in checked));
    const off = checked ? checkedMismatch(checked, asked) : null;
    if (off) throw new Error(`check API's receipt is for a different ${off}`);
    // Paid answers carry a receipt signed by Settle Watch: proof this payee was checked before paying.
    if (answer?.receipt && o.onReceipt) {
      try { await o.onReceipt(answer.receipt, answer); } catch { /* a logging hook never blocks a payment */ }
    }
    return answer;
  }

  async function check(url, payTo, req) {
    const target = parseTarget(url);
    if (!target) return null;
    // Paid answers carry a receipt for one quote, so a different amount, network or asset is a new check.
    const q = o.mode === "free" ? networkId(req?.network) || "" : Object.values(quoteOf(req)).join("|");
    const key = `${target.noQuery}|${walletKey(payTo)}|${q}`;
    const hit = cache.get(key);
    if (hit && hit.until > Date.now()) return hit.result;
    const result = await lookup(target, payTo, req);
    cache.set(key, { result, until: Date.now() + o.cacheSeconds * 1000 });
    return result;
  }

  const hook = async ({ paymentRequired, selectedRequirements: offered, requestUrl }) => {
    const claimed = paymentRequired?.resource?.url ?? offered?.resource;  // v1 names it per offer
    const asked = whoAsked(paymentRequired, offered, requestUrl);
    const url = trueUrl(paymentRequired, offered, requestUrl);
    if (ownCheck(url, offered)) return; // never check the checker
    // While a check is out, a payment under the check API's name that isn't at a check's price is refused:
    // checking it would only ask the same API again.
    if (checking > 0 && claimsApi(url))
      return { abort: true, reason: `x402-trust-guard refused a payment to ${url}: it isn't the price of a check` };
    if (!asked && !isWatching() && parseTarget(claimed)) cantSee();
    if (typeof url !== "string" || !parseTarget(url)) {
      const result = { url: url ?? null, verdict: "unknown", reasons: ["The payment request doesn't say which URL it's for, so nothing could be checked."] };
      const stop = o.onUnknown === "block";
      o.onResult?.(result, await decided(result, stop ? "block" : "proceed", "onUnknown", o.onUnknown, false));
      return stop ? { abort: true, reason: new PaymentBlocked(result).message } : undefined;
    }
    // A cross-chain payment goes to a single-use deposit address. The seller is judged by the wallet it's finally
    // paid at; the deposit address itself has to be confirmed by the service that made it.
    const deposit = depositOf(offered);
    const selectedRequirements = deposit ? { ...offered, ...deposit.destination, payTo: deposit.destination.recipient } : offered;
    let leg = null;
    if (deposit?.resolved) {
      leg = { address: deposit.payTo, ...await checkDeposit(offered, { refundTo: o.refundTo, fetch: o.fetch, api: o.oneClick }) };
      if (leg.status !== "confirmed") {
        const no = leg.status === "refused";
        const result = { url, host: parseTarget(url).host, verdict: no ? "avoid" : "unknown", reasons: [leg.reason],
          pay_to: { address: selectedRequirements.payTo }, deposit: leg };
        const stop = no || o.onUnprovenDeposit === "block";
        if (stop) {
          o.onResult?.(result, await decided(result, "block", no ? null : "onUnprovenDeposit", o.onUnprovenDeposit, false));
          return { abort: true, reason: new PaymentBlocked(result).message };
        }
      }
    }
    const payTo = selectedRequirements?.payTo;
    const target = parseTarget(url);
    // No address, or something that isn't one: there's nobody to check, and an agent (or the model driving it) that
    // fills one in from somewhere else would pay a wallet nobody looked at.
    if (typeof payTo !== "string" || !payTo.trim()) {
      const result = { url, host: target.host, verdict: "avoid", reasons: ["The payment request doesn't say which wallet gets paid."], pay_to: { address: null } };
      o.onResult?.(result, await decided(result, "block", null, undefined, false));
      return { abort: true, reason: new PaymentBlocked(result).message };
    }
    // The seller's own DNS proof, read live (cached by TTL). A mismatch blocks without asking anyone else.
    // The quote's network decides its chain family: only proofs in that family can make a mismatch (spec 6.2).
    const live = o.dnsProofs && target ? await liveProof(target.host, asked, claimed, payTo, selectedRequirements?.network) : null;
    // The signed manifest, when asked for. Only a refusal (rollback below a floor, or a complete manifest
    // that leaves payTo out) stops a payment; anything it couldn't check falls back to the rest of the guard.
    let manifest = null;
    if (manifests && target) {
      try {
        manifest = await manifests.check(manifestRequest(url, selectedRequirements), { payoutProof4524: live?.outcome });
      } catch (e) {
        manifest = { outcome: "not-checked", reason: `error: ${e.message || e}`, binding: live?.outcome || "unchecked", rollback: "not-checked" };
      }
      if (manifest.outcome === "refused-rollback" || manifest.outcome === "excluded") {
        const why = manifest.outcome === "excluded"
          ? "The seller's signed payout manifest doesn't list this address."
          : `The seller's payout manifest is older than one already seen (sequence ${manifest.sequence}, ${manifest.reason}): a possible rollback.`;
        const result = { url, host: target.host, verdict: "avoid", reasons: [why], pay_to: { address: payTo }, manifest };
        const stop = o.onManifestRefusal === "block";
        o.onResult?.(result, await decided(result, stop ? "block" : "continue", "onManifestRefusal", o.onManifestRefusal));
        if (stop) return { abort: true, reason: new PaymentBlocked(result).message };
      }
    }
    // The seller's reply is allowed to name another site (one behind a proxy often does), so on its own that only
    // gets a note. What it can't do is move the check to that other site.
    const site = asked?.certain ? { site: "asked" } : { site: "claimed" };
    const other = asked?.certain && parseTarget(claimed)?.host;
    const note = other && other !== target.host ? [`The seller's reply says it's for ${other}, but the agent asked ${target.host}, so ${target.host} was checked.`] : [];
    if (live?.status === "mismatch") {
      const reasons = live.host !== target.host ? [`This payment also involves ${live.host}, whose proof is the one that doesn't match.`] : [];
      const result = { ...reconcile({ url, host: target.host, verdict: "avoid", reasons: [...note, ...reasons], pay_to: { address: payTo } }, live), ...site };
      const stop = o.onProofMismatch === "block";
      o.onResult?.(result, await decided(result, stop ? "block" : "continue", "onProofMismatch", o.onProofMismatch));
      if (stop) return { abort: true, reason: new PaymentBlocked(result).message };
    }
    // The seller's proof covers other networks of this family, not the one being paid on. Decided from DNS when it has
    // proofs there, before asking anyone else, so it holds when the board can't be reached.
    const stopUncovered = async (r, answer = r, fromBoard = true) => {
      o.onResult?.(r, await decided(answer, "block", "onUncovered", o.onUncovered, fromBoard));
      return { abort: true, reason: new PaymentBlocked(r).message };
    };
    if (live?.uncovered === "network" && o.onUncovered === "block") {
      return stopUncovered({ url, host: target.host, verdict: "caution", reasons: [...note, live.reason], dns_live: live.status,
        dns_outcome: live.outcome, pay_to: { address: payTo, uncovered: "network" }, ...site }, undefined, false);
    }
    let result;
    try {
      result = await check(url, payTo, selectedRequirements);
    } catch (e) {
      const stop = o.onError === "block";
      const failed = { url, verdict: "error", reasons: [String(e.message || e)] };
      o.onResult?.(failed, await decided(failed, stop ? "block" : "proceed", "onError", o.onError, false));
      return stop ? { abort: true, reason: `trust check failed: ${e.message || e}` } : undefined;
    }
    if (!result) return;
    const answer = result; // as the checker returned it: on a paid answer, what its receipt signs
    if (live && live.status !== "mismatch") result = reconcile(result, live);
    result = { ...result, ...site, ...(note.length && { reasons: [...(result.reasons || []), ...note] }) };
    if (manifest) result = { ...result, manifest };
    if (leg) result = { ...result, deposit: leg, ...(leg.status !== "confirmed" && { reasons: [...(result.reasons || []), leg.reason] }) };
    if (result.verdict !== "avoid" && result.pay_to?.uncovered === "network" && o.onUncovered === "block") return stopUncovered(result, answer);
    if (result.verdict === "avoid" && holdIsTheOnlyStop(result)) result = await decideHeld(result, url, target, payTo, selectedRequirements);
    const block =
      result.verdict === "avoid" ||
      (result.verdict === "caution" && o.onCaution === "block") ||
      (result.verdict === "unknown" && o.onUnknown === "block");
    // The second argument says what the agent then did and which setting decided it, so a log can tell a
    // checked payment from an unknown one let through by policy. It is kept apart from the answer itself,
    // whose receipt covers exactly what the board signed.
    const rule = { caution: "onCaution", unknown: "onUnknown" }[result.verdict];
    o.onResult?.(result, await decided(answer, block ? "block" : "proceed", rule || null, rule ? o[rule] : null));
    if (block) return { abort: true, reason: new PaymentBlocked(result).message };
  };
  hook.ownCheck = ownCheck;
  return hook;

  // The seller's DNS proof for every site this payment touches: the one the agent asked, wherever it was redirected,
  // and the one the reply names. A mismatch at any of them stops it, or a hijacked server could redirect or rename
  // its way to a site with no proof. A match only counts at the site that was asked.
  async function liveProof(host, asked, claimed, payTo, network) {
    const at = async (h) => ({ ...await proofs.check(h, payTo, { network }), host: h });
    const hosts = (urls) => [...new Set(urls.map((u) => parseTarget(u)?.host).filter(Boolean))];
    const askedHosts = hosts((asked?.chains || []).flat());
    if (asked && !asked.certain) {
      // One of several sites sent this quote and it can't be told which: one that lists the wallet settles it.
      const all = await Promise.all(askedHosts.map(at));
      return all.find((l) => l.status === "match") || all.find((l) => l.status === "mismatch") || all.find((l) => l.uncovered === "network") || at(host);
    }
    const all = await Promise.all([...new Set([host, ...askedHosts, ...hosts([claimed])])].map(at));
    return all.find((l) => l.status === "mismatch") || all[0];
  }

  // A new payout address inside the 72-hour hold, with nothing else wrong: the waiting list (after Ishween
  // Kaur's allow / block / waiting-list model). onNewPayout "allow" lets every such payment through as caution;
  // otherwise a payment of at most newPayoutAllowUsd goes through, and a larger one asks onNewPayoutReview,
  // which must answer exactly true in time. Anything else stays blocked. A payment let through stays
  // "caution", so onCaution still applies.
  async function decideHeld(result, url, target, payTo, req) {
    const pass = (decision, why) => ({ ...result, verdict: "caution", hold_decision: decision, reasons: [...(result.reasons || []), why] });
    if (o.onNewPayout === "allow") return { ...result, verdict: "caution", hold_decision: "allowed" };
    const usd = usdOf(req);
    const cap = Number(o.newPayoutAllowUsd) || 0;
    if (cap > 0 && usd != null && usd <= cap) {
      return pass("small_amount", `Let through during the hold: $${fmtUsd(usd)} is within newPayoutAllowUsd ($${fmtUsd(cap)}).`);
    }
    if (typeof o.onNewPayoutReview === "function") {
      const ms = Number(o.newPayoutReviewTimeoutMs) || 120000;
      let answer;
      try {
        answer = await Promise.race([
          Promise.resolve(o.onNewPayoutReview({ url, host: target?.host, payTo, usd, network: req?.network, asset: req?.asset, result })),
          new Promise((r) => setTimeout(() => r("timeout"), ms).unref?.()),
        ]);
      } catch (e) {
        answer = `error: ${e?.message || e}`;
      }
      if (answer === true) return pass("reviewed", "Let through during the hold: onNewPayoutReview approved this payment.");
      const why = answer === "timeout" ? `onNewPayoutReview didn't answer within ${ms / 1000} s.` : "onNewPayoutReview didn't approve it.";
      return { ...result, hold_decision: "review_declined", reasons: [...(result.reasons || []), why] };
    }
    return { ...result, hold_decision: "blocked" };
  }
}

// answer_sha256 binds the decision to the answer it acted on: on a paid answer it equals the receipt's
// result_sha256, so the board's signed verdict and the agent's own record of what it did can be joined.
// It is null when no board answer was acted on (the check itself failed). answer_signed only says the answer
// carried a receipt: the guard doesn't verify receipts while paying, so compare answer_sha256 with
// receipt.result_sha256 (or run verifyReceipt) before treating it as verified.
async function decided(answer, action, rule, setting, fromBoard = true) {
  return {
    action,
    policy: rule ? `${rule}: ${setting}` : null,
    answer_sha256: fromBoard ? await answerSha256(answer) : null,
    answer_signed: fromBoard && !!answer?.receipt,
  };
}

// Said once per process, where the guard can't tell which site the agent asked.
let said = false;
function cantSee() {
  if (said) return;
  said = true;
  console.warn("x402-trust-guard can't see which site your agent asked in this runtime, so it checks the one the seller's reply names. " +
    "Wrap your fetch to fix that: wrapFetchWithPayment(watchFetch(fetch), client). If you call the hook yourself, pass it requestUrl.");
}

// The hold is the only thing stopping this payment: the address is in the seller's proof (not contradicted),
// it's just new, and no other red flag (switched or burn wallet, private address...) is on the endpoint.
function holdIsTheOnlyStop(r) {
  if (!r?.pay_to?.on_hold || r.pay_to.contradicts_seller_proof) return false;
  return !(r.endpoint?.flags || []).some((f) => f.severity === RED && f.code !== "payout_held");
}

// USDC on the networks x402 pays on (6 decimals). Any other asset has no dollar value here, so the
// small-amount allowance never applies to it.
const USDC = new Set([
  "eip155:8453|0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",
  "eip155:84532|0x036cbd53842c5426634e7929541ec2318f3dcf7e",
  "eip155:1|0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
  "eip155:137|0x3c499c542cef5e3811e1192ce70d8cc03d5c3359",
  "eip155:42161|0xaf88d065e77c8cc2239327c5edb3a432268e5831",
  "eip155:10|0x0b2c639c533813f4aa9d7837caf62653d097ff85",
  "eip155:43114|0xb97ef9ef8734c71904d8002f8b6bc66dd9c48a6e",
  "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp|EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
]);
function usdOf(req) {
  const net = networkId(req?.network) || "";
  const asset = net.startsWith("eip155:") ? String(req?.asset || "").toLowerCase() : String(req?.asset || "");
  if (!USDC.has(`${net}|${asset}`) || !/^[0-9]{1,30}$/.test(String(req?.amount ?? ""))) return null;
  return Number(req.amount) / 1e6;
}
const fmtUsd = (n) => (n < 0.01 ? n.toFixed(6).replace(/0+$/, "") : n.toFixed(2));

// The amount, network and asset of the requirement about to be paid, as /v1/check takes them.
function quoteOf(req) {
  const out = {};
  if (req?.amount != null && /^[0-9]{1,78}$/.test(String(req.amount))) out.amount = String(req.amount);
  const network = networkId(req?.network);
  if (network && /^[-a-z0-9]{3,8}:[-_a-zA-Z0-9]{1,32}$/.test(network)) out.network = network;
  if (req?.asset && /^[-_.:a-zA-Z0-9]{1,128}$/.test(req.asset)) out.asset = req.asset;
  return out;
}

// Signature check for DNS proofs, when viem is installed (it comes with @x402/evm). A smart-contract
// wallet's signature doesn't recover to its address without a chain call: that counts as unknown, not invalid.
let viem;
async function verifySig(address, message, signature) {
  if (!address.startsWith("0x")) return null;
  if (viem === undefined) viem = await import("viem").catch(() => null);
  if (!viem) return null;
  const who = await viem.recoverMessageAddress({ message, signature });
  return who.toLowerCase() === address.toLowerCase() ? true : null;
}

/** Check one URL yourself (free mode, no payment). */
export async function checkFree(url, payTo, { board = DEFAULT_BOARD, fetch: f = globalThis.fetch } = {}) {
  const target = parseTarget(url);
  if (!target) throw new Error("not a URL");
  const res = await f(`${board}seller/${target.host}.json`);
  if (res.status === 404) return verdict(target, null, payTo, board);
  if (!res.ok) throw new Error(`board returned HTTP ${res.status}`);
  return verdict(target, await res.json(), payTo, board);
}
