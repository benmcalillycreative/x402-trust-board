// The check API reads a network however the 402 writes it (proofs.js networkId).
import { test } from "node:test";
import assert from "node:assert/strict";
import { parseTarget, verdict } from "../src/check.js";
import { proofTest } from "../src/prooftest.js";
import worker from "../src/index.js";

const A = "0x" + "a1".repeat(20), B = "0x" + "b2".repeat(20);
const seller = { host: "seller.example", grade: "A", generated_at: new Date().toISOString(),
  payout: { proofs: [{ address: A, level: "dns", family: "eip155", network: "eip155:8453" }] },
  endpoints: [{ resource: "https://seller.example/x", grade: "A", score: 90, listed_pay_to: A, flags: [] }] };

test("verdict: a swapped wallet is caught however Base is written", () => {
  for (const n of ["eip155:8453", "EIP155:8453", "base", "eip155:08453", "eip155:8453abc"]) {
    assert.equal(verdict(parseTarget("https://seller.example/x"), seller, B, "b", Date.now(), n).verdict, "avoid", n);
    assert.equal(verdict(parseTarget("https://seller.example/x"), seller, A, "b", Date.now(), n).verdict, "ok", n);
  }
});

test("the verify page reads a named network", async () => {
  const f = async (u) => {
    const name = new URL(String(u)).searchParams.get("name");
    return name ? Response.json({ Status: 0, Answer: [{ type: 16, TTL: 60, data: `"v=x402payto1; c=eip155:8453; a=${A}"` }] }) : new Response("", { status: 404 });
  };
  for (const network of ["base", "EIP155:8453", "eip155:08453"]) {
    assert.equal((await proofTest({ domain: "seller.example", address: B, network, fetch: f })).outcome, "mismatch");
    assert.equal((await proofTest({ domain: "seller.example", address: A, network, fetch: f })).outcome, "verified");
  }
});

test("the free MCP check and the partner check read a named network", async () => {
  const real = globalThis.fetch;
  globalThis.fetch = async (u) => {
    const url = new URL(String(u?.url || u));
    if (url.pathname.endsWith("/seller/seller.example.json")) return Response.json(seller);
    if (url.searchParams.get("name")) return Response.json({ Status: 0, Answer: [{ type: 16, TTL: 60, data: `"v=x402payto1; c=eip155:8453; a=${A}"` }] });
    if (url.pathname.endsWith("/supported")) return Response.json({ kinds: [{ x402Version: 2, scheme: "exact", network: "eip155:8453" }], extensions: [], signers: {} });
    return new Response("{}", { status: 404 });
  };
  try {
    const kv = { get: async () => null, put: async () => {}, list: async () => ({ keys: [] }) };
    const env = { PAY_TO: A, BOARD_URL: "https://board.example/", PARTNER_KEYS: JSON.stringify({ key123456789012345: "p" }), STATS: kv, LIMITS: kv };
    const ctx = { waitUntil() {}, passThroughOnException() {} };
    for (const network of ["base", "EIP155:8453", "eip155:08453"]) {
      const res = await worker.fetch(new Request("https://api.example/mcp", { method: "POST",
        headers: { "content-type": "application/json", accept: "application/json, text/event-stream" },
        body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "check_payment", arguments: { url: "https://seller.example/x", payTo: B, network } } }) }), env, ctx);
      assert.match(await res.text(), /AVOID/, network);
    }
    const bad = await worker.fetch(new Request(`https://api.example/v1/check?url=${encodeURIComponent("https://seller.example/x")}&network=no%20such`), env, ctx);
    assert.equal(bad.status, 400);
  } finally { globalThis.fetch = real; }
});
