// Cross-chain payments through NEAR Intents: the seller's proof is checked against the wallet it's finally paid at,
// and the single-use deposit address against what 1Click says. The 1Click answer below is a real one (2026-12-22, a
// quote that was never paid), trimmed to the fields that matter.
import { test } from "node:test";
import assert from "node:assert/strict";
import { x402Client } from "@x402/fetch";
import { ExactEvmScheme } from "@x402/evm/exact/client";
import { privateKeyToAccount } from "viem/accounts";
import { withTrustGuard, limitPayments, limitSpending, expectPurchase, checkDeposit, depositOf } from "../index.js";

const BUYER = "0x19E7E376E7C213B7E7e7e46cc70A5dD086DAff2A", SELLER = "0x" + "a1".repeat(20), THIEF = "0x" + "dd".repeat(20);
const DEPOSIT = "0xBC6B62C986b73B12E286522649380D782D6D67FB";
const ARB = "0xaf88d065e77c8cC2239327C5EDb3A432268e5831", BASE = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913";
const id = (chain, a) => `nep141:${chain}-${a.toLowerCase()}.omft.near`;
const TOKENS = [{ assetId: id("arb", ARB), blockchain: "arb", contractAddress: ARB.toLowerCase() },
  { assetId: id("base", BASE), blockchain: "base", contractAddress: BASE.toLowerCase() }, { assetId: "nep141:wrap.near", blockchain: "near" }];
const answer = (r = {}, q = {}, status = "PENDING_DEPOSIT") => ({ status, quoteResponse: {
  quoteRequest: { dry: false, swapType: "EXACT_OUTPUT", depositMode: "SIMPLE", slippageTolerance: 50, originAsset: id("arb", ARB), depositType: "ORIGIN_CHAIN",
    destinationAsset: id("base", BASE), amount: "1000000", refundTo: BUYER, refundType: "ORIGIN_CHAIN", recipient: SELLER, recipientType: "DESTINATION_CHAIN",
    deadline: new Date(Date.now() + 600_000).toISOString(), appFees: [], virtualChainRecipient: null, virtualChainRefundRecipient: null, ...r },
  quote: { amountIn: "1007745", minAmountIn: "1002706", amountOut: "1000000", depositAddress: DEPOSIT, ...q } } });
const entry = (over = {}, extra = {}, dest = {}) => ({ scheme: "exact", network: "eip155:42161", amount: "1007745", asset: ARB, payTo: DEPOSIT, maxTimeoutSeconds: 300, ...over,
  extra: { name: "USD Coin", version: "2", assetTransferMethod: "transaction-proof", bindingMode: "instrument", assetDeliveryMethod: "near-intents", paymentFlow: "upfront",
    destination: { network: "eip155:8453", asset: BASE, amount: "1000000", recipient: SELLER, ...dest }, ...extra } });

/** 1Click, the seller's DNS (null: no proof) and an empty board. */
function world({ status = () => answer(), proof = SELLER } = {}) {
  const asked = [];
  const f = async (input) => {
    const u = new URL(String(input));
    if (u.hostname === "1click.chaindefuser.com") {
      if (u.pathname === "/v0/tokens") return Response.json(TOKENS);
      asked.push(Object.fromEntries(u.searchParams));
      const s = status(asked.length);
      return s === 404 || s === 500 ? new Response("{}", { status: s }) : Response.json(s);
    }
    if (u.hostname === "cloudflare-dns.com") return Response.json(proof && u.searchParams.get("name") === "_x402-payto.shop.example"
      ? { Status: 0, Answer: [{ type: 16, TTL: 300, data: `"v=x402payto1; a=${proof}"` }] } : { Status: 3 });
    return new Response("{}", { status: 404 });
  };
  return { f, asked };
}
const ask = (status, req = entry(), refundTo = BUYER) => checkDeposit(req, { fetch: world({ status }).f, refundTo, retryMs: 0 });

test("deposit: confirmed when 1Click says it pays the seller and refunds the buyer", async () => {
  assert.equal((await ask(() => answer())).status, "confirmed");
  assert.equal((await ask((n) => (n === 1 ? 404 : answer()))).status, "confirmed", "a second look for an address made seconds ago");
  assert.equal((await ask(() => answer(), entry(), [THIEF, BUYER.toLowerCase()])).status, "confirmed");
});

test("deposit: refused for every way the address could cheat the buyer", async () => {
  const cases = [
    [() => 404, /doesn't know/], [() => answer({ recipient: THIEF }), /not the wallet the seller named/],
    [() => answer({ recipientType: "INTENTS" }), /not the wallet/], [() => answer({ refundTo: THIEF }), /not to you/],
    [() => answer({ refundType: "INTENTS" }), /different terms/], [() => answer({ swapType: "EXACT_INPUT" }), /different terms/],
    [() => answer({ amount: "10" }), /different terms/], [() => answer({}, {}, "SUCCESS"), /already been used/],
    [() => answer({ deadline: "2020-01-01T00:00:00Z" }), /expired/], [() => answer({}, { depositAddress: THIEF }), /different deposit address/],
    [() => answer({}, { depositMemo: "7" }), /different deposit address/], [() => answer({ appFees: [{ recipient: "x.near", fee: 9000 }] }), /90% .* fees/],
    [() => answer({ appFees: [{ recipient: "x.near" }] }), /fees/],
    [() => answer({ destinationAsset: id("arb", ARB) }), /delivers a different/], [() => answer({ originAsset: id("base", BASE) }), /expects a different/],
  ];
  for (const [status, why] of cases) {
    const r = await ask(status);
    assert.equal(r.status, "refused", why); assert.match(r.reason, why);
  }
  // Too little is refunded instead of delivered; too much is more than the quote.
  for (const amount of ["1002705", "1007746", "lots"]) assert.equal((await ask(() => answer(), entry({ amount }))).status, "refused", amount);
});

test("deposit: unproven when it can't be settled either way", async () => {
  for (const [status, req, refundTo] of [[() => 500], [() => ({})], [() => answer({ originAsset: "nep141:wrap.near" })],
    [() => answer({ customRecipientMsg: "x" })], [() => answer(), entry(), null], [() => answer(), entry({ payTo: "x402:unresolved" })]])
    assert.equal((await ask(status, req, refundTo)).status, "unproven");
});

/** The guard on a real x402 client, which today signs a plain payment to payTo whatever the labels say. */
function guarded(w, opts = {}) {
  const c = new x402Client(), seen = [];
  c.setSpendControls(false);
  c.register("eip155:*", new ExactEvmScheme(privateKeyToAccount(`0x${"11".repeat(32)}`)));
  withTrustGuard(c, { mode: "free", fetch: w.f, refundTo: BUYER, onResult: (r, d) => seen.push([r, d]), ...opts });
  return { c, seen, pay: (req) => c.createPaymentPayload({ x402Version: 2, resource: { url: "https://shop.example/x" }, accepts: [req] }) };
}

test("guard: a hacked server can't use the cross-chain label to get its own address paid", async () => {
  const spoof = entry({ payTo: THIEF });            // the seller's real wallet in `destination`, the thief's in payTo
  const bare = new x402Client();
  bare.setSpendControls(false);
  bare.register("eip155:*", new ExactEvmScheme(privateKeyToAccount(`0x${"11".repeat(32)}`)));
  const signed = await bare.createPaymentPayload({ x402Version: 2, resource: { url: "https://shop.example/x" }, accepts: [spoof] });
  assert.equal(signed.payload.authorization.to.toLowerCase(), THIEF, "without the guard, the label is ignored and the thief is paid");
  for (const status of [() => 404, () => answer({ recipient: THIEF }, { depositAddress: THIEF }), () => 500])
    for (const proof of [SELLER, null])
      await assert.rejects(guarded(world({ status, proof })).pay(spoof), /x402-trust-guard blocked/);
  // Half the labels is an ordinary payment to payTo, which isn't in the seller's proof.
  for (const extra of [{ bindingMode: undefined }, { assetTransferMethod: "eip3009" }, { destination: { recipient: SELLER } }])
    await assert.rejects(guarded(world()).pay(entry({ payTo: THIEF }, extra)), /isn't in|proof/);
});

test("guard: a confirmed deposit goes through, judged by the seller's own wallet", async () => {
  const w = world(), g = guarded(w);
  assert.equal((await g.pay(entry())).payload.authorization.to, DEPOSIT);
  const [r] = g.seen.at(-1);
  assert.deepEqual([r.deposit.status, r.deposit.address, r.pay_to.address], ["confirmed", DEPOSIT, SELLER]);
  assert.deepEqual(w.asked, [{ depositAddress: DEPOSIT }]);
});

test("guard: a final wallet the seller never proved is blocked, even when the deposit address is honest", async () => {
  const status = () => answer({ recipient: THIEF });
  await assert.rejects(guarded(world({ status })).pay(entry({}, {}, { recipient: THIEF })), /isn't in|proof/);
  await assert.rejects(guarded(world({ status })).pay(entry({ payTo: "x402:unresolved" }, {}, { recipient: THIEF })), /isn't in|proof/, "before a quote is even asked for");
});

test("guard: unproven deposits are blocked unless allowed, and say why", async () => {
  const none = { refundTo: undefined };
  await assert.rejects(guarded(world(), none).pay(entry()), /Pass `refundTo`/);
  const g = guarded(world(), { ...none, onUnprovenDeposit: "allow" });
  await g.pay(entry());
  assert.equal(g.seen.at(-1)[0].deposit.status, "unproven");
  assert.match(g.seen.at(-1)[0].reasons.at(-1), /Pass `refundTo`/);
  await assert.rejects(guarded(world({ status: () => 404 }), { onUnprovenDeposit: "allow" }).pay(entry()), /doesn't know/);
});

test("limits: asking for a quote isn't a purchase; the payment after it is", async () => {
  const c = new x402Client();
  c.setSpendControls(false);
  c.register("eip155:*", { scheme: "exact", async createPaymentPayload(v, r) { return { x402Version: v, payload: r.payTo === "x402:unresolved" ? { type: "quote" } : { transactionId: "0x1" } }; } });
  const turn = limitPayments(c), money = limitSpending(c, { max: "5000000", assets: [ARB] });
  const want = expectPurchase(c, { networks: ["eip155:42161"], assets: [ARB] });
  want.next({ budget: "1100000" });
  const pay = (req) => c.createPaymentPayload({ x402Version: 2, resource: { url: "https://shop.example/x" }, accepts: [req] });
  await pay(entry({ payTo: "x402:unresolved" }));
  assert.deepEqual([turn.used, money.held, want.spent], [0, 0n, 0n]);
  await pay(entry());
  assert.deepEqual([turn.used, money.held, want.spent], [1, 1007745n, 1007745n]);
  turn.newTurn(); want.clear();
  await assert.rejects(pay(entry({}, {}, { recipient: "0x" + "0".repeat(40) })), /burn or sanctioned/);
  assert.equal(depositOf({ scheme: "exact", payTo: SELLER, extra: {} }), null);
});
