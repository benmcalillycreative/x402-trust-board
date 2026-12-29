// The seller's proof covers one network, and the payment is on another (spec 6.2, `uncovered`). A hijacked server
// can switch networks to get around a proof, so the guard stops it. A proof for a different kind of chain only gets
// a note: a seller that proved its EVM wallet mustn't do worse on Solana than one that proved nothing.
import { test } from "node:test";
import assert from "node:assert/strict";
import { x402Client } from "@x402/core/client";
import { ProofCache, decide, reconcile } from "../proofs.js";
import { verdict, parseTarget } from "../verdict.js";
import { blockedBy, trustGuardHook, withTrustGuard } from "../index.js";

const A = "0x" + "a1".repeat(20), B = "0x" + "b2".repeat(20);
const SOL = "7EqQdEULxWcraVx3mXKFjc84LhCkMGZCkRuDpvcMwJeK", MAIN = "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp";
const POLYGON = "eip155:137", BASE = "eip155:8453";
const USDC = { [BASE]: "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", [POLYGON]: "0x3c499c542cEF5E3811e1192ce70d8cC03d5c3359" };
const SCOPED = `v=x402payto1; c=${BASE}; a=${A}`, WIDE = `v=x402payto1; a=${A}`;

const seller = (proofs) => ({ host: "shop.example", grade: "A", generated_at: new Date().toISOString(),
  endpoints: [{ resource: "https://shop.example/x", grade: "A", score: 95, flags: [] }], payout: { proofs } });
// DNS answers with `records`; the board answers with `board` (null: nothing known, "down": unreachable).
const net = (records, board = null) => async (u) => {
  const url = new URL(String(u)), name = url.searchParams.get("name");
  if (name) return Response.json(name === "_x402-payto.shop.example" && records.length
    ? { Status: 0, Answer: records.map((t) => ({ type: 16, TTL: 300, data: `"${t}"` })) } : { Status: 3 });
  if (board === "down") throw new TypeError("fetch failed");
  return board && url.pathname.includes("shop.example") ? Response.json(board) : new Response("{}", { status: 404 });
};

async function pay({ records = [], board, opts = {} }, network, payTo) {
  let paid = false;
  const seen = [];
  const scheme = { scheme: "exact", createPaymentPayload: async (v) => { paid = true; return { x402Version: v, payload: {} }; } };
  const client = new x402Client().register("eip155:*", scheme).register("solana:*", scheme);
  client.setSpendControls(false);
  withTrustGuard(client, { fetch: net(records, board), onResult: (r, d) => seen.push([r, d]), ...opts });
  const err = await client.createPaymentPayload({ x402Version: 2, resource: { url: "https://shop.example/x" }, accepts: [{
    scheme: "exact", network, payTo, amount: "1000", asset: USDC[network] || "x", maxTimeoutSeconds: 60,
    extra: { name: "USD Coin", version: "2" } }] }).then(() => null, (e) => e);
  return { paid, err, result: seen.at(-1)?.[0], decision: seen.at(-1)?.[1] };
}

test("the attack: a Base-only proof, and a thief who asks for the money on Polygon", async () => {
  for (const board of [null, "down", seller([]), seller([{ address: A, level: "dns", family: "eip155", network: BASE }])]) {
    const r = await pay({ records: [SCOPED], board }, POLYGON, B);
    assert.equal(r.paid, false);
    assert.match(r.err.message, /covers eip155:8453, and this payment is on eip155:137/);
    assert.equal(r.decision.policy, "onUncovered: block");
    assert.equal(blockedBy(r.err).pay_to.uncovered, "network");
  }
  // The board's copy alone is enough when DNS isn't read, or the proof is a file.
  const r = await pay({ board: seller([{ address: A, level: "site", family: "eip155", network: BASE }]), opts: { dnsProofs: false } }, POLYGON, B);
  assert.equal(r.paid, false);
  assert.equal(r.decision.policy, "onUncovered: block");
});

test("the seller's own address on a network it left out is stopped too: a contract wallet may not be theirs there", async () => {
  assert.equal((await pay({ records: [SCOPED] }, POLYGON, A)).paid, false);
});

test("proofs for another network and for another kind of chain: network, the stricter one, whichever comes first", async () => {
  const records = [SCOPED, `v=x402payto1; n=solana; a=${SOL}`];
  for (const recs of [records, [...records].reverse()]) {
    const r = await pay({ records: recs }, POLYGON, B);
    assert.equal(r.paid, false);
    assert.equal(blockedBy(r.err).pay_to.uncovered, "network");
    assert.equal((await decide({ host: "shop.example", dns: recs, payTo: B, network: POLYGON })).uncovered, "network");
  }
});

test("payments that must still go through", async () => {
  const ok = async (setup, network, payTo) => { const r = await pay(setup, network, payTo); assert.equal(r.paid, true, r.err?.message); return r.result; };
  await ok({ records: [SCOPED] }, BASE, A);
  await ok({ records: [SCOPED, `v=x402payto1; c=${POLYGON}; a=${B}`] }, POLYGON, B);
  await ok({ records: [WIDE] }, POLYGON, A);
  await ok({ records: [] }, POLYGON, B);
  // An EVM proof and a Solana payment: paid, no worse a verdict than a seller with no proof, and a note.
  for (const rec of [WIDE, SCOPED]) {
    const r = await ok({ records: [rec], board: seller([{ address: A, level: "dns", family: "eip155" }]) }, MAIN, SOL);
    assert.equal(r.verdict, "ok");
    assert.equal(r.pay_to.uncovered, "family");
    assert.ok(r.reasons.some((x) => /not for this kind of chain/.test(x)));
  }
  assert.equal((await ok({ records: [SCOPED], board: seller([]), opts: { onUncovered: "allow" } }, POLYGON, B)).verdict, "caution");
});

test("onUncovered: allow still leaves a warning, which onCaution can block", async () => {
  const r = await pay({ records: [SCOPED], board: seller([]), opts: { onUncovered: "allow", onCaution: "block" } }, POLYGON, B);
  assert.equal(r.paid, false);
  assert.equal(r.decision.policy, "onCaution: block");
});

test("the outcome stays absent, and the reference decision says the same as the live check", async () => {
  for (const [records, network, payTo, want] of [
    [[SCOPED], POLYGON, B, "network"], [[SCOPED], POLYGON, A, "network"], [[SCOPED], null, B, "network"],
    [[SCOPED], MAIN, SOL, "family"], [[WIDE], MAIN, SOL, "family"], [[], POLYGON, B, undefined]]) {
    const live = await new ProofCache({ fetch: net(records) }).check("shop.example", payTo, { network });
    const ref = await decide({ host: "shop.example", dns: records, payTo, network });
    for (const x of [live, ref]) { assert.equal(x.outcome, "absent"); assert.equal(x.uncovered, want); }
  }
});

test("a stale board that still thinks the network is uncovered gives way to live DNS", () => {
  const board = verdict(parseTarget("https://shop.example/x"), seller([{ address: A, level: "dns", family: "eip155", network: BASE }]), B, "", Date.now(), POLYGON);
  assert.equal(board.pay_to.uncovered, "network");
  const r = reconcile(board, { status: "match", outcome: "verified", level: "dns" });
  assert.equal(r.pay_to.uncovered, undefined);
  assert.ok(!r.reasons.some((x) => /covers/.test(x)));
});

test("a payment request that names no wallet is refused, whatever the options say", async () => {
  const ok = { scheme: "exact", network: "eip155:8453", asset: "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", amount: "1000" };
  const seen = [];
  const hook = trustGuardHook({ mode: "free", fetch: async () => { throw new Error("offline"); }, onUnknown: "allow", onError: "allow",
    onProofMismatch: "allow", onUncovered: "allow", onResult: (r) => seen.push(r.verdict) });
  for (const payTo of [undefined, null, "", "  ", 5, ["0xb0F1dB8AeDF5043493c405347167611dD0F0C391"], {}]) {
    const r = { ...ok, payTo };
    const out = await hook({ paymentRequired: { x402Version: 2, resource: { url: "https://api.example.com/x" }, accepts: [r] },
      selectedRequirements: r, requestUrl: "https://api.example.com/x" });
    assert.equal(out?.abort, true, JSON.stringify(payTo));
    assert.match(out.reason, /doesn't say which wallet gets paid/);
  }
  assert.deepEqual([...new Set(seen)], ["avoid"]);
});
