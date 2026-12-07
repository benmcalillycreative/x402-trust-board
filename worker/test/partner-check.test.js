// A pilot partner's key on /v1/check skips the payment, is counted under its name, and the signed receipt
// says which partner it was issued to. Without a key the check still asks for payment.
import { test } from "node:test";
import assert from "node:assert/strict";

function kv() {
  const m = new Map();
  return { m, async get(k) { return m.has(k) ? m.get(k) : null; }, async put(k, v) { m.set(k, v); },
    async list({ prefix }) { return { keys: [...m.keys()].filter((k) => k.startsWith(prefix)).map((name) => ({ name })), list_complete: true }; } };
}

test("a partner key gets the answer and a receipt without paying; no key gets a 402", async () => {
  const pair = await crypto.subtle.generateKey({ name: "Ed25519" }, true, ["sign", "verify"]);
  const jwk = await crypto.subtle.exportKey("jwk", pair.privateKey);
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (input) => {
    const url = String(input?.url ?? input);
    if (url.startsWith("https://fac.test/supported")) {
      return new Response(JSON.stringify({ kinds: [{ x402Version: 2, scheme: "exact", network: "eip155:8453" }], extensions: [], signers: {} }),
        { headers: { "content-type": "application/json" } });
    }
    return new Response("not found", { status: 404 }); // board: never seen this seller
  };
  try {
    const { default: app } = await import("../src/index.js");
    const env = { SIGNUPS: kv(), PAY_TO: "0x" + "11".repeat(20), BOARD_URL: "https://settlewatch.com/", PRICE: "$0.01",
      PARTNER_KEYS: "privy:pk-test-123", RECEIPT_KEY: JSON.stringify({ d: jwk.d, x: jwk.x }), FACILITATOR_URL: "https://fac.test" };
    const q = "url=" + encodeURIComponent("https://seller.example/x") + "&payTo=0x" + "22".repeat(20);
    const ctx = { waitUntil() {}, passThroughOnException() {} };
    const withKey = await app.fetch(new Request(`https://api.test/v1/check?${q}`, { headers: { authorization: "Bearer pk-test-123" } }), env, ctx);
    assert.equal(withKey.status, 200);
    const body = await withKey.json();
    assert.equal(body.verdict, "unknown");
    assert.equal(body.receipt.paid_by, "partner:privy");
    const fr = JSON.parse([...env.SIGNUPS.m.entries()].find(([k]) => k.startsWith("fr:"))[1]);
    assert.deepEqual(fr.partners, { privy: 1 });
    const wrongKey = await app.fetch(new Request(`https://api.test/v1/check?${q}`, { headers: { authorization: "Bearer nope" } }), env, ctx);
    assert.equal(wrongKey.status, 402);
    const noKey = await app.fetch(new Request(`https://api.test/v1/check?${q}`), env, ctx);
    assert.equal(noKey.status, 402);
    // XRPL quotes: an r-address (this one is too short to pass as Solana) on xrpl:0, priced in XRP.
    const xq = "url=" + encodeURIComponent("https://seller.example/x") + "&payTo=rrrrrrrrrrrrrrrrrrrrBZbvji&network=xrpl:0&asset=XRP&amount=1000";
    const xrpl = await app.fetch(new Request(`https://api.test/v1/check?${xq}`, { headers: { authorization: "Bearer pk-test-123" } }), env, ctx);
    assert.equal(xrpl.status, 200);
    assert.deepEqual((await xrpl.json()).receipt.checked, { url: "https://seller.example/x", pay_to: "rrrrrrrrrrrrrrrrrrrrBZbvji",
      amount: "1000", network: "xrpl:0", asset: "XRP" });
    const junk = await app.fetch(new Request(`https://api.test/v1/check?url=${encodeURIComponent("https://seller.example/x")}&payTo=r0OIl`, { headers: { authorization: "Bearer pk-test-123" } }), env, ctx);
    assert.equal(junk.status, 400);
  } finally {
    globalThis.fetch = realFetch;
  }
});
