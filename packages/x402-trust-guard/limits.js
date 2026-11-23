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
 * Allow at most `perTurn` purchases until `newTurn()` is called. A payment that is created but then
 * refused by the seller or fails to settle gives its slot back; one that may have gone through doesn't.
 *
 * Register it after withTrustGuard, so a payment the trust check blocks never takes a slot.
 *
 * @param {object} client  an x402Client
 * @param {object} [opts]
 * @param {number} [opts.perTurn=1]
 * @param {string[]} [opts.exempt]  URL prefixes that never count (the Settle Watch check API is exempt already)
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
  // The seller refused the payment (402 again) or settlement failed: nothing was charged.
  client.onPaymentResponse(async ({ paymentPayload, settleResponse, paymentRequired }) => {
    if (exempted(client, exempt, paymentPayload?.resource?.url)) return;
    if (paymentRequired || settleResponse?.success === false) used = Math.max(0, used - 1);
  });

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
 * "Unknown" means the paid request never came back with an answer about the payment: no receipt
 * (PAYMENT-RESPONSE) and no fresh 402. Once the seller answers either way, the next purchase of the same
 * thing is signed fresh. A reused payment is only sent while it is still valid (the requirement's
 * maxTimeoutSeconds, and the authorization's validBefore when there is one), capped at `maxSeconds`.
 *
 * One side effect: a seller that answers a successful payment without a receipt leaves it "unknown",
 * so a second, deliberate purchase of the same thing within that window resends the first payment.
 * The seller refuses it as already used (no double charge), and the purchase after that is signed fresh.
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
    if (hit) return hit.payload;
    const payload = await original(paymentRequired);
    pending.set(key, { payload, until: validUntil(payload) });
    return payload;
  };

  // The seller answered about this payment: its outcome is known, so the next purchase is a new one.
  client.onPaymentResponse(async ({ paymentPayload, settleResponse, paymentRequired }) => {
    if (!settleResponse && !paymentRequired) return;
    for (const [k, v] of pending) if (v.payload === paymentPayload) pending.delete(k);
  });

  return client;
}
