// A payment signed by a wallet on the OFAC SDN list is refused with 451 before the facilitator is asked to
// verify or settle anything; an ordinary payer still reaches the paywall.
import { test } from "node:test";
import assert from "node:assert/strict";
import { OFAC_EVM } from "../../packages/x402-trust-guard/sanctions.js";

const header = (from) => btoa(JSON.stringify({ x402Version: 2, payload: { authorization: { from }, signature: "0x00" } }));

test("payments from sanctioned wallets are refused before verify or settle", async () => {
  const calls = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (input) => {
    const url = String(input?.url ?? input);
    calls.push(url);
    if (url.startsWith("https://fac.test/supported")) {
      return new Response(JSON.stringify({ kinds: [{ x402Version: 2, scheme: "exact", network: "eip155:8453" }], extensions: [], signers: {} }),
        { headers: { "content-type": "application/json" } });
    }
    return new Response("not found", { status: 404 });
  };
  try {
    const { default: app, sanctionedPayer } = await import("../src/index.js");
    const env = { SIGNUPS: { async get() { return null; }, async put() {}, async list() { return { keys: [], list_complete: true }; } },
      PAY_TO: "0x" + "11".repeat(20), BOARD_URL: "https://settlewatch.com/", PRICE: "$0.01", FACILITATOR_URL: "https://fac.test" };
    const ctx = { waitUntil() {}, passThroughOnException() {} };
    const listed = [...OFAC_EVM][0];
    assert.equal(sanctionedPayer(header(listed.toUpperCase().replace("0X", "0x"))), listed, "case doesn't matter");
    assert.equal(sanctionedPayer(header("0x" + "22".repeat(20))), null);
    assert.equal(sanctionedPayer(null), null);
    const q = "url=" + encodeURIComponent("https://seller.example/x");
    calls.length = 0;
    const r = await app.fetch(new Request(`https://api.test/v1/check?${q}`, { headers: { "PAYMENT-SIGNATURE": header(listed) } }), env, ctx);
    assert.equal(r.status, 451);
    assert.match((await r.json()).error, /Nothing was charged/);
    assert.ok(!calls.some((u) => /verify|settle/.test(u)), "the facilitator is never asked");
    const plan = await app.fetch(new Request("https://api.test/v1/plan/pay?p=x", { headers: { "X-PAYMENT": header(listed) } }), env, ctx);
    assert.equal(plan.status, 451, "the plan route too");
    const ok = await app.fetch(new Request(`https://api.test/v1/check?${q}`), env, ctx);
    assert.equal(ok.status, 402, "an unpaid request still gets the payment terms");
  } finally {
    globalThis.fetch = realFetch;
  }
});
