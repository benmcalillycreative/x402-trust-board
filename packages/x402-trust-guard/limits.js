// Two buyer-side fixes from Ishween Kaur's "6 Attacks on x402 Payments" talk. Neither needs the board
// or a network call; both are plain rules the client enforces before it signs.
//
//   limitPayments(client, { perTurn: 1 })  one purchase per agent turn. A seller's reply that talks the
//       agent into buying a "premium version" can't make it pay twice: the second payment is refused
//       even if the model decides to make it.
//   reusePaymentOnRetry(client)  if a paid request dies before the seller answers (timeout, dropped
//       connection), a retry of the same purchase sends the same signed payment instead of signing a new
//       one. The payment's nonce can only settle once, so a retry can't turn into a second charge.

/** Set by withTrustGuard: the check API's URL, whose own one-cent payments never count as purchases. */
export const GUARD_API = Symbol.for("x402-trust-guard.api");

function exempted(client, exempt, url) {
  if (!url) return false;
  return [...exempt, client[GUARD_API]].filter(Boolean).some((p) => url.startsWith(p));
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
 * @param {string[]} [opts.exempt]  URL prefixes that never count (the Settle Watch check API is exempt already)
 * @param {boolean} [opts.returnSlotOnRefusal=false]  give the slot back when the seller answers a payment
 *        with a fresh 402 or a failed settlement (trusts the seller's word that nothing was charged)
 * @param {(info: {url: string, used: number, perTurn: number}) => void} [opts.onBlocked]
 */
export function limitPayments(client, opts = {}) {
  const perTurn = opts.perTurn ?? 1;
  const exempt = opts.exempt || [];
  let used = 0;

  client.onBeforePaymentCreation(async ({ paymentRequired }) => {
    const url = paymentRequired?.resource?.url;
    if (exempted(client, exempt, url)) return;
    if (used >= perTurn) {
      opts.onBlocked?.({ url, used, perTurn });
      return { abort: true, reason: `x402-trust-guard: already made ${used} of ${perTurn} allowed payment(s) this turn; ` +
        `refused a payment to ${url}. Call newTurn() when the agent starts its next task.` };
    }
    used++;
  });
  // Signing failed after the slot was taken: nothing was paid.
  client.onPaymentCreationFailure(async ({ paymentRequired }) => {
    if (!exempted(client, exempt, paymentRequired?.resource?.url)) used = Math.max(0, used - 1);
  });
  // Once a signed payment has left, the slot stays used even if the seller answers with a fresh 402 or says
  // settlement failed: the seller holds a signature it can still settle, and "that didn't go through, pay
  // again" is how a seller collects twice. (reusePaymentOnRetry makes the retry resend that same payment.)
  // Pass returnSlotOnRefusal: true for the old behaviour.
  if (opts.returnSlotOnRefusal) {
    client.onPaymentResponse(async ({ paymentPayload, settleResponse, paymentRequired }) => {
      if (exempted(client, exempt, paymentPayload?.resource?.url)) return;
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
