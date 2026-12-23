// x402-trust-guard/payout-proof: the standalone check, through the package's own export map.
import { test } from "node:test";
import assert from "node:assert/strict";
import { checkPayTo, ProofCache, decide, message } from "x402-trust-guard/payout-proof";

const GOOD = "0x1111111111111111111111111111111111111111";
const OTHER = "0x2222222222222222222222222222222222222222";
const doh = (records, { ad = false, status = 0 } = {}) => async (url) => {
  if (String(url).includes("/.well-known/")) return new Response("", { status: 404 });
  return new Response(JSON.stringify({ Status: status, AD: ad,
    Answer: records.map((a) => ({ type: 16, TTL: 300, data: `"v=x402payto1; a=${a}"` })) }));
};

test("verified, mismatch and absent, from a URL or a host", async () => {
  const f = doh([GOOD], { ad: true });
  const v = await checkPayTo("https://api.seller.example/v1/x?y=1", GOOD, { fetch: f, verify: null });
  assert.equal(v.outcome, "verified");
  assert.equal(v.host, "api.seller.example");
  assert.equal(v.dnssec, "validated");
  const m = await checkPayTo("api.seller.example", OTHER, { fetch: f, verify: null });
  assert.equal(m.outcome, "mismatch");
  assert.deepEqual(m.proven, [GOOD]);
  const a = await checkPayTo("api.other.example", GOOD, { fetch: doh([]), verify: null });
  assert.equal(a.outcome, "absent");
});

test("a failed lookup is unchecked, never verified", async () => {
  const r = await checkPayTo("api.seller.example", GOOD, { fetch: async () => { throw new Error("offline"); }, verify: null });
  assert.equal(r.outcome, "unchecked");
});

test("shared hosting never counts as the seller's domain", async () => {
  const r = await checkPayTo("someone.onrender.com", GOOD, { fetch: doh([GOOD]), verify: null });
  assert.equal(r.outcome, "absent");
});

test("the lower-level pieces are exported", () => {
  assert.equal(typeof ProofCache, "function");
  assert.equal(typeof decide, "function");
  assert.match(message("example.com", GOOD, "2026-12-18"), /example\.com/);
});

test("decide: a broken DNS record isn't \"no record\", so the well-known file can't stand in for it", async () => {
  const A = "0x" + "a".repeat(40), B = "0x" + "b".repeat(40);
  const file = { version: 1, domain: "s.example", payTo: [A] };
  const out = async (dns, payTo) => (await decide({ host: "s.example", dns, file, payTo, network: "eip155:8453", verify: null })).outcome;
  const broken = [`v=x402payto1; a=${B}; a=${B}`];
  assert.equal(await out(broken, A), "malformed");
  assert.equal(await out(broken, B), "malformed");
  assert.equal(await out([...broken, `v=x402payto1; a=${B}`], A), "mismatch");
  assert.equal(await out([], A), "verified");
});
