// Usage numbers: paid and free counts kept apart, free callers counted without storing addresses.
import { test } from "node:test";
import assert from "node:assert/strict";
import { countPaid, countFree, stats } from "../src/stats.js";
import { mcp, partnerOf, FREE_PER_DAY } from "../src/mcp.js";

function kv() {
  const m = new Map();
  return {
    m,
    async get(k) { return m.has(k) ? m.get(k) : null; },
    async put(k, v) { m.set(k, v); },
    async list({ prefix }) { return { keys: [...m.keys()].filter((k) => k.startsWith(prefix)).map((name) => ({ name })), list_complete: true }; },
  };
}

test("paid and free calls are counted apart and both show in stats", async () => {
  const env = { SIGNUPS: kv() };
  await countPaid(env, "checks", { payer: "0xA1D1000000000000000000000000000000001978" }, "$0.01");
  await countFree(env, "check_payment", true);
  await countFree(env, "check_payment", false);
  await countFree(env, "check_listing", true);
  const s = await stats(env);
  assert.deepEqual(s.last_7_days, { checks: 1, plans: 0, usd: 0.01, payers: 1, free_checks: 3, free_caller_days: 2, sweep_checks: 0, partner_checks: 0, own_checks: 0 });
  assert.deepEqual(Object.keys(s.days[0].payers), ["0xa1d1...1978"], "shortened in plain ASCII");
  const keys = [...env.SIGNUPS.m.keys()].sort();
  assert.ok(keys[0].startsWith("fr:") && keys[1].startsWith("st:"), "free counts never share a record with payments");
  assert.ok(![...env.SIGNUPS.m.values()].some((v) => /\d+\.\d+\.\d+\.\d+/.test(v)), "no network addresses stored");
});

test("a marketplace key skips the per-IP cap and is counted under its own name", async () => {
  const env = { SIGNUPS: kv(), PARTNER_KEYS: "apify:k-123, other:k-456", BOARD_URL: "https://settlewatch.com/" };
  assert.equal(partnerOf(env, "Bearer k-123"), "apify");
  assert.equal(partnerOf(env, "k-456"), "other");
  assert.equal(partnerOf(env, "Bearer nope"), null);
  assert.equal(partnerOf({}, "Bearer k-123"), null);
  const call = (auth) => {
    const c = { env, req: { method: "POST", json: async () => ({ jsonrpc: "2.0", id: 1, method: "tools/call",
      params: { name: "check_payment", arguments: { url: "https://seller.example/x" } } }),
      header: (h) => (h === "authorization" ? auth : h === "cf-connecting-ip" ? "203.0.113.9" : undefined) },
      json: (o) => o, body: () => null };
    return mcp(c, async () => null, null);
  };
  for (let i = 0; i < FREE_PER_DAY; i++) await call(undefined);
  assert.equal((await call(undefined)).result.isError, true, "the free cap still holds without a key");
  const r = await call("Bearer k-123");
  assert.notEqual(r.result.isError, true, "the partner's call goes through from the same address");
  const s = await stats(env);
  assert.equal(s.last_7_days.partner_checks, 1);
  assert.equal(s.last_7_days.free_checks, FREE_PER_DAY, "partner calls aren't counted as free ones");
  assert.deepEqual(s.days[0].partners, { apify: 1 });
});

test("calls through Settle Watch's own connector URL are counted apart from outside callers", async () => {
  const env = { SIGNUPS: kv(), BOARD_URL: "https://settlewatch.com/" };
  const call = (o) => {
    const c = { env, req: { method: "POST", json: async () => ({ jsonrpc: "2.0", id: 1, method: "tools/call",
      params: { name: "check_payment", arguments: { url: "https://seller.example/x" } } }),
      header: (h) => (h === "cf-connecting-ip" ? "203.0.113.7" : undefined), query: (k) => (k === "o" ? o : undefined) },
      json: (x) => x, body: () => null };
    return mcp(c, async () => null, null);
  };
  await call(undefined);
  await call("not-the-tag");
  const tag = process.env.SW_OWN_TAG;
  if (tag) await call(tag);
  const s = await stats(env);
  assert.equal(s.last_7_days.free_checks, 2, "an unknown tag is an ordinary outside call");
  assert.equal(s.last_7_days.own_checks, tag ? 1 : 0);
  assert.equal(s.last_7_days.free_caller_days, 1);
});

test("sweep wallets are reported apart from paid demand, including days counted before they were listed", async () => {
  const sweep = "0xEDA6e1203f26d0e68a0D57C10317aE03A093d776";
  const env = { SIGNUPS: kv() };
  await countPaid(env, "checks", { payer: sweep }, "$0.01");
  await countPaid(env, "checks", { payer: sweep }, "$0.01");
  await countPaid(env, "checks", { payer: "0xA1D1000000000000000000000000000000001978" }, "$0.01");
  const before = await stats(env);
  assert.equal(before.last_7_days.checks, 3, "without the list, everything counts");
  const s = await stats({ ...env, SWEEP_PAYERS: ` ${sweep.toLowerCase()} ,0xother` });
  assert.equal(s.last_7_days.checks, 1);
  assert.equal(s.last_7_days.payers, 1);
  assert.equal(s.last_7_days.usd, 0.01);
  assert.equal(s.last_7_days.sweep_checks, 2);
  assert.deepEqual(Object.keys(s.days[0].payers), ["0xa1d1...1978"]);
});
