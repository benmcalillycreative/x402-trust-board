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
  assert.deepEqual(d.totals, { checked: { "api.example.com": 2 }, unknown: { "new-seller.dev": 1 }, verdicts: {}, stopped: 0, stopped_share: null });
  assert.equal([...env.SIGNUPS.m.keys()].length, 1);
  assert.ok(![...env.SIGNUPS.m.values()].some((v) => v.includes("/")), "no paths or URLs stored");
});

test("counts verdicts as totals only, and skips Settle Watch's own calls", async () => {
  const env = { SIGNUPS: kv() };
  await countDemand(env, "a.example.com", true, "ok");
  await countDemand(env, "a.example.com", true, "ok");
  await countDemand(env, "b.example.com", true, "avoid");
  await countDemand(env, "c.example.com", false, "unknown");
  await countDemand(env, "b.example.com", true, "not-a-verdict");
  await countDemand({ ...env, OWN_CALL: true }, "b.example.com", true, "avoid");
  const d = await demand(env);
  assert.deepEqual(d.totals.verdicts, { ok: 2, avoid: 1, unknown: 1 });
  assert.equal(d.totals.stopped, 1);
  assert.equal(d.totals.stopped_share, 25);
  const day = JSON.parse([...env.SIGNUPS.m.values()][0]);
  assert.deepEqual(day.verdicts, { ok: 2, avoid: 1, unknown: 1 }, "verdicts aren't tied to a host");
});
