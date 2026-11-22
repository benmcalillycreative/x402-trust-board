import test from "node:test";
import assert from "node:assert/strict";
import { withPayeeName, _clearPayeeCache } from "../src/payee.js";
import { parseTarget } from "../src/check.js";

const PAY = "0x" + "ab".repeat(20);
const target = parseTarget("https://api.acme.example/v1/quote");
const seller = { host: "api.acme.example", endpoints: [
  { resource: "https://api.acme.example/v1/quote", network: "eip155:8453", payee_name: "acme.402api.eth", flags: [] },
  { resource: "https://api.acme.example/v1/plain", network: "eip155:8453", flags: [] },
] };
const base = () => ({ url: target.url, host: target.host, verdict: "ok", reasons: [] });

function fake(verdict, reason) {
  const calls = [];
  const verify = async (pr, origin) => { calls.push({ pr, origin }); return [{ verdict, reason, accepts_index: 0, name: "acme.402api.eth", checked_at: "x" }]; };
  return { verify, calls, reader: {} };
}

test("a bound payee adds a reason and keeps ok; origin comes from the URL the caller will contact", async () => {
  _clearPayeeCache();
  const f = fake(true, "payee-bound");
  const r = await withPayeeName({}, base(), seller, target, PAY, f);
  assert.equal(r.verdict, "ok");
  assert.equal(r.payee_name.verdict, true);
  assert.match(r.reasons.at(-1), /acme\.402api\.eth/);
  assert.equal(f.calls[0].origin, "https://api.acme.example");
  assert.deepEqual(f.calls[0].pr.accepts, [{ network: "eip155:8453", payTo: PAY }]);
});

test("an address or origin the name doesn't list is avoid; a lapsed name is caution; a failed read changes nothing", async () => {
  _clearPayeeCache();
  assert.equal((await withPayeeName({}, base(), seller, target, PAY, fake(false, "payto-not-listed"))).verdict, "avoid");
  _clearPayeeCache();
  assert.equal((await withPayeeName({}, base(), seller, target, PAY, fake(false, "origin-not-listed"))).verdict, "avoid");
  _clearPayeeCache();
  assert.equal((await withPayeeName({}, base(), seller, target, PAY, fake(false, "name-expired"))).verdict, "caution");
  _clearPayeeCache();
  const r = await withPayeeName({}, base(), seller, target, PAY, fake("inconclusive", "resolution-failed"));
  assert.equal(r.verdict, "ok");
  assert.equal(r.payee_name.verdict, "inconclusive");
  _clearPayeeCache();
  const thrown = await withPayeeName({}, base(), seller, target, PAY, { reader: {}, verify: async () => { throw new Error("rpc down"); } });
  assert.equal(thrown.verdict, "ok");
  assert.equal(thrown.payee_name.reason, "resolution-failed");
});

test("nothing happens without a declared name or a payTo, and verdicts are cached", async () => {
  _clearPayeeCache();
  const f = fake(true, "payee-bound");
  const plain = parseTarget("https://api.acme.example/v1/plain");
  assert.equal((await withPayeeName({}, base(), seller, plain, PAY, f)).payee_name, undefined);
  assert.equal((await withPayeeName({}, base(), seller, target, undefined, f)).payee_name, undefined);
  assert.equal((await withPayeeName({}, base(), null, target, PAY, f)).payee_name, undefined);
  await withPayeeName({}, base(), seller, target, PAY, f);
  await withPayeeName({}, base(), seller, target, PAY, f);
  assert.equal(f.calls.length, 1);
});
