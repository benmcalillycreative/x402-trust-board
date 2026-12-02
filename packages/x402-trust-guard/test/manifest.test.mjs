// The shared vectors for the signed payout manifest (x402-foundation/x402#4564), v1.1.0, 38 cases, from
// https://github.com/johnInarti/x402-payto-manifest-vectors (Apache-2.0). Every case asserts both fields,
// binding and rollback, so a verifier that flattens one into the other fails here.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { verifyManifest, parseStrict, parseKeyRecord } from "../manifest.js";

const doc = JSON.parse(readFileSync(new URL("./fixtures/manifest-vectors.json", import.meta.url), "utf8"));
const FIELDS = ["outcome", "reason", "freshness", "binding", "rollback", "rollback_reason"];
const pick = (r) => Object.fromEntries(FIELDS.map((k) => [k, r[k] ?? null]));

async function run(step, client) {
  const dns = step.dns || {};
  return verifyManifest({
    request: step.request,
    manifestText: step.manifest_text,
    txt: (name) => dns[name] || [],
    client,
  });
}

test("vector file is the version this package was checked against", () => {
  assert.equal(doc.release, "1.1.0");
  assert.equal(doc.vectors.length, 38);
});

for (const v of doc.vectors) {
  test(`manifest vector ${v.id}`, async () => {
    if (v.input.steps) {
      let client = { ...v.input.client };
      for (const [i, step] of v.input.steps.entries()) {
        const r = await run(step, client);
        const want = v.expected.steps[i];
        assert.deepEqual(pick(r), pick(want), `step ${i + 1}`);
        assert.deepEqual(r.client, want.client_after, `client state after step ${i + 1}`);
        client = r.client;
      }
    } else {
      const r = await run(v.input, v.input.client);
      assert.deepEqual(pick(r), pick(v.expected));
    }
  });
}

test("strict parser refuses what JSON.parse lets through", () => {
  assert.throws(() => parseStrict('{"a":1,"a":2}'), { reason: "duplicate-key" });
  assert.throws(() => parseStrict('{"a":7.0}'), { reason: "schema" });
  assert.throws(() => parseStrict('{"a":7e0}'), { reason: "schema" });
  assert.throws(() => parseStrict('{"a":"\\ud800"}'), { reason: "invalid-json" });
  assert.throws(() => parseStrict('{"a":1} x'), { reason: "invalid-json" });
  assert.deepEqual(parseStrict(' {"__proto__":{"x":1},"b":[true,null,"\\u00e9"]} ').__proto__, { x: 1 });
});

test("key records: use must include payto, exactly one of k= or h=", () => {
  assert.equal(parseKeyRecord("v=x402key1; alg=Ed25519; k=abc; use=signing"), null);
  assert.equal(parseKeyRecord("v=x402key1; alg=Ed25519"), null);
  assert.equal(parseKeyRecord("v=x402key1; alg=Ed25519; k=abc; h=sha256:" + "0".repeat(64)), null);
  assert.deepEqual(parseKeyRecord("v=x402key1; alg=Ed25519; k=abc; use=payto,receipts; min=3"),
    { alg: "Ed25519", k: "abc", min: 3 });
});

test("without @noble/post-quantum an ML-DSA-65 manifest is not-checked, never refused or verified", async () => {
  const v = doc.vectors.find((x) => x.id === "mldsa65-valid");
  const r = await verifyManifest(
    { request: v.input.request, manifestText: v.input.manifest_text, txt: (n) => v.input.dns[n] || [], client: v.input.client },
    { verifiers: { "ML-DSA-65": null } }, // as if the optional dependency weren't installed
  );
  assert.deepEqual(pick(r), {
    outcome: "not-checked", reason: "unsupported-alg", freshness: null,
    binding: "unchecked", rollback: "not-checked", rollback_reason: "unsupported-alg",
  });
});

test("the payment hook blocks a restored manifest and lets the current one through", async () => {
  const { trustGuardHook } = await import("../index.js");
  const byId = Object.fromEntries(doc.vectors.map((x) => [x.id, x]));
  const serve = (v) => async (url) => {
    const u = new URL(url);
    if (u.pathname === "/.well-known/x402-payto-manifest.json") return new Response(v.input.manifest_text, { status: 200 });
    if (u.hostname === "cloudflare-dns.com") {
      const recs = v.input.dns[u.searchParams.get("name")] || [];
      return Response.json({ Answer: recs.map((r) => ({ type: 16, data: `"${r}"` })) });
    }
    return new Response("not found", { status: 404 }); // the board has never seen this seller
  };
  const pay = (v) => ({
    paymentRequired: { resource: { url: v.input.request.resource } },
    selectedRequirements: { network: "eip155:8453", payTo: v.input.request.payTo, asset: "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913" },
  });
  const state = new Map([["https://api.example.com", { highest_seen: 7 }]]);
  const opts = { mode: "free", dnsProofs: false, manifests: true, manifestState: state };

  const rolledBack = byId["rollback-v5-warm"];
  const blocked = await trustGuardHook({ ...opts, fetch: serve(rolledBack) })(pay(rolledBack));
  assert.equal(blocked?.abort, true);
  assert.match(blocked.reason, /rollback/);

  const current = byId["valid-v7-warm"];
  const seen = [];
  const ok = await trustGuardHook({ ...opts, fetch: serve(current), onResult: (r) => seen.push(r) })(pay(current));
  assert.equal(ok, undefined);
  assert.equal(seen.at(-1).manifest.outcome, "verified");
  assert.equal(state.get("https://api.example.com").highest_seen, 7);
});
