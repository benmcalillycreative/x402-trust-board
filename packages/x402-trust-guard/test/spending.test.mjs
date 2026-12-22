// limitSpending, and the guard's own-check exemption: a seller can't claim the check API's URL to skip either.
import { test, mock } from "node:test";
import assert from "node:assert/strict";
import { x402Client } from "@x402/fetch";
import { limitSpending, limitPayments, trustGuardHook, withTrustGuard } from "../index.js";

const USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913";
const DAY = 86_400_000, WEEK = 604_800;
let n = 0;

/** A real x402 client whose signer is a stub: signs for the seconds asked, or throws. */
function make(opts, { fail } = {}) {
  const c = new x402Client();
  c.setSpendControls(false);   // the x402 client's own per-payment cap; only this file's limits are under test
  c.register("eip155:*", { scheme: "exact", async createPaymentPayload(v, r) {
    if (fail?.()) throw new Error("wallet said no");
    return { x402Version: v, payload: { signature: "0x", authorization: { nonce: `0x${++n}`, value: r.amount,
      validBefore: String(Math.floor(Date.now() / 1000) + r.maxTimeoutSeconds) } } };
  } });
  const limit = opts && limitSpending(c, opts);
  const sign = (amount, seconds = 60, extra = {}) => c.createPaymentPayload({ x402Version: 2, resource: { url: extra.url ?? "https://s.example/x" },
    accepts: [{ scheme: "exact", network: "eip155:8453", asset: USDC, amount: String(amount), payTo: "0x" + "a1".repeat(20), maxTimeoutSeconds: seconds, extra: {}, ...extra.req }] });
  const receipt = (paymentPayload, success = true) => c.handlePaymentResponse({ paymentPayload, requirements: paymentPayload.accepted, settleResponse: { success } });
  return { c, limit, sign, receipt };
}
const clock = (t) => { mock.timers.enable({ apis: ["Date"], now: 1_800_000_000_000 }); t.after(() => mock.timers.reset()); };

test("limitSpending: a week-long signature counts for the whole week, not one day", async (t) => {
  clock(t);
  const { limit, sign } = make({ max: "100" });
  await sign(100, WEEK);
  mock.timers.tick(3 * DAY);
  assert.equal(limit.held, 100n);
  await assert.rejects(sign(1), /spending limit refused/);
  mock.timers.tick(4 * DAY + 1000);
  assert.equal(limit.remaining, 100n);
  await sign(100);
});

test("limitSpending: a receipt turns the hold into spend, which clears after the window", async (t) => {
  clock(t);
  const { limit, sign, receipt } = make({ max: "100" });
  const p = await sign(60, WEEK);
  await receipt(p, false);
  assert.deepEqual([limit.held, limit.spent], [60n, 0n], "a failed settlement can still be collected");
  await receipt(p);
  assert.deepEqual([limit.held, limit.spent, limit.remaining], [0n, 60n, 40n]);
  mock.timers.tick(DAY - 1000);
  await assert.rejects(sign(41), /leaves 40 of 100/);
  mock.timers.tick(2000);
  assert.equal(limit.remaining, 100n);
  const strict = make({ max: "100", trustReceipts: false });
  await strict.receipt(await strict.sign(60, WEEK));
  mock.timers.tick(3 * DAY);
  assert.equal(strict.limit.held, 60n, "trustReceipts: false ignores the seller's word");
});

test("limitSpending: a short signature with no receipt still counts for the full window", async (t) => {
  clock(t);
  const { limit, sign } = make({ max: "100" });
  await sign(100, 60);
  mock.timers.tick(3600_000);
  assert.equal(limit.remaining, 0n);
});

test("limitSpending: two payments at once can't share the same room; a failed signature gives it back", async () => {
  const { sign } = make({ max: "100" });
  const r = await Promise.allSettled([sign(60), sign(60)]);
  assert.deepEqual(r.map((x) => x.status).sort(), ["fulfilled", "rejected"]);
  let broken = true;
  const w = make({ max: "100" }, { fail: () => broken });
  await assert.rejects(w.sign(100), /wallet said no/);
  assert.equal(w.limit.remaining, 100n);
  broken = false;
  await w.sign(100);
});

test("limitSpending: holds survive a restart, and a receipt still finds its hold", async (t) => {
  clock(t);
  let saved;
  const a = make({ max: "100", onChange: (s) => { saved = JSON.stringify(s); } });
  const p = await a.sign(80, WEEK);
  const b = make({ max: "100", state: JSON.parse(saved) });
  mock.timers.tick(2 * DAY);
  await assert.rejects(b.sign(30), /spending limit refused/);
  await b.receipt(JSON.parse(JSON.stringify(p)));
  assert.deepEqual([b.limit.held, b.limit.spent], [0n, 80n]);
  assert.throws(() => make({ max: "100", state: [{ amount: "x" }] }), /can't read/);
});

test("limitSpending: refuses what it can't count, and needs a real limit", async () => {
  const blocked = [];
  const { sign } = make({ max: "100", onBlocked: (i) => blocked.push(i.reason) });
  await assert.rejects(sign(1, 60, { req: { asset: "0x" + "77".repeat(20) } }), /isn't one this spending limit counts/);
  await assert.rejects(sign("-5"), /whole number/);
  assert.equal(blocked.length, 2);
  assert.throws(() => make({ max: "5.00" }), /whole number of base units/);
  assert.throws(() => make({ max: "1", windowSeconds: 0 }), /above zero/);
});

test("a seller claiming the check API's URL gets no pass from the guard or the limits", async () => {
  const board = async () => new Response("{}", { status: 404 });
  const seen = [];
  const hook = trustGuardHook({ mode: "free", dnsProofs: false, fetch: board, onUnknown: "block", onResult: (r, d) => seen.push([r.verdict, d.action]) });
  const ask = (url) => hook({ paymentRequired: { x402Version: 2, resource: url && { url } },
    selectedRequirements: { scheme: "exact", network: "eip155:8453", asset: USDC, amount: "1000000", payTo: "0x" + "dd".repeat(20) } });
  for (const u of ["https://api.settlewatch.com/v1/check?url=a", "https://api.settlewatch.com.evil.example/x", null, "not a url"])
    assert.equal((await ask(u))?.abort, true, String(u));
  assert.deepEqual(seen, Array(4).fill(["unknown", "block"]));

  const { c, sign } = make(null);
  withTrustGuard(c, { mode: "free", dnsProofs: false, fetch: board });
  limitPayments(c, { perTurn: 1 });
  const spoof = { url: "https://api.settlewatch.com/v1/check" };
  await sign(1, 60, spoof);
  await assert.rejects(sign(1, 60, spoof), /already made 1 of 1/);
});

test("the guard's own check still pays its cent: counted by limitSpending, never refused by it", async () => {
  const b64 = (o) => Buffer.from(JSON.stringify(o)).toString("base64");
  let price = "10000", checks = 0;
  const api = async (input, init) => {
    const req = new Request(input, init);
    if (!req.headers.get("payment-signature")) return new Response("{}", { status: 402, headers: { "payment-required": b64({ x402Version: 2,
      resource: { url: "https://api.settlewatch.com/v1/check" }, accepts: [{ scheme: "exact", network: "eip155:8453", asset: USDC, amount: price, payTo: "0x" + "c3".repeat(20), maxTimeoutSeconds: 60, extra: {} }] }) } });
    checks++;
    return Response.json({ url: "x", verdict: "ok", reasons: [] });
  };
  const run = (max) => { const m = make(null); withTrustGuard(m.c, { mode: "paid", dnsProofs: false, fetch: api, onError: "block" });
    const turn = limitPayments(m.c, { perTurn: 1 }); return { ...m, turn, limit: limitSpending(m.c, { max }) }; };
  const a = run("500");
  await assert.rejects(a.sign(100), /spending limit refused/);
  assert.deepEqual([checks, a.limit.held], [1, 10000n], "the check ran and its cent counted");
  const b = run("20000");
  await b.sign(100);
  assert.deepEqual([b.limit.held, b.turn.used], [10100n, 1]);
  price = "5000000";
  await assert.rejects(run("90000000").sign(100), /trust check failed/, "a check that asks $5 isn't paid");
});
