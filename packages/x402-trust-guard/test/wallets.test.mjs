// Wallets are compared exactly unless they're 0x addresses (payout-proof spec 6, step 3), everywhere the guard
// compares them. And the shared test cases run through the live check, not only decide(): this bug lived in the one
// and not the other, so the cases couldn't catch it.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { ProofCache, walletKey } from "../proofs.js";
import { payToCheck } from "../verdict.js";
import { trustGuardHook } from "../index.js";
import { verifySignature } from "../payout-proof.js";
import { expectPurchase } from "../expect.js";

const SOL = "7EqQdEULxWcraVx3mXKFjc84LhCkMGZCkRuDpvcMwJeK", NET = "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp";
const EVM = "0xb0F1dB8AeDF5043493c405347167611dD0F0C391";
const swap = SOL.toLowerCase();

// DNS and the seller's site, answered from a test case. The board is never asked (404).
const net = (host, dns, file = null) => async (u) => {
  const url = new URL(String(u));
  const name = url.searchParams.get("name");
  if (name) {
    return Response.json(name === `_x402-payto.${host}` && dns.length
      ? { Status: 0, Answer: dns.map((t) => ({ type: 16, TTL: 300, data: t.match(/[\s\S]{1,250}/g).map((s) => `"${s}"`).join(" ") })) }
      : { Status: 3 });
  }
  if (url.pathname === "/.well-known/x402-payto.json" && file) return Response.json(file);
  return new Response("{}", { status: 404 });
};

test("walletKey: capitals only drop out of 0x addresses", () => {
  assert.equal(walletKey(` ${EVM} `), EVM.toLowerCase());
  assert.equal(walletKey(SOL), SOL);
  assert.equal(walletKey(null), "");
});

test("live check: a Solana wallet has to match exactly, a 0x wallet in any capitals", async () => {
  const c = new ProofCache({ fetch: net("shop.example", [`v=x402payto1; a=${SOL}; n=solana`, `v=x402payto1; a=${EVM}`]) });
  assert.equal((await c.check("shop.example", SOL, { network: NET })).outcome, "verified");
  const wrong = await c.check("shop.example", swap, { network: NET });
  assert.equal(wrong.outcome, "mismatch");
  assert.ok(wrong.proven.includes(SOL), "the seller's wallet is reported as the seller wrote it");
  for (const a of [EVM, EVM.toLowerCase(), `0x${EVM.slice(2).toUpperCase()}`]) {
    assert.equal((await c.check("shop.example", a, { network: "eip155:8453" })).outcome, "verified");
  }
});

// The board's files carry wallets in lower case. 0.20.1 compared them exactly and called a seller's real Solana
// wallet wrong.
test("the board's lower-case copy of a Solana wallet matches the real one", () => {
  const seller = { payout: { proofs: [{ address: swap, level: "dns", family: "solana" }], held: [], forwarded: [] } };
  const real = payToCheck(seller, { listed_pay_to: SOL }, SOL, NET);
  assert.deepEqual([real.proven_by_seller, real.contradicts_seller_proof, real.matches_listing], ["dns", false, true]);
  assert.equal(payToCheck({ payout: { proofs: [], held: [swap] } }, null, SOL, NET).on_hold, true);
  assert.equal(payToCheck({ payout: { proofs: [], forwarded: [swap] } }, null, SOL, NET).forwarded, true);
  const evm = { payout: { proofs: [{ address: EVM, level: "dns" }] } };
  assert.equal(payToCheck(evm, null, EVM.toLowerCase(), "eip155:8453").proven_by_seller, "dns");
});

test("a remembered answer for one wallet isn't used for another", async () => {
  const hook = trustGuardHook({ mode: "free", fetch: net("shop.example", [`v=x402payto1; a=${SOL}; n=solana`]) });
  const ask = (payTo) => hook({ requestUrl: "https://shop.example/x", paymentRequired: { x402Version: 2, resource: { url: "https://shop.example/x" } },
    selectedRequirements: { scheme: "exact", network: NET, amount: "1000", payTo } });
  assert.equal((await ask(SOL))?.abort, undefined);
  assert.equal((await ask(swap))?.abort, true);
});

test("board and live together: the real Solana wallet is paid, one with other capitals isn't", async () => {
  const live = net("shop.example", [`v=x402payto1; a=${SOL}; n=solana`]);
  const board = { host: "shop.example", payout: { proofs: [{ address: swap, level: "dns", family: "solana" }], held: [], forwarded: [] },
    endpoints: [{ resource: "https://shop.example/x", listed_pay_to: SOL, network: NET, grade: "A", flags: [], uptime: 1 }] };
  const seen = [];
  const hook = trustGuardHook({ mode: "free", onResult: (r) => seen.push(r),
    fetch: async (u) => (String(u).includes("/seller/") ? Response.json(board) : live(u)) });
  const ask = (payTo) => hook({ requestUrl: "https://shop.example/x", paymentRequired: { x402Version: 2, resource: { url: "https://shop.example/x" } },
    selectedRequirements: { scheme: "exact", network: NET, amount: "1000", payTo } });
  assert.equal((await ask(SOL))?.reason, undefined);
  assert.equal(seen[0].pay_to.proven_by_seller, "dns", "the board's answer was used");
  assert.equal(seen[0].pay_to.contradicts_seller_proof, false);
  assert.equal((await ask(swap))?.abort, true);
});

test("expectPurchase holds a Solana wallet to the exact one", async () => {
  let hook;
  const e = expectPurchase({ onBeforePaymentCreation: (h) => { hook = h; }, registerPolicy() {}, onPaymentCreationFailure() {}, onAfterPaymentCreation() {}, onPaymentResponse() {} },
    { networks: [NET], assets: { [NET]: "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v" } });
  const pay = (payTo) => {
    e.next({ url: "https://shop.example/x", payTo: SOL });
    return hook({ paymentRequired: { resource: { url: "https://shop.example/x" } }, requestUrl: "https://shop.example/x",
      selectedRequirements: { scheme: "exact", network: NET, amount: "1000", payTo, asset: "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v" } });
  };
  assert.equal((await pay(SOL))?.reason, undefined);
  assert.match((await pay(swap))?.reason || "", /not the listed/);
});

// Every shared case with a DNS record, through the live path. Cases that rest on the website file alone aren't
// here: the live check reads DNS, and leaves the file to the board.
const doc = JSON.parse(readFileSync(new URL("../../../docs/payout-proof-vectors.json", import.meta.url), "utf8"));
const withDns = doc.cases.filter((c) => c.input.dns?.length);
test("there are DNS cases to run", () => assert.ok(withDns.length >= 25, String(withDns.length)));
for (const c of withDns) {
  test(`live check, shared case ${c.id}`, async () => {
    const { host, quote, dns, file } = c.input;
    const cache = new ProofCache({ fetch: net(host, dns, file), verify: verifySignature });
    const r = await cache.check(host, quote.payTo, { network: quote.network ?? null });
    assert.equal(r.outcome, c.expected.outcome);
    if (r.outcome === "verified") assert.equal(r.level, c.expected.level);
  });
}
