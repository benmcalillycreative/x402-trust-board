// Demand counts: hosts only, known and unknown kept apart, capped per day, and nothing else stored.
import { test } from "node:test";
import assert from "node:assert/strict";
import { countDemand, demand } from "../src/demand.js";

function kv() {
  const m = new Map();
  return {
    m,
    async get(k) { return m.has(k) ? m.get(k) : null; },
    async put(k, v) { m.set(k, v); },
    async list({ prefix }) { return { keys: [...m.keys()].filter((k) => k.startsWith(prefix)).map((name) => ({ name })), list_complete: true }; },
  };
}

test("counts checks per seller host, known and unknown apart", async () => {
  const env = { SIGNUPS: kv() };
  await countDemand(env, "API.Example.com", true);
  await countDemand(env, "api.example.com", true);
  await countDemand(env, "new-seller.dev", false);
  await countDemand(env, "bad host/with path", true);
  const d = await demand(env);
  assert.deepEqual(d.totals, { checked: { "api.example.com": 2 }, unknown: { "new-seller.dev": 1 } });
  assert.equal([...env.SIGNUPS.m.keys()].length, 1);
  assert.ok(![...env.SIGNUPS.m.values()].some((v) => v.includes("/")), "no paths or URLs stored");
});
