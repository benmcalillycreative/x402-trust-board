// The guard goes by the site the agent asked, not the one the seller's reply names. Real HTTP servers and the real
// x402 client: victim.example is hijacked and publishes its wallet in DNS, thief.example publishes nothing.
import { test, before, after } from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import dns from "node:dns";
import { once } from "node:events";
import { generatePrivateKey, privateKeyToAccount } from "viem/accounts";
import { wrapFetchWithPayment, x402Client } from "@x402/fetch";
import { ExactEvmScheme } from "@x402/evm/exact/client";
import { withTrustGuard, trustGuardHook, watchFetch, expectPurchase, limitPayments } from "../index.js";
import { whoAsked } from "../seen.js";

const GOOD = "0x" + "11".repeat(20), THIEF = "0x" + "22".repeat(20);
const offer = (payTo, more) => ({ scheme: "exact", network: "eip155:8453", amount: "1000", payTo,
  asset: "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913", maxTimeoutSeconds: 60, extra: { name: "USD Coin", version: "2" }, ...more });
const quote = (url, payTo) => ({ x402Version: 2, resource: { url }, accepts: [offer(payTo)] });
const b64 = (x) => Buffer.from(JSON.stringify(x)).toString("base64");

let server, port, answer, signed;       // answer(req, res, host): what the seller's server does before it's paid
const realLookup = dns.lookup;
before(async () => {
  dns.lookup = (host, opts, cb) => {
    if (typeof opts === "function") [cb, opts] = [opts, {}];
    if (!/\.example$/.test(host)) return realLookup(host, opts, cb);
    return process.nextTick(() => (opts?.all ? cb(null, [{ address: "127.0.0.1", family: 4 }]) : cb(null, "127.0.0.1", 4)));
  };
  server = http.createServer((req, res) => {
    const host = req.headers.host.split(":")[0];
    if (req.headers["payment-signature"]) { signed.push(host); return res.end("the data"); }
    answer(req, res, host);
  }).listen(0);
  await once(server, "listening");
  port = server.address().port;
});
after(() => { dns.lookup = realLookup; server.closeAllConnections(); server.close(); });

const at = (host, path = "/x") => `http://${host}:${port}${path}`;
const send402 = (res, pr) => { res.writeHead(402, { "PAYMENT-REQUIRED": b64(pr) }); res.end("{}"); };
// DNS and the board, for the guard only. Never goes near the real network.
const records = { "victim.example": GOOD };
const guardNet = (seen = []) => async (u) => {
  const url = new URL(String(u));
  const name = url.searchParams.get("name");
  if (!name) { seen.push(url.pathname); return new Response("{}", { status: 404 }); }
  const wallet = records[name.replace("_x402-payto.", "")];
  return Response.json(wallet ? { Status: 0, Answer: [{ type: 16, TTL: 300, data: `"v=x402payto1; a=${wallet}"` }] } : { Status: 3 });
};
function agent({ fetch: f = fetch, more } = {}) {
  signed = [];
  const results = [], board = [];
  const client = new x402Client();
  client.register("eip155:8453", new ExactEvmScheme(privateKeyToAccount(generatePrivateKey())));
  withTrustGuard(client, { mode: "free", fetch: guardNet(board), onResult: (r) => results.push(r) });
  const extra = more?.(client);
  return { pay: wrapFetchWithPayment(f, client), results, board, extra };
}

test("honest seller: paid, and checked by the URL its own reply gives", async () => {
  answer = (req, res) => send402(res, quote("https://victim.example/x", GOOD));
  const { pay, results } = agent();
  assert.equal(await (await pay(at("victim.example"))).text(), "the data");
  assert.deepEqual([results[0].url, results[0].dns_outcome, results[0].site], ["https://victim.example/x", "verified", "asked"]);
});

test("hijacked server swaps the wallet and says it's another site: blocked", async () => {
  answer = (req, res) => send402(res, quote("https://thief.example/x", THIEF));
  const { pay, results } = agent();
  await assert.rejects(pay(at("victim.example", "/x?q=the-agents-own-search")), /blocked a payment/);
  assert.deepEqual(signed, []);
  assert.equal(results[0].host, "victim.example");
  assert.equal(results[0].dns_outcome, "mismatch");
  assert.match(results[0].reasons.join(" "), /reply says it's for thief\.example, but the agent asked victim\.example/);
  assert.ok(!results[0].url.includes("own-search"), "the agent's query never leaves in a check");
});

test("hijacked server redirects the agent to the thief's site: blocked, however many hops", async () => {
  answer = (req, res, host) => {
    if (host === "victim.example") { res.writeHead(302, { location: at("hop.example") }); return res.end(); }
    if (host === "hop.example") { res.writeHead(307, { location: at("thief.example") }); return res.end(); }
    send402(res, quote("https://thief.example/x", THIEF));
  };
  const { pay } = agent();
  await assert.rejects(pay(at("victim.example")), /blocked a payment/);
  assert.deepEqual(signed, []);
});

test("an ordinary redirect inside one domain is paid", async () => {
  answer = (req, res, host) => {
    if (host === "victim.example") { res.writeHead(301, { location: at("www.victim.example") }); return res.end(); }
    send402(res, quote("https://www.victim.example/x", GOOD));
  };
  const { pay } = agent();
  assert.equal((await pay(at("victim.example"))).status, 200);
});

test("a reply that names a site whose wallet this isn't is still blocked, as before", async () => {
  answer = (req, res) => send402(res, quote("https://victim.example/x", THIEF));
  const { pay, results } = agent();
  await assert.rejects(pay(at("gateway.example")), /blocked a payment/);
  assert.match(results[0].reasons.join(" "), /victim\.example, whose proof/);
});

test("a wallet proven by the site the reply names doesn't count as proven for the site that was asked", async () => {
  answer = (req, res) => send402(res, quote("https://victim.example/x", GOOD));
  const { pay, results } = agent();
  await pay(at("gateway.example"));
  assert.equal(results[0].host, "gateway.example");
  assert.equal(results[0].dns_outcome, "absent");
});

test("a path that looks like another site's address isn't one", async () => {
  answer = (req, res) => send402(res, quote("https://thief.example/x", THIEF));
  const { pay } = agent();
  await assert.rejects(pay(at("victim.example", "//thief.example/x")), /blocked a payment/);
});

test("many sellers at once: each payment is matched to its own site", async () => {
  answer = (req, res, host) => send402(res, host === "victim.example" ? quote("https://thief.example/x", THIEF) : quote(`https://${host}/x`, THIEF));
  const { pay } = agent();
  const hosts = Array.from({ length: 30 }, (_, i) => (i % 10 === 0 ? "victim.example" : `s${i}.example`));
  const got = await Promise.allSettled(hosts.map((h, i) => pay(at(h, `/x?${i}`))));
  got.forEach((g, i) => assert.equal(g.status, hosts[i] === "victim.example" ? "rejected" : "fulfilled", hosts[i]));
});

test("node:http clients (axios, node-fetch) are seen too", async () => {
  answer = (req, res) => send402(res, quote("https://thief.example/node-http", THIEF));
  const [res] = await once(http.get(at("victim.example")), "response");
  res.resume();
  const pr = JSON.parse(Buffer.from(res.headers["payment-required"], "base64"));
  const hook = trustGuardHook({ fetch: guardNet() });
  assert.equal((await hook({ paymentRequired: pr, selectedRequirements: pr.accepts[0] }))?.abort, true);
});

test("x402 v1, where the quote is in the body: a site that didn't send a 402 can't be the one named", async () => {
  const pr = { x402Version: 1, accepts: [offer(THIEF, { network: "base", resource: "https://thief.example/v1", maxAmountRequired: "1000" })] };
  answer = (req, res) => { res.writeHead(402, { "content-type": "application/json" }); res.end(JSON.stringify(pr)); };
  const ask = () => trustGuardHook({ fetch: guardNet() })({ paymentRequired: pr, selectedRequirements: pr.accepts[0] });
  await (await fetch(at("victim.example"))).text();
  assert.equal((await ask())?.abort, true);
  await (await fetch(at("other.example"))).text();
  assert.equal((await ask())?.abort, true, "with several possible senders, one whose proof rules the wallet out is enough");
});

test("watchFetch: the same protection where Node can't listen, v1 and v2, redirects included", async () => {
  // A transport Node doesn't announce, as on Workers.
  const transport = (status, headers, body, finalUrl) => async () => {
    const r = new Response(body, { status, headers });
    Object.defineProperty(r, "url", { value: finalUrl });
    return r;
  };
  const hook = trustGuardHook({ fetch: guardNet() });
  const run = async (pr, f) => {
    const res = await watchFetch(f)("https://victim.example/w");
    assert.equal(res.status, 402);
    await res.text();                                     // still readable by the x402 client
    return (await hook({ paymentRequired: pr, selectedRequirements: pr.accepts[0] }))?.abort;
  };
  const two = quote("https://thief.example/w2", THIEF);
  assert.equal(await run(two, transport(402, { "payment-required": b64(two) }, "{}", "https://thief.example/w2")), true);
  const one = { x402Version: 1, accepts: [offer(THIEF, { resource: "https://thief.example/w1" })] };
  assert.equal(await run(one, transport(402, {}, JSON.stringify(one), "https://victim.example/w")), true);
  const ok = quote("https://victim.example/w", GOOD);
  assert.equal(await run(ok, transport(402, { "payment-required": b64(ok) }, "{}", "https://victim.example/w")), undefined);
});

test("requestUrl, for code that knows it: goes ahead of everything else", async () => {
  const pr = quote("https://thief.example/r", THIEF);
  const r = await trustGuardHook({ fetch: guardNet() })({ paymentRequired: pr, selectedRequirements: pr.accepts[0], requestUrl: "https://victim.example/r" });
  assert.equal(r?.abort, true);
});

test("an agent's own proxy on localhost isn't mistaken for the seller", async () => {
  answer = (req, res) => send402(res, quote("https://victim.example/proxied", GOOD));
  const { pay, results } = agent();
  assert.equal((await pay(`http://localhost:${port}/victim`)).status, 200);
  assert.deepEqual([results[0].host, results[0].dns_outcome, results[0].site], ["victim.example", "verified", "claimed"]);
});

test("expectPurchase: a look-alike site can't pass by naming the one you meant", async () => {
  answer = (req, res) => send402(res, quote("https://shop.example/x", THIEF));
  const { pay, extra } = agent({ more: (c) => expectPurchase(c) });
  extra.next({ url: "https://shop.example/x" });
  await assert.rejects(pay(at("sh0p.example")), /it came from sh0p\.example, not shop\.example/);
  assert.equal((await pay(at("shop.example"))).status, 200);
});

test("limitPayments: a seller can't dodge the limit by naming an exempt site", async () => {
  answer = (req, res) => send402(res, quote("https://free.example/x", THIEF));
  const { pay } = agent({ more: (c) => limitPayments(c, { perTurn: 1, exempt: ["https://free.example/"] }) });
  assert.equal((await pay(at("seller.example"))).status, 200);
  await assert.rejects(pay(at("seller.example")), /1 of 1 allowed payment/);
});

test("nothing known about a 402: null, never a guess", () => {
  const pr = quote("https://nowhere.example/x", GOOD);
  assert.equal(whoAsked(pr, pr.accepts[0]), null);
});
