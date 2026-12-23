import { test } from "node:test";
import assert from "node:assert/strict";
import { proofTest } from "../src/prooftest.js";

const ADDR = "0x" + "a1".repeat(20);
const OTHER = "0x" + "b2".repeat(20);

function stub({ dns = {}, file = null, fileStatus = 404 } = {}) {
  const asked = [];
  const f = async (url) => {
    asked.push(url);
    if (url.includes("dns-query")) {
      const name = new URL(url).searchParams.get("name");
      const recs = dns[name] || [];
      return new Response(JSON.stringify(recs.length ? { Status: 0, Answer: recs.map((t) => ({ type: 16, TTL: 300, data: `"${t}"` })) }
        : { Status: 3, Authority: [{ TTL: 300 }] }), { status: 200 });
    }
    return new Response(file ? JSON.stringify(file) : "not found", { status: file ? 200 : fileStatus });
  };
  return { f, asked };
}

test("proof-test: a DNS record for the address is found and explained", async () => {
  const { f } = stub({ dns: { "_x402-payto.example.com": [`v=x402payto1; a=${ADDR}`] } });
  const r = await proofTest({ domain: "https://api.example.com/v1", address: ADDR, fetch: f });
  assert.equal(r.domain, "api.example.com");
  assert.equal(r.outcome, "verified");
  assert.equal(r.level, "dns");
  assert.equal(r.signature, "none");
  assert.match(r.message, /isn't signed/);
  assert.deepEqual(r.checked.dns_names, ["_x402-payto.api.example.com", "_x402-payto.example.com"]);
});

test("proof-test: a proof for another address is a mismatch, nothing is nothing", async () => {
  let { f } = stub({ dns: { "_x402-payto.example.com": [`v=x402payto1; a=${OTHER}`] } });
  let r = await proofTest({ domain: "example.com", address: ADDR, fetch: f });
  assert.equal(r.outcome, "mismatch");
  assert.match(r.message, /not for this address/);
  ({ f } = stub());
  r = await proofTest({ domain: "example.com", address: ADDR, fetch: f });
  assert.equal(r.outcome, "absent");
  assert.match(r.message, /Nothing found yet/);
});

test("proof-test: shared hosting reads only the file, and bad input is refused before any fetch", async () => {
  const { f, asked } = stub({ file: { domain: "myapp.vercel.app", payTo: [ADDR] } });
  const r = await proofTest({ domain: "myapp.vercel.app", address: ADDR, fetch: f });
  assert.equal(r.outcome, "verified");
  assert.equal(r.level, "site");
  assert.equal(r.checked.shared_hosting, true);
  assert.ok(!asked.some((u) => u.includes("dns-query")));
  const n = asked.length;
  assert.ok((await proofTest({ domain: "localhost", address: ADDR, fetch: f })).error);
  assert.ok((await proofTest({ domain: "10.0.0.1:8080", address: ADDR, fetch: f })).error);
  assert.ok((await proofTest({ domain: "example.com", address: "nope", fetch: f })).error);
  assert.equal(asked.length, n);
});

test("proof-test: a broken DNS record isn't rescued by the file", async () => {
  const file = { version: 1, domain: "example.com", payTo: [ADDR] };
  const at = (dns) => proofTest({ domain: "example.com", address: ADDR, fetch: stub({ dns: { "_x402-payto.example.com": dns }, file }).f });
  assert.equal((await at([`v=x402payto1; a=${ADDR}; a=${ADDR}`])).outcome, "malformed");
  assert.equal((await at(["v=spf1 -all"])).outcome, "verified");
});
