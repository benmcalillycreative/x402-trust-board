// The free MCP tier: counted per session when the client keeps one, per IP otherwise, with a per-IP ceiling.
import { test } from "node:test";
import assert from "node:assert/strict";
import { mcp, FREE_PER_DAY, SESSION_RE } from "../src/mcp.js";

function kv() {
  const m = new Map();
  return { get: async (k) => m.get(k) ?? null, put: async (k, v) => { m.set(k, v); }, map: m };
}

// Just enough of a Hono context for mcp().
function ctx(env, body, { ip = "203.0.113.7", session } = {}) {
  const headers = { "cf-connecting-ip": ip, ...(session ? { "mcp-session-id": session } : {}) };
  let res;
  return {
    env,
    req: { method: "POST", json: async () => body, header: (n) => headers[n.toLowerCase()] },
    json: (obj, status = 200, h = {}) => (res = { obj, status, headers: h }),
    body: (b, status = 200, h = {}) => (res = { obj: b, status, headers: h }),
    get res() { return res; },
  };
}

const loadSeller = async () => null;
const call = (id) => ({ jsonrpc: "2.0", id, method: "tools/call",
  params: { name: "check_payment", arguments: { url: "https://seller.example/x" } } });

async function run(env, body, opts) {
  const c = ctx(env, body, opts);
  await mcp(c, loadSeller, null);
  return c.res;
}
const refused = (res) => !!res.obj.result?.isError;

test("initialize hands out a session id; a notification gets none", async () => {
  const env = { SIGNUPS: kv() };
  const init = await run(env, { jsonrpc: "2.0", id: 1, method: "initialize", params: { protocolVersion: "2025-06-18" } });
  assert.match(init.headers["Mcp-Session-Id"], SESSION_RE);
  const note = await run(env, { jsonrpc: "2.0", method: "notifications/initialized" });
  assert.equal(note.status, 202);
  assert.equal(note.headers["Mcp-Session-Id"], undefined);
});

test("without a session, one IP gets the free daily limit", async () => {
  const env = { SIGNUPS: kv() };
  for (let i = 0; i < FREE_PER_DAY; i++) assert.equal(refused(await run(env, call(i))), false);
  assert.equal(refused(await run(env, call(999))), true);
});

test("sessions from one shared IP each get their own limit", async () => {
  const env = { SIGNUPS: kv() };
  const a = "sw_" + "a".repeat(32), b = "sw_" + "b".repeat(32);
  for (let i = 0; i < FREE_PER_DAY; i++) assert.equal(refused(await run(env, call(i), { session: a })), false);
  assert.equal(refused(await run(env, call(1000), { session: a })), true);   // a is used up
  assert.equal(refused(await run(env, call(1001), { session: b })), false);  // b on the same IP isn't
});

test("an IP that opens many sessions still stops at the ceiling", async () => {
  const env = { SIGNUPS: kv(), MCP_FREE_PER_IP_SESSIONS: "150" };
  let ok = 0;
  for (let s = 0; s < 4; s++) {
    const session = "sw_" + String(s).repeat(32);
    for (let i = 0; i < 60; i++) if (!refused(await run(env, call(i), { session }))) ok++;
  }
  assert.equal(ok, 150);
});

test("a malformed session header is ignored and counted by IP", async () => {
  const env = { SIGNUPS: kv() };
  for (let i = 0; i < FREE_PER_DAY; i++) await run(env, call(i), { session: "not-ours" });
  assert.equal(refused(await run(env, call(1), { session: "not-ours" })), true);
});

test("the free check takes the 402's network, so an EVM-only seller's Solana address isn't read as a swap", async () => {
  const SOL = "9xQeWvG816bUx9EPjHmaT23yvVM2ZWbrrpZb9PusVFin";
  const EVMA = "0x" + "a1".repeat(20);
  const seller = { host: "seller.example", grade: "A", generated_at: new Date().toISOString(),
    payout: { proofs: [{ address: EVMA, level: "dns_signed", family: "eip155" }] },
    endpoints: [{ resource: "https://seller.example/x", grade: "A", score: 90, listed_pay_to: SOL, flags: [] }] };
  const ask = (args) => ({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "check_payment", arguments: args } });
  const go = async (args) => {
    const c = ctx({ SIGNUPS: kv() }, ask(args));
    await mcp(c, async () => seller, null);
    return c.res.obj.result.structuredContent;
  };
  const without = await go({ url: "https://seller.example/x", payTo: SOL });
  assert.equal(without.verdict, "avoid");                      // spec 6.2: no network, unknown family, every proof counts
  assert.ok(without.reasons.some((r) => r.includes("network wasn't given")));
  const withNet = await go({ url: "https://seller.example/x", payTo: SOL, network: "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp" });
  assert.notEqual(withNet.verdict, "avoid");
  assert.equal(withNet.pay_to.contradicts_seller_proof, false);
  const swapped = await go({ url: "https://seller.example/x", payTo: "0x" + "b2".repeat(20), network: "eip155:8453" });
  assert.equal(swapped.verdict, "avoid");                      // a swapped address in the proof's own family still is
  assert.ok(!swapped.reasons.some((r) => r.includes("network wasn't given")));
});
