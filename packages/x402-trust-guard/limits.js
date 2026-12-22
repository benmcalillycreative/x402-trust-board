// Two buyer-side fixes from Ishween Kaur's "6 Attacks on x402 Payments" talk. Neither needs the board
// or a network call; both are plain rules the client enforces before it signs.
//
//   limitPayments(client, { perTurn: 1 })  one purchase per agent turn. A seller's reply that talks the
//       agent into buying a "premium version" can't make it pay twice: the second payment is refused
//       even if the model decides to make it.
//   reusePaymentOnRetry(client)  if a paid request dies before the seller answers (timeout, dropped
//       connection), a retry of the same purchase sends the same signed payment instead of signing a new
//       one. The payment's nonce can only settle once, so a retry can't turn into a second charge.
//   limitSpending(client, { max: "5000000" })  a rolling money limit (here $5 a day) that treats a signature
//       like a hold on a card: it counts from the moment it's signed for as long as it can be collected.
//       (After PayAgentic's point that a week-long Circle Gateway signature is still owed next Tuesday.)

import { USDC } from "./expect.js";

/** Set by withTrustGuard: (url, requirements) => whether this is its own one-cent check, never a purchase. */
export const GUARD_API = Symbol.for("x402-trust-guard.api");

function exempted(client, exempt, url, requirements) {
  if (!url) return false;
  return exempt.some((p) => p && url.startsWith(p)) || !!client[GUARD_API]?.(url, requirements);
}

/**
 * Allow at most `perTurn` purchases until `newTurn()` is called. A payment that couldn't be signed gives its
 * slot back. One that was sent keeps it, even if the seller answers "refused" or "didn't settle", since the
 * seller still holds a signature it can settle.
 *
 * Register it after withTrustGuard, so a payment the trust check blocks never takes a slot.
 *
 * @param {object} client  an x402Client
 * @param {object} [opts]
 * @param {number} [opts.perTurn=1]
 * @param {string[]} [opts.exempt]  URL prefixes that never count (the guard's own checks are exempt already).
 *        A 402's URL is the seller's claim, so only list one when expectPurchase holds payments to the URL asked for
 * @param {boolean} [opts.returnSlotOnRefusal=false]  give the slot back when the seller answers a payment
 *        with a fresh 402 or a failed settlement (trusts the seller's word that nothing was charged)
 * @param {(info: {url: string, used: number, perTurn: number}) => void} [opts.onBlocked]
 */
export function limitPayments(client, opts = {}) {
  const perTurn = opts.perTurn ?? 1;
  const exempt = opts.exempt || [];
  let used = 0;

  client.onBeforePaymentCreation(async ({ paymentRequired, selectedRequirements }) => {
    const url = paymentRequired?.resource?.url;
    if (exempted(client, exempt, url, selectedRequirements)) return;
    if (used >= perTurn) {
      opts.onBlocked?.({ url, used, perTurn });
      return { abort: true, reason: `x402-trust-guard: already made ${used} of ${perTurn} allowed payment(s) this turn; ` +
        `refused a payment to ${url}. Call newTurn() when the agent starts its next task.` };
    }
    used++;
  });
  // Signing failed after the slot was taken: nothing was paid.
  client.onPaymentCreationFailure(async ({ paymentRequired, selectedRequirements }) => {
    if (!exempted(client, exempt, paymentRequired?.resource?.url, selectedRequirements)) used = Math.max(0, used - 1);
  });
  // Once a signed payment has left, the slot stays used even if the seller answers with a fresh 402 or says
  // settlement failed: the seller holds a signature it can still settle, and "that didn't go through, pay
  // again" is how a seller collects twice. (reusePaymentOnRetry makes the retry resend that same payment.)
  // Pass returnSlotOnRefusal: true for the old behaviour.
  if (opts.returnSlotOnRefusal) {
    client.onPaymentResponse(async ({ paymentPayload, settleResponse, paymentRequired }) => {
      if (exempted(client, exempt, paymentPayload?.resource?.url, paymentPayload?.accepted)) return;
      if (paymentRequired || settleResponse?.success === false) used = Math.max(0, used - 1);
    });
  }

  return {
    /** Start a new turn: the agent may make `perTurn` purchases again. */
    newTurn() { used = 0; },
    /** Run `fn` as one turn. */
    async turn(fn) { used = 0; return fn(); },
    get used() { return used; },
    get remaining() { return Math.max(0, perTurn - used); },
  };
}

/**
 * Retries of a purchase whose outcome is unknown reuse the payment already signed for it.
 *
 * Until a receipt says the payment settled, a retry of the same purchase resends the payment already
 * signed: after a dropped connection, a timeout, a fresh 402 or a "settlement failed". The seller holds that
 * signature either way, so signing a second one could only ever charge twice. A reused payment is only sent while it is still valid (the requirement's
 * maxTimeoutSeconds, and the authorization's validBefore when there is one), capped at `maxSeconds`.
 *
 * One side effect: a seller that answers a successful payment without a receipt leaves it pending, so a
 * second, deliberate purchase of the same thing within that window resends the first payment. The seller
 * refuses it as already used (no double charge), and the purchase after that is signed fresh.
 *
 * @param {object} client  an x402Client
 * @param {object} [opts]
 * @param {number} [opts.maxSeconds=300]
 */
export function reusePaymentOnRetry(client, opts = {}) {
  const maxSeconds = opts.maxSeconds ?? 300;
  const pending = new Map(); // purchase key -> { payload, until }
  const original = client.createPaymentPayload.bind(client);

  const keyOf = (pr) => JSON.stringify([pr?.x402Version, pr?.resource?.url,
    (pr?.accepts || []).map((a) => [a.scheme, a.network, String(a.asset).toLowerCase(), String(a.amount),
      String(a.payTo).toLowerCase()])]);

  function validUntil(payload) {
    const seconds = Math.min(maxSeconds, Number(payload?.accepted?.maxTimeoutSeconds) || 60);
    let until = Date.now() + seconds * 1000;
    const before = Number(payload?.payload?.authorization?.validBefore);
    if (before) until = Math.min(until, before * 1000 - 5000);
    return until;
  }

  client.createPaymentPayload = async (paymentRequired) => {
    const now = Date.now();
    for (const [k, v] of pending) if (v.until <= now) pending.delete(k);
    const key = keyOf(paymentRequired);
    const hit = pending.get(key);
    if (hit) { hit.sends++; return hit.payload; }
    const payload = await original(paymentRequired);
    pending.set(key, { payload, until: validUntil(payload), sends: 1 });
    return payload;
  };

  // Only a receipt saying it settled closes the purchase. A fresh 402 or a failed settlement leaves the
  // signed payment pending: the seller may still settle it, so a retry resends it rather than signing a
  // second one (the nonce settles at most once).
  // A payment already resent once and still refused is one the seller won't take (used, or invalid): the
  // purchase after that is signed fresh rather than resending it until it expires.
  client.onPaymentResponse(async ({ paymentPayload, settleResponse, paymentRequired }) => {
    for (const [k, v] of pending) {
      if (v.payload !== paymentPayload) continue;
      if (settleResponse?.success === true || (paymentRequired && v.sends >= 2)) pending.delete(k);
    }
  });

  return client;
}

const lower = (x) => String(x ?? "").toLowerCase();
const wholeAmount = (x) => (/^\d+$/.test(String(x ?? "")) ? BigInt(String(x)) : null);

/** When a signed payment stops being collectable, in ms: what was signed, else what the seller asked for. */
function collectableUntil(payload, requirements, now) {
  const p = payload?.payload;
  const signed = Number(p?.authorization?.validBefore ?? p?.permit2Authorization?.deadline);
  if (Number.isFinite(signed) && signed > 0) return signed * 1000;
  const asked = Number(requirements?.maxTimeoutSeconds);
  return now + (Number.isFinite(asked) && asked > 0 ? asked : 600) * 1000;
}
const nonceOf = (payload) => {
  const n = payload?.payload?.authorization?.nonce ?? payload?.payload?.permit2Authorization?.nonce;
  return n == null ? null : lower(n);
};

/**
 * Cap what an agent can owe over a rolling window, counting signatures that are still out.
 *
 * Every payment counts from the moment it's signed. Once a receipt says it settled, it's ordinary spend and
 * drops off `windowSeconds` later. Without a receipt it stays on hold for as long as the signature can be
 * collected (a week for Circle Gateway), however short the window is, so a daily limit can't hand out the same
 * money again while last Tuesday's signature is still good.
 *
 * The guard's own one-cent checks count too, but are never refused, so a nearly used-up limit can't switch the
 * trust check off.
 * The limit lives in memory. Holds can outlast the process, so save `state()` (or use `onChange`) and pass it
 * back as `state` when the agent starts again. Register it last, so a payment another rule refuses never
 * takes a hold.
 *
 * @param {object} client  an x402Client
 * @param {object} opts
 * @param {string|number|bigint} opts.max  the limit, in the asset's base units (USDC: 1e6 = $1)
 * @param {number} [opts.windowSeconds=86400]
 * @param {Record<string,string>|string[]} [opts.assets]  assets the limit is counted in, all worth the same per
 *        base unit (default: USDC on Base and Base Sepolia). A payment in anything else is refused.
 * @param {boolean} [opts.trustReceipts=true]  end a hold when the seller's receipt says the payment settled.
 *        false keeps every hold until its signature expires, whatever the seller says.
 * @param {Array<object>} [opts.state]  a saved `state()`
 * @param {(state: Array<object>) => void} [opts.onChange]  called after every change, to save the state
 * @param {(info: {url: string, amount: bigint|null, held: bigint, spent: bigint, max: bigint, reason: string}) => void} [opts.onBlocked]
 */
export function limitSpending(client, opts = {}) {
  const max = wholeAmount(opts.max);
  if (max == null) throw new TypeError("x402-trust-guard: limitSpending needs `max`, a whole number of base units (USDC: 1000000 = $1)");
  const windowSeconds = opts.windowSeconds ?? 86400;
  if (!(Number(windowSeconds) > 0)) throw new TypeError("x402-trust-guard: limitSpending's `windowSeconds` must be above zero");
  const windowMs = Number(windowSeconds) * 1000;
  const trustReceipts = opts.trustReceipts ?? true;
  const assets = opts.assets ?? USDC;
  const counted = (r) => (Array.isArray(assets) ? assets.map(lower) : [lower(assets[r?.network])])
    .filter(Boolean).includes(lower(r?.asset));

  // { amount, at, until, settled, nonce }: `at` is when it was signed, or settled once it has.
  let entries = (opts.state || []).map((e) => {
    const amount = wholeAmount(e?.amount), at = Number(e?.at), until = Number(e?.until);
    // A saved hold that can't be read must not quietly turn into room to spend.
    if (amount == null || !Number.isFinite(at) || !Number.isFinite(until))
      throw new TypeError("x402-trust-guard: limitSpending was given a saved state it can't read");
    return { amount, at, until, settled: e.settled === true, nonce: e.nonce ?? null };
  });
  const signing = new WeakMap();  // requirements -> holds taken for a signature that isn't made yet
  const signed = new WeakMap();   // payment payload -> its entry

  const countsUntil = (e) => (e.settled ? e.at + windowMs : Math.max(e.until, e.at + windowMs));
  const prune = () => { const now = Date.now(); entries = entries.filter((e) => countsUntil(e) > now); };
  const sum = (f) => entries.filter(f).reduce((a, e) => a + e.amount, 0n);
  const held = () => { prune(); return sum((e) => !e.settled); };
  const spent = () => { prune(); return sum((e) => e.settled); };
  const state = () => { prune(); return entries.map((e) => ({ ...e, amount: String(e.amount) })); };
  const changed = () => opts.onChange?.(state());

  client.onBeforePaymentCreation(async ({ paymentRequired, selectedRequirements: r }) => {
    const url = paymentRequired?.resource?.url;
    const amount = wholeAmount(r?.amount ?? r?.maxAmountRequired);
    const h = held(), s = spent();
    const reason = amount == null ? "its amount isn't a whole number" :
      client[GUARD_API]?.(url, r) ? null :
      !counted(r) ? `asset ${r?.asset} on ${r?.network} isn't one this spending limit counts` :
      h + s + amount > max ? `it asks ${amount}, and ${s} spent plus ${h} still collectable leaves ${h + s > max ? 0n : max - h - s} of ${max}` : null;
    if (reason) {
      opts.onBlocked?.({ url, amount, held: h, spent: s, max, reason });
      return { abort: true, reason: `x402-trust-guard: spending limit refused a payment to ${url}: ${reason}` };
    }
    // Held before signing, so two purchases at once can't both use the same room.
    const now = Date.now();
    const e = { amount, at: now, until: collectableUntil(null, r, now), settled: false, nonce: null };
    entries.push(e);
    signing.set(r, [...(signing.get(r) || []), e]);
    changed();
  });
  const take = (r) => { const list = signing.get(r); return list?.shift(); };

  client.onAfterPaymentCreation(async ({ selectedRequirements: r, paymentPayload }) => {
    const e = take(r);
    if (!e) return;
    e.at = Date.now();
    e.until = collectableUntil(paymentPayload, r, e.at);
    e.nonce = nonceOf(paymentPayload);
    if (!entries.includes(e)) entries.push(e);   // a signature that took longer than the hold
    if (paymentPayload && typeof paymentPayload === "object") signed.set(paymentPayload, e);
    changed();
  });
  // Nothing was signed: give the money back.
  client.onPaymentCreationFailure(async ({ selectedRequirements: r }) => {
    const e = take(r);
    if (!e) return;
    entries = entries.filter((x) => x !== e);
    changed();
  });
  client.onPaymentResponse(async ({ paymentPayload, settleResponse }) => {
    if (!trustReceipts || settleResponse?.success !== true) return;
    const nonce = nonceOf(paymentPayload);
    const e = signed.get(paymentPayload) || (nonce && entries.find((x) => x.nonce === nonce));
    if (!e || e.settled) return;
    e.settled = true;
    e.at = Date.now();
    changed();
  });

  return {
    /** Signed and still collectable (or signed within the window with no receipt). */
    get held() { return held(); },
    /** Settled within the window. */
    get spent() { return spent(); },
    get remaining() { const u = held() + spent(); return u > max ? 0n : max - u; },
    /** Plain JSON to save, and pass back as `state`. */
    state,
  };
}
