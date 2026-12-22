// Cross-chain payments through NEAR Intents (x402's scheme_exact_nearintents.md). The payTo in the final 402 is a
// single-use deposit address, so it can never be in the seller's payout proof. What the proof can speak for is
// extra.destination.recipient, the wallet the seller is paid at on its own chain.
//
// That name alone is worth nothing: a hacked server can put the seller's real wallet in `destination` and its own
// address in `payTo`, and x402 clients that don't know the label sign a plain payment to payTo all the same. So the
// link between the two is read from 1Click, the service that allocated the address and holds the money until it's
// delivered. Its status endpoint is public and needs no key.
//
// The refund address matters just as much. A quote that pays the seller but refunds someone else can be made to
// fail on purpose, so an address is confirmed only when refunds go to a wallet the buyer named.

export const ONE_CLICK = "https://1click.chaindefuser.com";
export const UNRESOLVED = "x402:unresolved";   // the first 402: no address yet, so nothing can be paid

const CHAINS = { eth: "eip155:1", op: "eip155:10", bsc: "eip155:56", gnosis: "eip155:100", pol: "eip155:137", base: "eip155:8453",
  arb: "eip155:42161", avax: "eip155:43114", sol: "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp" };
const MAX_FEE_BPS = 500;   // 5%
const EVM = /^0x[0-9a-fA-F]{40}$/;
const same = (a, b) => typeof a === "string" && typeof b === "string" && a !== "" && (EVM.test(a) && EVM.test(b) ? a.toLowerCase() === b.toLowerCase() : a === b);
const whole = (x) => (/^\d{1,78}$/.test(String(x ?? "")) ? BigInt(String(x)) : null);

/**
 * The cross-chain part of a payment requirement, or null when it isn't one. Every label the scheme requires has to
 * be there; anything less is judged as an ordinary payment to payTo.
 */
export function depositOf(req) {
  const e = req?.extra, d = e?.destination;
  if (req?.scheme !== "exact" || e?.assetDeliveryMethod !== "near-intents" || e.assetTransferMethod !== "transaction-proof" ||
    e.bindingMode !== "instrument" || !d || typeof d !== "object") return null;
  if (![d.recipient, d.network, d.asset, d.amount].every((x) => typeof x === "string" && x)) return null;
  return { payTo: req.payTo, memo: e.depositMemo ?? null, resolved: req.payTo !== UNRESOLVED,
    destination: { recipient: d.recipient, network: d.network, asset: d.asset, amount: d.amount } };
}

let tokens;   // 1Click's asset list, kept for an hour
async function tokenFor(assetId, get, api) {
  if (!tokens || tokens.api !== api || tokens.until < Date.now()) {
    const res = await get(`${api}/v0/tokens`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    tokens = { api, until: Date.now() + 3600_000, list: new Map((await res.json()).map((t) => [t.assetId, t])) };
  }
  const t = tokens.list.get(assetId);
  return t?.contractAddress && CHAINS[t.blockchain] ? { network: CHAINS[t.blockchain], asset: t.contractAddress } : null;
}

/** A cross-chain entry that has no address yet. Signing for it asks for a quote; nothing can be paid with it. */
export const quoteOnly = (req) => depositOf(req)?.resolved === false;

/**
 * Does this deposit address really pay the seller's wallet? Asks 1Click.
 *   confirmed   it pays destination.recipient, refunds go to one of `refundTo`, and it hasn't been used
 *   refused     1Click says otherwise (another recipient or refund address, already used, wrong amount...), or it has
 *               never heard of the address
 *   unproven    couldn't be settled either way: 1Click didn't answer, or `refundTo` wasn't given
 *
 * @param {object} req  the payment requirement about to be paid (the quoted one)
 * @param {{ refundTo?: string|string[], fetch?: typeof fetch, api?: string, now?: () => number, retryMs?: number }} [opts]
 *        refundTo: the wallet(s) you gave for refunds
 * @returns {Promise<{ status: "confirmed"|"refused"|"unproven", reason: string }>}
 */
export async function checkDeposit(req, { refundTo, fetch: f = globalThis.fetch, api = ONE_CLICK, now = Date.now, retryMs = 1500 } = {}) {
  const dep = depositOf(req);
  const unproven = (reason) => ({ status: "unproven", reason });
  const refused = (reason) => ({ status: "refused", reason });
  if (!dep) return unproven("This isn't a NEAR Intents payment.");
  if (!dep.resolved) return unproven("No deposit address has been given yet.");
  const get = (url) => f(url, { redirect: "error", headers: { accept: "application/json" }, signal: AbortSignal.timeout(10_000) });
  const query = new URLSearchParams({ depositAddress: String(dep.payTo), ...(dep.memo != null && { depositMemo: String(dep.memo) }) });
  let s, from, to;
  try {
    let res = await get(`${api}/v0/status?${query}`);
    // The address was made seconds ago, so give the service one more chance to know it.
    if (res.status === 404) { await new Promise((r) => setTimeout(r, retryMs)); res = await get(`${api}/v0/status?${query}`); }
    if (res.status === 404) return refused("NEAR Intents doesn't know this deposit address.");
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    s = await res.json();
    const r = s?.quoteResponse?.quoteRequest;
    if (!r || !s.quoteResponse.quote) throw new Error("an answer without the quote");
    [from, to] = [await tokenFor(r.originAsset, get, api), await tokenFor(r.destinationAsset, get, api)];
  } catch (e) {
    return unproven(`NEAR Intents couldn't be asked about this deposit address (${e?.message || e}).`);
  }
  const { quoteRequest: r, quote: q } = s.quoteResponse, d = dep.destination;
  if (!same(q.depositAddress, dep.payTo) || (q.depositMemo ?? null) !== dep.memo) return refused("NEAR Intents answered for a different deposit address.");
  if (!same(r.recipient, d.recipient) || r.recipientType !== "DESTINATION_CHAIN") return refused(`This deposit address pays ${r.recipient}, not the wallet the seller named.`);
  if (s.status !== "PENDING_DEPOSIT") return refused(`This deposit address has already been used (${s.status}).`);
  if (!(Date.parse(r.deadline) > now())) return refused("This deposit address has expired.");
  if (r.swapType !== "EXACT_OUTPUT" || r.depositType !== "ORIGIN_CHAIN" || r.refundType !== "ORIGIN_CHAIN" || String(r.amount) !== d.amount)
    return refused("NEAR Intents was given different terms from the ones the seller quotes.");
  const amount = whole(req.amount), least = whole(q.minAmountIn), most = whole(q.amountIn);
  if (amount == null || least == null || most == null || amount < least || amount > most)
    return refused(`The seller asks for ${req.amount}, but this deposit address was set up for ${q.amountIn}.`);
  // App fees come out of what the buyer sends and go to whoever set up the quote.
  const fee = (r.appFees || []).reduce((sum, x) => sum + Number(x?.fee), 0);
  if (!(fee <= MAX_FEE_BPS)) return refused(`${fee / 100}% of this payment would go to someone else as fees.`);
  // Set up to pay someone in a way this check doesn't understand.
  if (r.virtualChainRecipient || r.virtualChainRefundRecipient || r.customRecipientMsg) return unproven("This quote uses routing options that can't be checked.");
  if (!from || !to) return unproven("The tokens in this quote couldn't be matched to their chains.");
  if (from.network !== req.network || !same(from.asset, req.asset)) return refused("This deposit address expects a different token or chain from the one the seller asks for.");
  if (to.network !== d.network || !same(to.asset, d.asset)) return refused("This deposit address delivers a different token or chain from the one the seller named.");
  const mine = [refundTo ?? []].flat();
  if (!mine.length) return unproven(`Refunds from this deposit address go to ${r.refundTo}. Pass \`refundTo\` so the guard can tell whether that's you.`);
  if (!mine.some((a) => same(a, r.refundTo))) return refused(`Refunds from this deposit address go to ${r.refundTo}, not to you.`);
  return { status: "confirmed", reason: "NEAR Intents confirms this deposit address pays the seller's wallet and refunds go to you." };
}
