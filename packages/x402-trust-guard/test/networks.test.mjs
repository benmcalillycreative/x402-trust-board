// A 402 can write one network several ways. However it's written, a swapped wallet has to be caught, by the guard,
// by the board's copy of a proof, and through the real x402 client.
import { test } from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { x402Client } from "@x402/core/client";
import { ProofCache, appliesTo, decide, networkId } from "../proofs.js";
import { payToCheck } from "../verdict.js";
import { trustGuardHook, withTrustGuard } from "../index.js";
import { manifestRequest } from "../manifest.js";

const A = "0x" + "a1".repeat(20), B = "0x" + "b2".repeat(20);
const SOL = "7EqQdEULxWcraVx3mXKFjc84LhCkMGZCkRuDpvcMwJeK", MAIN = "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp";
const USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913";
const BASE_NAMES = ["eip155:8453", "EIP155:8453", "Eip155:8453", "base", "Base", " base ",
  "eip155:08453", "eip155:0008453", "EIP155:08453"];
// Not plain digits, but some payers would still pay these on 8453.
const UNREADABLE = ["eip155:8453abc", "eip155: 8453", "eip155:+8453", "eip155:8453.0", "eip155:0x2105", "eip155:8453:1",
  "eip155:8_453", "eip155:8.453e3", "eip155:\uff18\uff14\uff15\uff13", "eip155:"];
const SOL_NAMES = [MAIN, MAIN.toLowerCase(), "SOLANA:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp", "solana", "Solana", "solana-mainnet",
  "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d"];

const net = (...dns) => async (u) => {
  const name = new URL(String(u)).searchParams.get("name");
  if (name) return Response.json(name === "_x402-payto.shop.example"
    ? { Status: 0, Answer: dns.map((t) => ({ type: 16, TTL: 300, data: `"${t}"` })) } : { Status: 3 });
  return new Response("{}", { status: 404 });
};

test("networkId", () => {
  for (const n of BASE_NAMES) assert.equal(networkId(n), "eip155:8453", n);
  for (const n of SOL_NAMES) assert.equal(networkId(n), MAIN, n);
  assert.equal(networkId("base-sepolia"), "eip155:84532");
  assert.equal(networkId("eip155:0"), "eip155:0");
  assert.equal(networkId("eip155:00"), "eip155:0");
  assert.equal(networkId("algorand:wGHE2Pwdvd7S12BL5FaOP20EGYesN73k"), "algorand:wGHE2Pwdvd7S12BL5FaOP20EGYesN73k");
  assert.equal(networkId("xrpl:0"), "xrpl:0");
  assert.equal(networkId("somechain"), "somechain");
  for (const n of [null, undefined, "", "  "]) assert.equal(networkId(n), null);
  for (const n of ["__proto__", "constructor", "toString"]) assert.equal(networkId(n), n);
});

for (const [kind, rec] of [["any EVM chain", `v=x402payto1; a=${A}`], ["Base only", `v=x402payto1; c=eip155:8453; a=${A}`]]) {
  test(`a proof for ${kind} holds however Base is written`, async () => {
    const cache = new ProofCache({ fetch: net(rec) });
    const board = { payout: { proofs: [{ address: A, level: "dns", family: "eip155", ...(kind === "Base only" ? { network: "eip155:8453" } : {}) }] } };
    for (const network of [...BASE_NAMES, ...UNREADABLE]) {
      assert.equal((await cache.check("shop.example", A, { network })).outcome, "verified", network);
      assert.equal((await cache.check("shop.example", B, { network })).outcome, "mismatch", network);
      assert.equal((await decide({ host: "shop.example", dns: [rec], payTo: B, network })).outcome, "mismatch", network);
      assert.equal(payToCheck(board, null, A, network).proven_by_seller, "dns", network);
      assert.equal(payToCheck(board, null, B, network).contradicts_seller_proof, true, network);
    }
  });
}

test("a proof for another chain still doesn't count", async () => {
  const cache = new ProofCache({ fetch: net(`v=x402payto1; c=eip155:8453; a=${A}`) });
  for (const network of ["base-sepolia", "eip155:1", "eip155:01", "eip155:84530", "polygon", null]) {
    assert.equal((await cache.check("shop.example", B, { network })).outcome, "absent", String(network));
  }
});

test("Solana however it's written, and an EVM proof isn't held against a Solana wallet", async () => {
  const sol = new ProofCache({ fetch: net(`v=x402payto1; c=${MAIN}; a=${SOL}`) }), evm = new ProofCache({ fetch: net(`v=x402payto1; a=${A}`) });
  for (const network of SOL_NAMES) {
    assert.equal((await sol.check("shop.example", SOL, { network })).outcome, "verified", network);
    assert.equal((await sol.check("shop.example", SOL.toLowerCase(), { network })).outcome, "mismatch", network);
    assert.equal((await evm.check("shop.example", SOL, { network })).outcome, "absent", network);
  }
});

test("the signed manifest's request and the check API get one spelling", async () => {
  for (const network of BASE_NAMES) assert.equal(manifestRequest("https://a.example/x", { network, asset: USDC }).network, "eip155:8453");
  const asked = [];
  const hook = trustGuardHook({ mode: "partner", apiKey: "k", dnsProofs: false, api: "https://api.test",
    fetch: async (u) => { asked.push(new URL(String(u)).searchParams.get("network")); return Response.json({ verdict: "ok", reasons: [] }); } });
  for (const network of ["base", "EIP155:8453"]) {
    await hook({ requestUrl: `https://shop.example/${encodeURIComponent(network)}`, paymentRequired: {}, selectedRequirements: { network, payTo: A, amount: "1" } });
  }
  assert.deepEqual(asked, ["eip155:8453", "eip155:8453"]);
});

test("free mode doesn't reuse one chain's answer on another", async () => {
  const seen = [];
  const board = { host: "shop.example", grade: "A", generated_at: new Date().toISOString(), endpoints: [],
    payout: { proofs: [{ address: A, level: "dns", family: "eip155", network: "eip155:8453" }] } };
  const hook = trustGuardHook({ mode: "free", dnsProofs: false, fetch: async () => Response.json(board), onResult: (r) => seen.push(r.verdict) });
  for (const network of ["eip155:1", "base"]) {
    await hook({ requestUrl: "https://shop.example/x", paymentRequired: {}, selectedRequirements: { network, payTo: B, amount: "1" } });
  }
  assert.notEqual(seen[0], "avoid");
  assert.equal(seen[1], "avoid");
});

test("through the real x402 client, version 1 and 2", async () => {
  for (const [version, network] of [[1, "base"], [2, "eip155:8453"], [2, "eip155:08453"]]) for (const payTo of [A, B]) {
    let paid = false;
    const scheme = { scheme: "exact", createPaymentPayload: async (v) => { paid = true; return { x402Version: v, payload: {} }; } };
    const client = new x402Client();
    if (version === 1) client.registerV1(network, scheme); else client.register("eip155:*", scheme);
    client.setSpendControls(false);
    withTrustGuard(client, { mode: "free", fetch: net(`v=x402payto1; c=eip155:8453; a=${A}`) });
    const err = await client.createPaymentPayload({ x402Version: version, resource: { url: "https://shop.example/x" }, accepts: [{
      scheme: "exact", network, payTo, amount: "1000", maxAmountRequired: "1000", asset: USDC, resource: "https://shop.example/x",
      maxTimeoutSeconds: 60, extra: { name: "USD Coin", version: "2" } }] }).then(() => null, (e) => e);
    assert.equal(paid, payTo === A, `v${version} ${payTo === A ? "own" : "swapped"}: ${err?.message}`);
    if (payTo === B) assert.match(err.message, /payout proof/);
  }
});

test("the board's Python copy has the same list and the same answers", () => {
  const names = [...BASE_NAMES, ...UNREADABLE, ...SOL_NAMES, "eip155:0", "eip155:00", "base-sepolia", "sepolia", "polygon-amoy", "avalanche-fuji", "arbitrum", "optimism", "ethereum",
    "solana-devnet", "solana-testnet", "xrpl:0", "somechain", "", "algorand:wGHE2Pwdvd7S12BL5FaOP20EGYesN73k", "TEMPO:4217", "a:b:c"];
  const scopes = ["eip155:8453", "eip155:08453", "eip155:1", MAIN];
  const out = execFileSync("python3", ["-c", "import json,sys\nfrom x402trust.payout import applies, network_id\nnames, scopes = json.load(sys.stdin)\n"
    + "print(json.dumps([[network_id(n), [applies({s}, n) for s in scopes]] for n in names]))"],
    { cwd: new URL("../../..", import.meta.url), input: JSON.stringify([names, scopes]) });
  assert.deepEqual(JSON.parse(out), names.map((n) => [networkId(n), scopes.map((s) => appliesTo({ network: s }, n))]));
});
