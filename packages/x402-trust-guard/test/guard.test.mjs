// End to end with a real x402 client (throwaway key), a fake seller, a fake board and a fake
// check API. Nothing touches a chain: the fakes accept any signature.
import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import fs from "node:fs";
import { generatePrivateKey, privateKeyToAccount } from "viem/accounts";
import { wrapFetchWithPayment, x402Client } from "@x402/fetch";
import { ExactEvmScheme } from "@x402/evm/exact/client";
import { withTrustGuard, trustGuardHook, checkFree, limitPayments, reusePaymentOnRetry, expectPurchase, blockedBy, PaymentBlocked } from "../index.js";
import { ProofCache, dnsNames, joinTxt, reconcile } from "../proofs.js";

const USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913";
const GOOD = "0x" + "a1".repeat(20);
const BAD = "0x" + "dd".repeat(20);
const SWAP = "0x" + "5a".repeat(20);  // a swapped address the fake API doesn't know about
const NEW = "0x" + "ee".repeat(20);   // a legitimate rotation the board hasn't seen yet
let dns = [], dnsQueries = 0;         // the seller's live _x402-payto records
const HOST = "seller.example";
let server, base, paid = [], checks = 0, sigs = [], flakyDrops = 0;
let checkQueries = [], receiptLies = false;   // what the fake check API was asked; make its receipt name another amount

const SELLER = {
  host: HOST, name: "Seller", grade: "A", generated_at: new Date().toISOString(),
  payout: { verified: true, proofs: [{ address: GOOD, level: "dns_signed" }] },
  endpoints: [
    { resource: "https://seller.example/good", grade: "A", score: 95, listed_pay_to: GOOD, flags: [] },
    { resource: "https://seller.example/flagged", grade: "B", score: 80, listed_pay_to: GOOD,
      flags: [{ code: "overcharge_10x", severity: "red", text: "Asks 10x its listed price" }] },
  ],
};

function required(url, payTo) {
  const pr = { x402Version: 2, resource: { url }, accepts: [{ scheme: "exact", network: "eip155:8453", amount: "1000",
    asset: USDC, payTo, maxTimeoutSeconds: 60, extra: { name: "USD Coin", version: "2" } }] };
  return Buffer.from(JSON.stringify(pr)).toString("base64");
}

before(async () => {
  server = http.createServer((req, res) => {
    const url = new URL(req.url, base);
    const signed = req.headers["payment-signature"] || req.headers["x-payment"];
    if (url.pathname === "/dns") {
      dnsQueries++;
      const body = dns.length
        ? { Status: 0, Answer: dns.map((a) => ({ name: url.searchParams.get("name"), type: 16, TTL: 300, data: `"v=x402payto1; a=${a}"` })) }
        : { Status: 3, Authority: [{ TTL: 900 }] };
      res.writeHead(200, { "content-type": "application/dns-json" }); return res.end(JSON.stringify(body));
    }
    if (url.pathname === `/board/seller/${HOST}.json`) { res.writeHead(200); return res.end(JSON.stringify(SELLER)); }
    if (url.pathname.startsWith("/board/seller/")) { res.writeHead(404); return res.end("{}"); }
    if (url.pathname === "/api/v1/check") {
      if (!signed) { res.writeHead(402, { "payment-required": required(`${base}/api/v1/check`, "0x" + "c3".repeat(20)) }); return res.end("{}"); }
      checks++;
      const target = url.searchParams.get("url");
      const p = Object.fromEntries(url.searchParams);
      checkQueries.push(p);
      const v = target.endsWith("/flagged") || url.searchParams.get("payTo")?.toLowerCase() === BAD ? "avoid" : "ok";
      const checked = receiptLies === "old" ? { url: target, pay_to: p.payTo ?? null }
        : { url: target, pay_to: p.payTo ?? null, amount: receiptLies ? "1" : p.amount ?? null,
          network: p.network ?? null, asset: p.asset ?? null };
      res.writeHead(200, { "content-type": "application/json" });
      return res.end(JSON.stringify({ url: target, host: HOST, verdict: v, reasons: [v === "avoid" ? "red flag" : "fine"],
        receipt: { v: 1, checked, verdict: v } }));
    }
    // The fake seller: /good and /flagged ask GOOD, /hijacked asks BAD. The URL the client sees is
    // https://seller.example/..., routed here by the fetch shim below.
    const payTo = { "/hijacked": BAD, "/swapped": SWAP, "/rotated": NEW }[url.pathname] || GOOD;
    if (!signed) { res.writeHead(402, { "payment-required": required(`https://${HOST}${url.pathname}`, payTo) }); return res.end("{}"); }
    sigs.push(signed);
    // /flaky drops the connection the first time a payment arrives (outcome unknown to the buyer).
    if (url.pathname === "/flaky" && flakyDrops > 0) { flakyDrops--; return req.socket.destroy(); }
    // /refuse turns the payment down with a fresh 402: nothing was charged.
    if (url.pathname === "/refuse") { res.writeHead(402, { "payment-required": required(`https://${HOST}/refuse`, payTo) }); return res.end("{}"); }
    paid.push(url.pathname);
    const receipt = Buffer.from(JSON.stringify({ success: true, transaction: "0x" + "ab".repeat(32), network: "eip155:8453", payer: GOOD })).toString("base64");
    res.writeHead(200, url.pathname === "/flaky" ? { "payment-response": receipt } : {}); res.end("paid content");
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  base = `http://127.0.0.1:${server.address().port}`;
});
after(() => server.close());

// Route https://seller.example/* to the local fake seller.
const shim = (input, init) => {
  const req = input instanceof Request ? input : new Request(input, init);
  const u = new URL(req.url);
  if (u.hostname === HOST) return fetch(new Request(`${base}${u.pathname}${u.search}`, req));
  return fetch(req);
};

function client(opts, extra) {
  const c = new x402Client().register("eip155:*", new ExactEvmScheme(privateKeyToAccount(generatePrivateKey())));
  withTrustGuard(c, { board: `${base}/board/`, api: `${base}/api`, doh: `${base}/dns`, fetch: shim, ...opts });
  extra?.(c);
  return wrapFetchWithPayment(shim, c);
}

test("free mode: pays a good endpoint, refuses a flagged one and a hijacked address", async () => {
  paid = [];
  const pay = client({ mode: "free" });
  assert.equal((await pay(`https://${HOST}/good`)).status, 200);
  await assert.rejects(pay(`https://${HOST}/flagged`), /blocked a payment/);
  await assert.rejects(pay(`https://${HOST}/hijacked`), /isn't in the payout proof/);
  assert.deepEqual(paid, ["/good"]);
});

test("the default is free: it blocks the same sellers and never asks or pays the check API", async () => {
  for (const opts of [{}, { mode: undefined }]) {
    paid = []; sigs = []; checks = 0;
    const pay = client(opts);
    assert.equal((await pay(`https://${HOST}/good`)).status, 200);
    await assert.rejects(pay(`https://${HOST}/flagged`), /blocked a payment/);
    await assert.rejects(pay(`https://${HOST}/hijacked`), /isn't in the payout proof/);
    assert.deepEqual(paid, ["/good"]);
    assert.equal(checks, 0);
    assert.equal(sigs.length, 1, "the seller's own payment is the only one signed");
  }
});

test("the default still blocks a wallet the seller's DNS rules out when the board is unreachable", async () => {
  dns = [GOOD]; paid = [];
  try {
    const pay = client({ board: "http://127.0.0.1:9/" });
    assert.equal((await pay(`https://${HOST}/good`)).status, 200);
    await assert.rejects(pay(`https://${HOST}/hijacked`), /blocked a payment/);
    assert.deepEqual(paid, ["/good"]);
  } finally { dns = []; }
});

test("onReceipt with no mode still picks paid checks, and mode: free still wins over it", async () => {
  checks = 0;
  const receipts = [];
  await client({ onReceipt: (r) => receipts.push(r) })(`https://${HOST}/good`);
  assert.equal(checks, 1);
  assert.equal(receipts.length, 1);
  await client({ mode: "free", onReceipt: (r) => receipts.push(r) })(`https://${HOST}/good`);
  assert.equal(checks, 1);
});

test("blockedBy: recovers the guard's result from the error @x402/fetch throws", async () => {
  const pay = client({ mode: "free" });
  const err = await pay(`https://${HOST}/hijacked`).then(() => null, (e) => e);
  assert.ok(err && !(err instanceof PaymentBlocked));   // the x402 client rewrapped it
  const r = blockedBy(err);
  assert.equal(r?.verdict, "avoid");
  assert.equal(r.url, `https://${HOST}/hijacked`);
  assert.equal(r.pay_to.address.toLowerCase(), BAD);
  assert.equal(blockedBy(new Error("connection reset")), null);
  assert.equal(blockedBy(new Error("outer", { cause: err })), r);   // found through a cause chain
  assert.equal(blockedBy(undefined), null);
  // A look-alike message the guard never produced doesn't resolve to a result.
  assert.equal(blockedBy(new Error("x402-trust-guard blocked a payment to https://x.example/: nope")), null);
});

test("trustGuardHook: the bare hook (AgentKit's beforePayment) blocks the same payments", async () => {
  paid = [];
  // What AgentKit's x402 action provider does with a beforePayment option: register it on a client it built.
  const c = new x402Client().register("eip155:*", new ExactEvmScheme(privateKeyToAccount(generatePrivateKey())));
  c.onBeforePaymentCreation(trustGuardHook({ board: `${base}/board/`, doh: `${base}/dns`, fetch: shim }));
  const pay = wrapFetchWithPayment(shim, c);
  assert.equal((await pay(`https://${HOST}/good`)).status, 200);
  const err = await pay(`https://${HOST}/hijacked`).then(() => null, (e) => e);
  assert.equal(blockedBy(err)?.verdict, "avoid");
  assert.deepEqual(paid, ["/good"]);
  assert.throws(() => trustGuardHook({ mode: "paid" }), /needs `client`/);
});

test("paid mode: one check per endpoint, cached, and the check itself isn't checked", async () => {
  paid = []; checks = 0;
  const pay = client({ mode: "paid" });
  assert.equal((await pay(`https://${HOST}/good`)).status, 200);
  assert.equal((await pay(`https://${HOST}/good`)).status, 200);
  assert.equal(checks, 1, "second payment to the same endpoint uses the cached verdict");
  await assert.rejects(pay(`https://${HOST}/flagged`), /blocked a payment/);
  assert.deepEqual(paid, ["/good", "/good"]);
});

function hookOf(opts) {
  const c = new x402Client();
  let hook;
  c.onBeforePaymentCreation = (h) => { hook = h; return c; };
  withTrustGuard(c, { mode: "free", board: `${base}/board/`, doh: `${base}/dns`, fetch: shim, ...opts });
  return hook;
}

test("unknown sellers pass by default and can be blocked", async () => {
  const res = await checkFree("https://nobody.example/x", null, { board: `${base}/board/`, fetch: shim });
  assert.equal(res.verdict, "unknown");
  const args = { paymentRequired: { resource: { url: "https://nobody.example/x" } }, selectedRequirements: { payTo: GOOD } };
  assert.equal(await hookOf({})(args), undefined);
  assert.equal((await hookOf({ onUnknown: "block" })(args)).abort, true);
});

test("onResult records what the agent did with an unknown seller, and which setting decided it", async () => {
  const args = { paymentRequired: { resource: { url: "https://nobody.example/x" } }, selectedRequirements: { payTo: GOOD } };
  const seen = [];
  await hookOf({ onResult: (r, d) => seen.push([r.verdict, d]) })(args);
  await hookOf({ onUnknown: "block", onResult: (r, d) => seen.push([r.verdict, d]) })(args);
  assert.deepEqual(seen.map(([v, d]) => [v, d.action, d.policy]), [
    ["unknown", "proceed", "onUnknown: allow"],
    ["unknown", "block", "onUnknown: block"],
  ]);
  assert.match(seen[0][1].answer_sha256, /^[0-9a-f]{64}$/);
  assert.equal(seen[0][1].answer_sha256, seen[1][1].answer_sha256, "same answer, same hash");
  const errs = [];
  await hookOf({ board: "http://127.0.0.1:1/", onResult: (r, d) => errs.push([r.verdict, d]) })(
    { paymentRequired: { resource: { url: `https://${HOST}/good` } }, selectedRequirements: { payTo: GOOD } });
  assert.deepEqual(errs.map(([v, d]) => [v, d.action, d.policy]), [["error", "proceed", "onError: allow"]]);
  assert.equal(errs[0][1].answer_sha256, null, "no board answer, no hash");
  assert.equal(errs[0][1].answer_signed, false);
});

test("a failed check allows by default and blocks when asked", async () => {
  const mk = (onError) => hookOf({ onError, board: "http://127.0.0.1:1/" });
  const args = { paymentRequired: { resource: { url: `https://${HOST}/good` } }, selectedRequirements: { payTo: GOOD } };
  assert.equal(await mk("allow")(args), undefined);
  assert.equal((await mk("block")(args)).abort, true);
});

test("live DNS proof: a swapped payTo is blocked before any check is bought; the normal path costs no lookups", async () => {
  dns = [GOOD]; dnsQueries = 0; paid = []; checks = 0;
  const pay = client({ mode: "paid" });
  assert.equal((await pay(`https://${HOST}/good`)).status, 200);
  assert.equal((await pay(`https://${HOST}/good`)).status, 200);
  assert.equal(dnsQueries, 1, "one lookup, then cached by TTL");
  await assert.rejects(pay(`https://${HOST}/swapped`), /isn't in the payout proof/);
  assert.equal(dnsQueries, 1, "the re-check is rate-limited right after a lookup");
  assert.equal(checks, 1, "no paid check was bought for the swapped address");
  assert.deepEqual(paid, ["/good", "/good"]);
  dns = [];
});

test("live DNS proof: an address new to the seller's proof is held (spec 7), unless onNewPayout allows it", async () => {
  dns = [GOOD, NEW]; paid = [];
  const seen = [];
  let pay = client({ mode: "free", onResult: (r) => seen.push(r) });
  await assert.rejects(pay(`https://${HOST}/rotated`), /72-hour hold/);
  assert.deepEqual(paid, [], "a domain takeover looks like this at first: not paid by default");
  let r = seen.at(-1);
  assert.deepEqual([r.verdict, r.pay_to.on_hold, r.dns_outcome], ["avoid", true, "verified"]);
  pay = client({ mode: "free", onNewPayout: "allow", onResult: (r) => seen.push(r) });
  assert.equal((await pay(`https://${HOST}/rotated`)).status, 200);
  assert.deepEqual(paid, ["/rotated"]);
  r = seen.at(-1);
  assert.equal(r.verdict, "caution");
  dns = [];
});

test("held payout, waiting list: a small payment goes through, a larger one asks a person", async () => {
  dns = [GOOD, NEW]; paid = [];
  const seen = [];
  // The fake 402 asks 1000 units of Base USDC: $0.001.
  let pay = client({ mode: "free", newPayoutAllowUsd: 0.01, onResult: (r) => seen.push(r) });
  assert.equal((await pay(`https://${HOST}/rotated`)).status, 200);
  let r = seen.at(-1);
  assert.deepEqual([r.verdict, r.hold_decision], ["caution", "small_amount"]);
  assert.ok(r.reasons.some((x) => x.includes("within newPayoutAllowUsd")));

  // Above the allowance: the reviewer decides, and only `true` lets it through.
  const asked = [];
  pay = client({ mode: "free", newPayoutAllowUsd: 0.0001, onResult: (r) => seen.push(r),
    onNewPayoutReview: (info) => { asked.push(info); return true; } });
  assert.equal((await pay(`https://${HOST}/rotated`)).status, 200);
  assert.equal(seen.at(-1).hold_decision, "reviewed");
  assert.equal(asked[0].usd, 0.001);
  assert.equal(asked[0].payTo.toLowerCase(), NEW);
  assert.equal(asked[0].host, HOST);

  for (const review of [() => false, () => "yes", () => { throw new Error("pager down"); }]) {
    pay = client({ mode: "free", newPayoutAllowUsd: 0.0001, onNewPayoutReview: review, onResult: (r) => seen.push(r) });
    await assert.rejects(pay(`https://${HOST}/rotated`), /72-hour hold/);
    assert.equal(seen.at(-1).hold_decision, "review_declined");
  }
  pay = client({ mode: "free", onNewPayoutReview: () => new Promise(() => {}), newPayoutReviewTimeoutMs: 50,
    onResult: (r) => seen.push(r) });
  await assert.rejects(pay(`https://${HOST}/rotated`), /72-hour hold/);
  assert.ok(seen.at(-1).reasons.some((x) => x.includes("didn't answer")));

  // Without a waiting list, the hold blocks as before.
  pay = client({ mode: "free", onResult: (r) => seen.push(r) });
  await assert.rejects(pay(`https://${HOST}/rotated`), /72-hour hold/);
  assert.equal(seen.at(-1).hold_decision, "blocked");
  assert.equal(paid.length, 2);
  dns = [];
});

test("held payout: the waiting list never relaxes a payment that has another red flag", async () => {
  dns = [GOOD, NEW]; paid = [];
  const seen = [];
  for (const opts of [{ onNewPayout: "allow" }, { newPayoutAllowUsd: 100 }, { onNewPayoutReview: () => true }]) {
    const pay = client({ mode: "free", ...opts, onResult: (r) => seen.push(r) });
    await assert.rejects(pay(`https://${HOST}/flagged`), /blocked a payment/);
    assert.equal(seen.at(-1).verdict, "avoid");
    assert.equal(seen.at(-1).hold_decision, undefined);
  }
  assert.deepEqual(paid, []);
  dns = [];
});

test("proof cache: TTL, a live re-check only on a miss, rate-limited, shared hosting skipped", async () => {
  let t = 0, n = 0, files = 0, records = [GOOD];
  const f = async (url) => {
    if (String(url).includes("/.well-known/")) { files++; return new Response("", { status: 404 }); }  // no forwarded list
    n++; return new Response(JSON.stringify({ Status: 0, Answer: records.map((a) => ({ type: 16, TTL: 600, data: `"v=x402payto1; " "a=${a}"` })) }));
  };
  const pc = new ProofCache({ fetch: f, doh: "https://doh.test/q", now: () => t });
  assert.equal((await pc.check("api.seller.example", GOOD)).status, "match");
  assert.equal(n, 2, "host and parent looked up once");
  assert.equal((await pc.check("api.seller.example", GOOD)).status, "match");
  assert.equal(n, 2, "cached");
  t = 30e3;
  assert.equal((await pc.check("api.seller.example", NEW)).status, "mismatch");
  assert.equal(n, 2, "no re-check within a minute of the last lookup");
  assert.equal(files, 1, "before a mismatch, the host's file is read once for a forwarded list");
  await pc.check("api.seller.example", NEW);
  assert.equal(files, 1, "and cached with the DNS entry");
  t = 90e3; records = [GOOD, NEW];
  assert.equal((await pc.check("api.seller.example", NEW)).status, "match", "after a minute a miss re-checks live and finds the rotation");
  assert.equal(n, 4);
  t = 90e3 + 601e3;
  await pc.check("api.seller.example", GOOD);
  assert.equal(n, 6, "expired after the record's TTL");
  assert.equal((await pc.check("x.onrender.com", GOOD)).status, "none");
  assert.deepEqual(dnsNames("a.b.co.uk"), ["a.b.co.uk", "b.co.uk"]);
  assert.equal(joinTxt('"v=x402payto1; a=0x1" "; s=0xab"'), "v=x402payto1; a=0x1; s=0xab");
  const failing = new ProofCache({ fetch: async () => { throw new Error("offline"); } });
  assert.equal((await failing.check("api.seller.example", GOOD)).status, "error", "DNS down never blocks by itself");
  assert.equal(reconcile({ verdict: "ok", reasons: [], pay_to: { address: SWAP } }, { status: "error" }).verdict, "ok");
});

test("proof cache: a c= proof counts only on its network, and results say whether DNSSEC validated (spec 3.1, 6.2)", async () => {
  let ad = true;
  const f = async (url) => {
    if (String(url).includes("/.well-known/")) return new Response("", { status: 404 });
    return new Response(JSON.stringify({ Status: 0, AD: ad,
      Answer: [{ type: 16, TTL: 600, data: `"v=x402payto1; a=${GOOD}; c=eip155:8453"` }] }));
  };
  let pc = new ProofCache({ fetch: f, doh: "https://doh.test/q", now: () => 0 });
  let r = await pc.check("api.seller.example", GOOD, { network: "eip155:8453" });
  assert.deepEqual([r.outcome, r.level, r.network, r.dnssec], ["verified", "dns", "eip155:8453", "validated"]);
  r = await pc.check("api.seller.example", GOOD, { network: "eip155:10" });
  assert.equal(r.outcome, "absent", "the seller's own address moved to another chain isn't verified there");
  assert.equal((await pc.check("api.seller.example", SWAP, { network: "eip155:10" })).outcome, "absent");
  assert.equal((await pc.check("api.seller.example", SWAP, { network: "eip155:8453" })).outcome, "mismatch");
  assert.equal((await pc.check("api.seller.example", GOOD)).outcome, "absent", "a quote with no network");
  ad = false;
  pc = new ProofCache({ fetch: f, doh: "https://doh.test/q", now: () => 0 });
  assert.equal((await pc.check("api.seller.example", GOOD, { network: "eip155:8453" })).dnssec, "insecure");
  ad = undefined;
  pc = new ProofCache({ fetch: f, doh: "https://doh.test/q", now: () => 0 });
  assert.equal((await pc.check("api.seller.example", GOOD, { network: "eip155:8453" })).dnssec, "unknown");
  assert.equal(reconcile({ verdict: "ok", reasons: [], pay_to: { address: GOOD } },
    { status: "match", outcome: "verified", level: "dns", dnssec: "validated" }).dns_dnssec, "validated");
});

test("proof cache follows a CNAME at _x402-payto to records the seller keeps elsewhere (spec 3.1)", async () => {
  const f = async () => new Response(JSON.stringify({ Status: 0, Answer: [
    { name: "_x402-payto.seller.example.", type: 5, TTL: 120, data: "proofs.ops-team.example." },
    { name: "proofs.ops-team.example.", type: 16, TTL: 600, data: `"v=x402payto1; a=${GOOD}"` }] }));
  let t = 0, n = 0;
  const pc = new ProofCache({ fetch: async (...a) => { n++; return f(...a); }, doh: "https://doh.test/q", now: () => t });
  const r = await pc.check("seller.example", GOOD);
  assert.equal(r.status, "match");
  assert.equal(r.outcome, "verified");
  t = 121e3;
  await pc.check("seller.example", GOOD);
  assert.equal(n, 2, "cached for the CNAME's shorter TTL, not the TXT record's");
});

test("a _x402-payto CNAME to a name that doesn't exist is unchecked, not absent (spec 3.1)", async () => {
  const dangling = async () => new Response(JSON.stringify({ Status: 3, Answer: [
    { name: "_x402-payto.seller.example.", type: 5, TTL: 120, data: "proofs.typo-zone.example." }] }));
  const pc = new ProofCache({ fetch: dangling, doh: "https://doh.test/q" });
  const r = await pc.check("seller.example", GOOD);
  assert.equal(r.outcome, "unchecked");
  assert.match(r.error, /doesn't exist/);
  const plain = new ProofCache({ fetch: async () => new Response(JSON.stringify({ Status: 3 })), doh: "https://doh.test/q" });
  assert.equal((await plain.check("seller.example", GOOD)).outcome, "absent");
});

test("proof cache reports the spec's outcomes and the signature status (spec 6.2)", async () => {
  let txt = [];
  const f = async () => new Response(JSON.stringify({ Status: 0, Answer: txt.map((d) => ({ type: 16, TTL: 600, data: `"${d}"` })) }));
  const run = async (records, verify, payTo = GOOD) => {
    txt = records;
    return new ProofCache({ fetch: f, doh: "https://doh.test/q", verify, now: () => 0 }).check("seller.example", payTo);
  };
  assert.equal((await run([], null)).outcome, "absent");
  assert.equal((await run(["v=spf1 -all"], null)).outcome, "absent", "other TXT records aren't proofs");
  assert.equal((await run(["v=x402payto1; d=2026-11-19"], null)).outcome, "malformed", "no address");
  assert.equal((await run(["v=x402payto1; a=not-an-address"], null)).outcome, "malformed");
  let r = await run([`v=x402payto1; a=${GOOD}; d=2026-11-19; s=0xabc`], async () => true);
  assert.deepEqual([r.outcome, r.level, r.signature, r.issued], ["verified", "dns_signed", "valid", "2026-11-19"]);
  r = await run([`v=x402payto1; a=${GOOD}; d=2026-11-19; s=0xabc`], async () => null);
  assert.deepEqual([r.outcome, r.level, r.signature], ["verified", "dns", "unverifiable"], "a contract wallet isn't invalid");
  r = await run([`v=x402payto1; a=${GOOD}; d=2026-11-19; s=0xabc`], async () => false);
  assert.deepEqual([r.outcome, r.level, r.signature], ["verified", "dns", "invalid"], "a bad signature still binds the address");
  r = await run([`v=x402payto1; a=${GOOD}`], null);
  assert.deepEqual([r.outcome, r.signature], ["verified", "none"]);
  assert.equal((await run([`v=x402payto1; a=${GOOD}; s=0xabc`], async () => true, NEW)).outcome, "mismatch",
    "a mismatch whatever the signature says");
  const failing = new ProofCache({ fetch: async () => { throw new Error("offline"); } });
  assert.equal((await failing.check("seller.example", GOOD)).outcome, "unchecked");
  const out = reconcile({ verdict: "ok", reasons: [], pay_to: { address: GOOD } },
    { status: "match", outcome: "verified", level: "dns", signature: "invalid", issued: "2026-11-19" });
  assert.deepEqual([out.verdict, out.dns_outcome, out.dns_signature, out.dns_issued], ["ok", "verified", "invalid", "2026-11-19"]);
});

test("reconcile: an address the board holds as new stays blocked even when live DNS lists it", () => {
  // As verdict() builds it: the board holds NEW, so pay_to.on_hold (answers carry no address lists).
  const held = { verdict: "avoid", reasons: [], seller: { payout: { held_addresses: 1 } },
    pay_to: { address: NEW, contradicts_seller_proof: false, on_hold: true } };
  const out = reconcile(held, { status: "match", outcome: "verified", level: "dns_signed", signature: "valid" });
  assert.deepEqual([out.verdict, out.pay_to.on_hold], ["avoid", true]);
  // Bound to the domain, held (spec 6.2): not a contradiction of the proof. The hold is what stops the payment.
  assert.deepEqual([out.pay_to.contradicts_seller_proof, out.pay_to.proven_by_seller], [false, "dns_signed"]);
  assert.equal(out.reasons.filter((r) => /72-hour hold/.test(r)).length, 1);
  const plain = reconcile({ ...held, verdict: "ok", pay_to: { address: NEW, contradicts_seller_proof: false } },
    { status: "match", outcome: "verified", level: "dns" });
  assert.deepEqual([plain.verdict, plain.pay_to.proven_by_seller], ["ok", "dns"]);
});

test("proofs.js is the same file in the API and the guard", () => {
  const here = fs.readFileSync(new URL("../proofs.js", import.meta.url), "utf8");
  const api = fs.readFileSync(new URL("../../../worker/src/proofs.js", import.meta.url), "utf8");
  assert.equal(here, api, "packages/x402-trust-guard/proofs.js must stay a copy of worker/src/proofs.js");
});

test("verdict logic matches the API's copy", () => {
  const here = fs.readFileSync(new URL("../verdict.js", import.meta.url), "utf8");
  const api = fs.readFileSync(new URL("../../../worker/src/check.js", import.meta.url), "utf8");
  assert.equal(here, api, "packages/x402-trust-guard/verdict.js must stay a copy of worker/src/check.js");
});

test("limitPayments: one purchase per turn, the check's own cent doesn't count, newTurn resets", async () => {
  paid = []; checks = 0; dns = [];
  let limit, blocked = [];
  const pay = client({ mode: "paid" }, (c) => { limit = limitPayments(c, { onBlocked: (i) => blocked.push(i.url) }); });
  assert.equal((await pay(`https://${HOST}/good`)).status, 200);
  assert.equal(checks, 1, "the check API was paid, and that didn't use the turn's purchase");
  // The seller's reply says "the full version is at /premium": the agent tries, the lock refuses.
  await assert.rejects(pay(`https://${HOST}/premium`), /1 of 1 allowed payment/);
  assert.deepEqual(blocked, [`https://${HOST}/premium`]);
  assert.equal(limit.remaining, 0);
  limit.newTurn();
  assert.equal((await pay(`https://${HOST}/premium`)).status, 200);
  assert.deepEqual(paid, ["/good", "/premium"]);
});

test("limitPayments: a payment the seller turns down keeps its slot (the seller still holds the signature)", async () => {
  paid = []; dns = []; sigs = [];
  let limit;
  const pay = client({ mode: "free" }, (c) => { limit = limitPayments(c); });
  assert.equal((await pay(`https://${HOST}/refuse`)).status, 402);
  assert.equal(limit.used, 1);
  await assert.rejects(pay(`https://${HOST}/refuse`), /allowed payment/, "\"pay again\" can't take a second payment this turn");
  limit.newTurn();
  assert.equal((await pay(`https://${HOST}/good`)).status, 200);
});

test("limitPayments: returnSlotOnRefusal gives the slot back, as before 0.8", async () => {
  paid = []; dns = [];
  let limit;
  const pay = client({ mode: "free" }, (c) => { limit = limitPayments(c, { returnSlotOnRefusal: true }); });
  assert.equal((await pay(`https://${HOST}/refuse`)).status, 402);
  assert.equal(limit.used, 0);
  assert.equal((await pay(`https://${HOST}/good`)).status, 200);
  assert.equal(limit.used, 1);
});

test("reusePaymentOnRetry: a \"pay again\" 402 gets the same signed payment back, not a second one", async () => {
  paid = []; sigs = []; dns = [];
  const pay = client({ mode: "free" }, (c) => { reusePaymentOnRetry(c); limitPayments(c, { perTurn: 5 }); });
  assert.equal((await pay(`https://${HOST}/refuse`)).status, 402);
  assert.equal((await pay(`https://${HOST}/refuse`)).status, 402);
  assert.ok(sigs.length >= 2);
  assert.equal(new Set(sigs).size, 1, "every attempt carried the one signed payment, which settles at most once");
  await pay(`https://${HOST}/refuse`).catch(() => {});
  assert.notEqual(sigs.at(-1), sigs[0], "refused after a resend: the seller won't take it, so the next purchase is fresh");
});

test("reusePaymentOnRetry: a retry after a dropped connection resends the same payment; after a receipt it's new", async () => {
  paid = []; sigs = []; dns = []; flakyDrops = 1;
  let limit;
  const pay = client({ mode: "free" }, (c) => { reusePaymentOnRetry(c); limit = limitPayments(c, { perTurn: 2 }); });
  await assert.rejects(pay(`https://${HOST}/flaky`));               // paid, but the answer never came
  assert.equal((await pay(`https://${HOST}/flaky`)).status, 200);  // the retry
  assert.equal(sigs.length, 2);
  assert.equal(sigs[1], sigs[0], "the retry carried the same signed payment, so it can settle only once");
  assert.equal(limit.used, 1, "a retry of the same payment isn't a second purchase");
  assert.equal((await pay(`https://${HOST}/flaky`)).status, 200);  // a new, deliberate purchase
  assert.notEqual(sigs[2], sigs[1], "once the seller sent a receipt, the next purchase is signed fresh");
  assert.equal(limit.used, 2);
});

test("verifyReceipt: checks a signed answer and catches a changed verdict", async () => {
  const { verifyReceipt, canonical } = await import("../receipt.js");
  const pair = await crypto.subtle.generateKey({ name: "Ed25519" }, true, ["sign", "verify"]);
  const x = (await crypto.subtle.exportKey("jwk", pair.publicKey)).x;
  const answer = { url: "https://a.example/x", verdict: "ok", reasons: [] };
  const hash = [...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(canonical(answer))))]
    .map((b) => b.toString(16).padStart(2, "0")).join("");
  const body = { v: 1, issuer: "settlewatch.com", kid: "sw-test", issued_at: "2026-11-25T00:00:00.000Z",
    checked: { url: answer.url, pay_to: null }, verdict: "ok", result_sha256: hash, paid_by: null };
  const sig = Buffer.from(await crypto.subtle.sign({ name: "Ed25519" }, pair.privateKey, new TextEncoder().encode(canonical(body))))
    .toString("base64url");
  const keys = { keys: [{ kid: "sw-test", alg: "Ed25519", public_key: x, status: "active" }] };
  assert.deepEqual(await verifyReceipt({ ...answer, receipt: { ...body, signature: sig } }, { keys }), { valid: true, reason: "ok", retired: false });
  assert.equal((await verifyReceipt({ ...answer, verdict: "avoid", receipt: { ...body, signature: sig } }, { keys })).valid, false);
});

test("expectPurchase: standing rules hold every payment; next() holds this one to the listing", async () => {
  paid = []; dns = [];
  let ex, blocked = [];
  const pay = client({ mode: "free" }, (c) => { ex = expectPurchase(c, { maxAmount: 5000, onBlocked: (i) => blocked.push(i.reason) }); });
  assert.equal((await pay(`https://${HOST}/good`)).status, 200, "Base USDC under the ceiling: paid");
  ex.next({ url: `https://${HOST}/good`, maxAmount: 999 });
  await assert.rejects(pay(`https://${HOST}/good`), /expected at most 999/);
  ex.next({ url: `https://${HOST}/good`, maxAmount: 1000, payTo: SWAP });
  await assert.rejects(pay(`https://${HOST}/good`), /not the listed/);
  ex.next({ url: `https://other.example/good` });
  await assert.rejects(pay(`https://${HOST}/good`), /not other\.example, the seller asked/);
  ex.next({ url: `https://${HOST}/good`, maxAmount: "1000", payTo: GOOD.toUpperCase().replace("0X", "0x") });
  assert.equal((await pay(`https://${HOST}/good`)).status, 200, "the listing's terms: paid");
  ex.clear();
  assert.equal(blocked.length, 3);
  assert.deepEqual(paid, ["/good", "/good"]);
});

test("expectPurchase: a network, ceiling or validity window outside the rules is refused", async () => {
  paid = []; dns = [];
  const on = (opts) => client({ mode: "free" }, (c) => { expectPurchase(c, opts); });
  await assert.rejects(on({ networks: ["eip155:84532"] })(`https://${HOST}/good`), /isn't one this agent pays on/);
  await assert.rejects(on({ maxAmount: 999 })(`https://${HOST}/good`), /over the ceiling/);
  await assert.rejects(on({ maxTimeoutSeconds: 30 })(`https://${HOST}/good`), /stay valid for 60s/);
  await assert.rejects(on({ assets: ["0x" + "f0".repeat(20)] })(`https://${HOST}/good`), /isn't one this agent pays with/);
  assert.deepEqual(paid, []);
});

test("expectPurchase: a task's budget caps its payments together; a new task starts again", async () => {
  paid = []; dns = [];
  let ex;
  const pay = client({ mode: "free" }, (c) => { ex = expectPurchase(c); });
  ex.next({ url: `https://${HOST}/good`, maxAmount: 1000, budget: 2500 });
  assert.equal((await pay(`https://${HOST}/good`)).status, 200);
  assert.equal((await pay(`https://${HOST}/good`)).status, 200);
  assert.equal(ex.spent, 2000n);
  await assert.rejects(pay(`https://${HOST}/good`), /over its budget of 2500/);
  ex.next({ url: `https://${HOST}/good`, budget: 1000 });
  assert.equal(ex.spent, 0n);
  assert.equal((await pay(`https://${HOST}/good`)).status, 200);
  assert.deepEqual(paid, ["/good", "/good", "/good"]);
});

test("expectPurchase: a sanctioned payTo is refused; the list can be replaced", async () => {
  const { OFAC_EVM, SANCTIONS_AS_OF } = await import("../index.js");
  assert.ok(OFAC_EVM.size > 50 && /^\d{4}-\d\d-\d\d$/.test(SANCTIONS_AS_OF));
  assert.ok(OFAC_EVM.has("0x0330070fd38ec3bb94f58fa55d40368271e9e54a"), "an ETH address from the SDN list, lower-cased");
  assert.ok(!OFAC_EVM.has("0x8589427373d6d84e98730d7795d8f6f8731fda16"), "Tornado Cash, delisted in 2025, is not");
  paid = []; dns = [];
  const on = (opts) => client({ mode: "free" }, (c) => { expectPurchase(c, opts); });
  await assert.rejects(on({ sanctioned: [GOOD] })(`https://${HOST}/good`), /on a sanctions list/);
  await assert.rejects(on({ sanctioned: (a) => a.toLowerCase() === GOOD })(`https://${HOST}/good`), /on a sanctions list/);
  assert.equal((await on({})(`https://${HOST}/good`)).status, 200, "the bundled list doesn't name this seller");
  assert.deepEqual(paid, ["/good"]);
});


test("paid mode: the check is asked about this quote, and a receipt for another quote is refused", async () => {
  paid = []; checks = 0; checkQueries = []; receiptLies = false; dns = [];
  const pay = client({ mode: "paid", onError: "block" });
  assert.equal((await pay(`https://${HOST}/good`)).status, 200);
  const q = checkQueries.at(-1);
  assert.deepEqual([q.amount, q.network, q.asset?.toLowerCase(), q.payTo?.toLowerCase()],
    ["1000", "eip155:8453", USDC.toLowerCase(), GOOD], "the quote about to be paid goes with the check");
  receiptLies = true;
  const pay2 = client({ mode: "paid", onError: "block" });
  await assert.rejects(pay2(`https://${HOST}/good`), /receipt is for a different amount/);
  receiptLies = "old";   // a receipt from before the quote was named: nothing to compare, so it's accepted
  const pay3 = client({ mode: "paid", onError: "block" });
  assert.equal((await pay3(`https://${HOST}/good`)).status, 200);
  receiptLies = false;
  assert.deepEqual(paid, ["/good", "/good"]);
});

test("verifyReceipt: expect compares what the receipt names", async () => {
  const { verifyReceipt, checkedMismatch, canonical } = await import("../receipt.js");
  const pair = await crypto.subtle.generateKey({ name: "Ed25519" }, true, ["sign", "verify"]);
  const x = (await crypto.subtle.exportKey("jwk", pair.publicKey)).x;
  const answer = { url: "https://a.example/x", verdict: "ok", reasons: [] };
  const hash = [...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(canonical(answer))))]
    .map((b) => b.toString(16).padStart(2, "0")).join("");
  const body = { v: 1, issuer: "settlewatch.com", kid: "sw-test", issued_at: "2026-12-05T00:00:00.000Z",
    checked: { url: answer.url, pay_to: GOOD, amount: "1000", network: "eip155:8453", asset: USDC }, verdict: "ok",
    result_sha256: hash, paid_by: null };
  const sig = Buffer.from(await crypto.subtle.sign({ name: "Ed25519" }, pair.privateKey, new TextEncoder().encode(canonical(body))))
    .toString("base64url");
  const keys = { keys: [{ kid: "sw-test", alg: "Ed25519", public_key: x, status: "active" }] };
  const signed = { ...answer, receipt: { ...body, signature: sig } };
  assert.deepEqual(await verifyReceipt(signed, { keys, expect: { payTo: GOOD.toUpperCase().replace("0X", "0x"), amount: "1000" } }),
    { valid: true, reason: "ok", retired: false });
  assert.equal((await verifyReceipt(signed, { keys, expect: { network: "eip155:1" } })).reason, "the receipt is for a different network");
  assert.equal(checkedMismatch({ url: "u", pay_to: null }, { amount: "5" }), "amount", "an older receipt names no amount");
  const retiredKeys = { keys: [{ ...keys.keys[0], status: "retired" }] };
  assert.deepEqual(await verifyReceipt(signed, { keys: retiredKeys }), { valid: true, reason: "signed with a retired key", retired: true });
});

test("verifyReceipt: maxAgeSeconds bounds a receipt used as a gate; without it an old receipt stays valid", async () => {
  const { verifyReceipt, canonical } = await import("../receipt.js");
  const pair = await crypto.subtle.generateKey({ name: "Ed25519" }, true, ["sign", "verify"]);
  const x = (await crypto.subtle.exportKey("jwk", pair.publicKey)).x;
  const keys = { keys: [{ kid: "sw-test", alg: "Ed25519", public_key: x, status: "active" }] };
  const answer = { url: "https://a.example/x", verdict: "ok", reasons: [] };
  const hash = [...new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(canonical(answer))))]
    .map((b) => b.toString(16).padStart(2, "0")).join("");
  const make = async (issued_at) => {
    const body = { v: 1, issuer: "settlewatch.com", kid: "sw-test", issued_at, checked: { url: answer.url, pay_to: null },
      verdict: "ok", result_sha256: hash, paid_by: null };
    const sig = Buffer.from(await crypto.subtle.sign({ name: "Ed25519" }, pair.privateKey, new TextEncoder().encode(canonical(body))))
      .toString("base64url");
    return { ...answer, receipt: { ...body, signature: sig } };
  };
  const now = () => Date.parse("2026-12-06T12:00:00Z");
  const yearOld = await make("2025-12-06T12:00:00.000Z");
  assert.equal((await verifyReceipt(yearOld, { keys, now })).valid, true, "a record stays valid evidence");
  assert.match((await verifyReceipt(yearOld, { keys, now, maxAgeSeconds: 600 })).reason, /over maxAgeSeconds/);
  assert.equal((await verifyReceipt(await make("2026-12-06T11:55:00.000Z"), { keys, now, maxAgeSeconds: 600 })).valid, true);
  assert.equal((await verifyReceipt(await make("2026-12-06T13:00:00.000Z"), { keys, now, maxAgeSeconds: 600 })).reason,
    "the receipt is dated in the future");
  const backdated = await make("2026-12-06T11:59:00.000Z");
  backdated.receipt.issued_at = "2026-12-06T11:59:59.000Z";
  assert.equal((await verifyReceipt(backdated, { keys, now, maxAgeSeconds: 600 })).reason, "bad signature",
    "issued_at is signed, so it can't be moved without breaking the signature");
});

test("live DNS check: only proofs in the quote's chain family can make a mismatch (spec 6.2)", async () => {
  const SOL = "Hv2N2XJT9QXNZeo7FjtNZdL3Ms4iqj1mKy75dGCh57Ru";
  const recs = [`"v=x402payto1; a=${GOOD}"`];
  const stub = async () => new Response(JSON.stringify({ Status: 0,
    Answer: recs.map((data) => ({ name: "_x402-payto.fam.example", type: 16, TTL: 300, data })) }));
  const pc = new ProofCache({ fetch: stub, doh: "https://doh.test/q" });
  assert.equal((await pc.check("fam.example", SOL, { network: "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp" })).outcome, "absent",
    "EVM-only proofs say nothing about a Solana quote");
  assert.equal((await pc.check("fam.example", SWAP, { network: "eip155:8453" })).outcome, "mismatch", "same family: still caught");
  assert.equal((await pc.check("fam.example", SWAP)).outcome, "mismatch", "no network: a 0x quote is eip155");
  recs.push(`"v=x402payto1; a=${SOL}; n=solana"`);
  const pc2 = new ProofCache({ fetch: stub, doh: "https://doh.test/q" });
  assert.equal((await pc2.check("fam.example", SOL, { network: "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp" })).outcome, "verified");
  assert.equal((await pc2.check("fam.example", "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU",
    { network: "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp" })).outcome, "mismatch", "a tagged Solana proof covers Solana quotes");
});

test("live DNS results report history none (spec 6.2): this cache keeps no record of earlier addresses", async () => {
  const stub = async () => new Response(JSON.stringify({ Status: 0,
    Answer: [{ name: "_x402-payto.h.example", type: 16, TTL: 300, data: `"v=x402payto1; a=${GOOD}"` }] }));
  const pc = new ProofCache({ fetch: stub, doh: "https://doh.test/q" });
  for (const p of [GOOD, SWAP]) assert.equal((await pc.check("h.example", p)).history, "none");
  assert.equal((await pc.check("", GOOD)).history, "none");
});

test("live check reads a relay's signed forwarded list before calling a mismatch (spec 3.2)", async () => {
  const { forwardedMessage } = await import("../proofs.js");
  const { recoverMessageAddress } = await import("viem");
  const relay = privateKeyToAccount(generatePrivateKey());
  const pub = "0x" + "c4".repeat(20);
  const fw = { addresses: [pub], issued: "2026-12-05", signer: relay.address,
    signature: await relay.signMessage({ message: forwardedMessage("relay.example", "2026-12-05", [pub]) }) };
  const f = async (url) => String(url).includes("/.well-known/")
    ? new Response(JSON.stringify({ version: 1, domain: "relay.example", payTo: [], forwarded: fw }))
    : new Response(JSON.stringify({ Status: 0, Answer: [{ type: 16, TTL: 300, data: `"v=x402payto1; a=${relay.address}"` }] }));
  const verify = async (a, m, s) => (await recoverMessageAddress({ message: m, signature: s })).toLowerCase() === a.toLowerCase();
  const pc = new ProofCache({ fetch: f, doh: "https://doh.test/q", verify });
  const r = await pc.check("relay.example", pub, { network: "eip155:8453" });
  assert.equal(r.outcome, "forwarded");
  assert.equal(r.status, "none", "never a mismatch, never verified");
  assert.equal((await pc.check("relay.example", SWAP, { network: "eip155:8453" })).outcome, "mismatch", "the relay's own routes keep the check");
  assert.equal(reconcile({ verdict: "ok", reasons: [], pay_to: { address: pub } }, r).verdict, "ok");
});

test("partner mode: a platform key asks the check API without paying, and passes the key only there", async () => {
  const seen = [];
  const fake = async (url, init = {}) => {
    seen.push({ url: String(url), auth: new Headers(init.headers).get("authorization") });
    const u = new URL(url);
    const verdict = u.searchParams.get("url").endsWith("/bad") ? "avoid" : "ok";
    return new Response(JSON.stringify({ verdict, reasons: verdict === "avoid" ? ["payout wallet switched"] : [],
      receipt: { checked: { url: u.searchParams.get("url"), pay_to: u.searchParams.get("payTo") }, paid_by: "partner:test" } }),
      { headers: { "content-type": "application/json" } });
  };
  const receipts = [];
  const hook = trustGuardHook({ apiKey: "pk-test", api: "https://api.test", fetch: fake, dnsProofs: false,
    onReceipt: (r) => receipts.push(r.paid_by) });
  const args = (path) => ({ paymentRequired: { resource: { url: `https://seller.example${path}` } }, selectedRequirements: { payTo: GOOD } });
  assert.equal(await hook(args("/good")), undefined);
  assert.equal((await hook(args("/bad"))).abort, true);
  assert.equal(seen.length, 2);
  assert.ok(seen.every((s) => s.url.startsWith("https://api.test/v1/check?") && s.auth === "Bearer pk-test"));
  assert.deepEqual(receipts, ["partner:test", "partner:test"]);
  assert.throws(() => trustGuardHook({ mode: "partner" }), /needs `apiKey`/);
});

test("XRPL: a payout proof tagged n=xrpl verifies an XRPL quote and doesn't reach EVM quotes", async () => {
  const { decide } = await import("../proofs.js");
  const A = "rN7n7otQDd6FczFgLdSqtcsAUxDkw6fzRH", B = "rPEPPER7kfTD9w2To4CQk6UCfuHM9c6GDY";
  const dns = [`v=x402payto1; n=xrpl; a=${A}`];
  assert.equal((await decide({ host: "seller.example", dns, file: null, payTo: A, network: "xrpl:0" })).outcome, "verified");
  assert.equal((await decide({ host: "seller.example", dns, file: null, payTo: B, network: "xrpl:0" })).outcome, "mismatch");
  assert.equal((await decide({ host: "seller.example", dns, file: null, payTo: "0x" + "11".repeat(20), network: "eip155:8453" })).outcome,
    "absent", "an XRPL proof says nothing about a Base quote");
});

test("expectPurchase on XRPL: XRP on xrpl:0 passes when configured, the black-hole account never does", async () => {
  let policy, before;
  const fake = { registerPolicy: (p) => { policy = p; }, onBeforePaymentCreation: (h) => { before = h; }, onAfterPaymentCreation: () => {} };
  expectPurchase(fake, { networks: ["xrpl:0"], assets: ["XRP"], maxAmount: 1000000 });
  const req = (payTo) => ({ paymentRequired: { resource: { url: "https://seller.example/x" } },
    selectedRequirements: { scheme: "exact", network: "xrpl:0", asset: "XRP", amount: "1000", payTo, maxTimeoutSeconds: 60 } });
  assert.equal(await before(req("rN7n7otQDd6FczFgLdSqtcsAUxDkw6fzRH")), undefined);
  assert.match((await before(req("rrrrrrrrrrrrrrrrrrrrrhoLvTp"))).reason, /burn address/);
  assert.match((await before(req("rrrrrrrrrrrrrrrrrrrrBZbvji"))).reason, /burn address/);
  assert.equal(typeof policy, "function");
});

test("board proofs scoped with c= count only on their network (spec 3.1, 6.2)", async () => {
  const { payToCheck } = await import("../verdict.js");
  const seller = { payout: { proofs: [{ address: GOOD, level: "dns_signed", family: "eip155", network: "eip155:8453" }] } };
  assert.equal(payToCheck(seller, null, GOOD, "eip155:8453").proven_by_seller, "dns_signed");
  assert.equal(payToCheck(seller, null, GOOD, "eip155:10").proven_by_seller, null, "not proven on another chain");
  assert.equal(payToCheck(seller, null, SWAP, "eip155:10").contradicts_seller_proof, false, "and not contradicted there");
  assert.equal(payToCheck(seller, null, SWAP, "eip155:8453").contradicts_seller_proof, true);
});

test("expectPurchase: Circle Gateway batched offers get the week their scheme needs, no more", async () => {
  const hooks = {};
  const fake = { registerPolicy() {}, onBeforePaymentCreation(f) { hooks.before = f; }, onAfterPaymentCreation() {} };
  const GW = { name: "GatewayWalletBatched", version: "1", verifyingContract: "0x77777777Dcc4d5A8B6E418Fd04D8997ef11000eE" };
  const gw = (t, extra = GW) => ({ scheme: "exact", network: "eip155:8453",
    asset: USDC, amount: "1000", payTo: GOOD, maxTimeoutSeconds: t, extra });
  const run = (r) => hooks.before({ paymentRequired: { resource: { url: "https://seller.example/x" } }, selectedRequirements: r });
  expectPurchase(fake, {});
  assert.equal(await run(gw(604900)), undefined, "a week plus a little: the scheme's own window");
  assert.equal(await run(gw(608400, { ...GW, minValiditySeconds: 604800 })), undefined, "the week plus the hour");
  assert.match((await run(gw(608401))).reason, /stay valid/, "one second past it is refused");
  assert.match((await run(gw(2592000 + 3600, { ...GW, minValiditySeconds: 2592000 }))).reason, /stay valid/,
    "a declared minValiditySeconds doesn't stretch it");
  assert.match((await run(gw(604900, { name: "USD Coin", version: "2", minValiditySeconds: 604800 }))).reason, /stay valid/,
    "a seller declaring minValiditySeconds on a plain offer gets the 10-minute rule");
  assert.match((await run(gw(604900, { name: "GatewayWalletBatched", version: "1", verifyingContract: "0x" + "ab".repeat(20) }))).reason,
    /stay valid/, "the Gateway name on someone else's contract gets the 10-minute rule");
  assert.match((await run(gw(604900, { name: "GatewayWalletBatched", version: "1" }))).reason, /stay valid/,
    "and so does the name with no contract at all");
  const TESTNET_GW = { ...GW, verifyingContract: "0x0077777d7EBA4688BDeF3E311b846F25870A19B9" };
  assert.match((await run(gw(604900, TESTNET_GW))).reason, /stay valid/,
    "Circle's testnet GatewayWallet in a Base mainnet offer gets the 10-minute rule");
  expectPurchase(fake, { networks: ["eip155:8453", "eip155:84532"] });
  assert.equal(await run({ ...gw(604900, TESTNET_GW), network: "eip155:84532", asset: "0x036cbd53842c5426634e7929541ec2318f3dcf7e" }),
    undefined, "and the week on Base Sepolia");
  assert.match((await run({ ...gw(604900), network: "eip155:84532", asset: "0x036cbd53842c5426634e7929541ec2318f3dcf7e" })).reason,
    /stay valid/, "the mainnet GatewayWallet on a testnet gets the 10-minute rule");
  assert.match((await run(gw(2592000))).reason, /stay valid for 2592000s/, "30 days is more than the scheme needs");
  assert.match((await run(gw(604900, { name: "USD Coin", version: "2" }))).reason, /stay valid/, "a plain offer keeps the 10-minute rule");
  expectPurchase(fake, { gatewayBatched: false });
  assert.match((await run(gw(604900))).reason, /stay valid/, "gatewayBatched: false treats it like any other offer");
});

test("answerSha256 hashes an answer the way its receipt does (receipt left out)", async () => {
  const { answerSha256, canonical, sha256hex } = await import("../receipt.js");
  const body = { url: "https://x.example/a", verdict: "ok", reasons: ["fine"], score: 0.5 };
  const want = await sha256hex(canonical(body));
  assert.equal(await answerSha256({ ...body, receipt: { result_sha256: want, signature: "sig" } }), want);
  assert.equal(await answerSha256({ reasons: ["fine"], score: 0.5, verdict: "ok", url: "https://x.example/a" }), want, "key order doesn't matter");
});
