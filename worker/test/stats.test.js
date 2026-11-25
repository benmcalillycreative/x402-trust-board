// Usage numbers: paid and free counts kept apart, free callers counted without storing addresses.
import { test } from "node:test";
import assert from "node:assert/strict";
import { countPaid, countFree, stats } from "../src/stats.js";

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
  assert.deepEqual(s.last_7_days, { checks: 1, plans: 0, usd: 0.01, payers: 1, free_checks: 3, free_caller_days: 2 });
  assert.deepEqual(Object.keys(s.days[0].payers), ["0xa1d1...1978"], "shortened in plain ASCII");
  const keys = [...env.SIGNUPS.m.keys()].sort();
  assert.ok(keys[0].startsWith("fr:") && keys[1].startsWith("st:"), "free counts never share a record with payments");
  assert.ok(![...env.SIGNUPS.m.values()].some((v) => /\d+\.\d+\.\d+\.\d+/.test(v)), "no network addresses stored");
});
