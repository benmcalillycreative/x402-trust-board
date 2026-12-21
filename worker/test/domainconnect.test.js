import { test } from "node:test";
import assert from "node:assert/strict";
import { canonicalQuery, planFor, oneClick, rfc3986, KEY_HOST } from "../src/domainconnect.js";

const ADDR = "0x749ad76f68878d1b44d705edfd7ae762496f4c8a";
const SIG = "0x" + "ab".repeat(65);

async function keyPair() {
  const kp = await crypto.subtle.generateKey({ name: "RSASSA-PKCS1-v1_5", modulusLength: 2048,
    publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" }, true, ["sign", "verify"]);
  const der = new Uint8Array(await crypto.subtle.exportKey("pkcs8", kp.privateKey));
  const pem = "-----BEGIN PRIVATE KEY-----\n" + btoa(String.fromCharCode(...der)).match(/.{1,64}/g).join("\n") + "\n-----END PRIVATE KEY-----\n";
  return { pem, publicKey: kp.publicKey };
}

function provider({ dc = "api.cloudflare.com/client/v4/dns/domainconnect", template = 200, sync = true } = {}) {
  const asked = [];
  const f = async (url, init = {}) => {
    asked.push(url);
    if (url.includes("dns-query")) {
      if (init.headers?.accept !== "application/dns-json") return new Response("bad accept", { status: 400 });
      const name = new URL(url).searchParams.get("name");
      const ans = dc && name === "_domainconnect.example.com" ? [{ type: 16, data: `"${dc}"` }] : [];
      return new Response(JSON.stringify({ Status: 0, Answer: ans }), { status: 200 });
    }
    if (url.endsWith("/v2/example.com/settings")) {
      return new Response(JSON.stringify({ providerId: "cloudflare.com", providerName: "Cloudflare",
        urlAPI: "https://api.cloudflare.com/client/v4/dns/domainconnect",
        ...(sync ? { urlSyncUX: "https://dash.cloudflare.com/domainconnect" } : {}) }), { status: 200 });
    }
    if (url.includes("/v2/domainTemplates/providers/settlewatch.com/services/")) return new Response("{}", { status: template });
    return new Response("not found", { status: 404 });
  };
  return { f, asked };
}

test("canonical query: RFC 3986 encoded, sorted by encoded name", () => {
  assert.equal(canonicalQuery({ signature: "0x1", domain: "example.com", address: "a b", host: "api" }),
    "address=a%20b&domain=example.com&host=api&signature=0x1");
  assert.equal(rfc3986("a+b/c!'()*"), "a%2Bb%2Fc%21%27%28%29%2A");
});

test("plan: picks the template and splits host from zone", () => {
  let p = planFor({ domain: "https://API.Example.com/x", address: ADDR });
  assert.deepEqual([p.zone, p.sub, p.service, p.record], ["example.com", "api", "payoutproof", `v=x402payto1; a=${ADDR}`]);
  p = planFor({ domain: "shop.example.co.uk", address: ADDR });
  assert.deepEqual([p.zone, p.sub], ["example.co.uk", "shop"]);
  p = planFor({ domain: "example.com", address: ADDR, issued: "2026-12-21", signature: SIG });
  assert.equal(p.service, "payoutproof-signed");
  assert.equal(p.record, `v=x402payto1; a=${ADDR}; d=2026-12-21; s=${SIG}`);
  p = planFor({ domain: "example.com", address: "672KaxcvHS2uiXf444VEqwcS78Z33XE7P1GDgQcqrPbb", network: "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp" });
  assert.equal(p.service, "payoutproof-network");
  assert.match(planFor({ domain: "example.com", address: "672KaxcvHS2uiXf444VEqwcS78Z33XE7P1GDgQcqrPbb" }).error, /network/);
  assert.match(planFor({ domain: "foo.workers.dev", address: ADDR }).error, /shared hosting/);
  assert.match(planFor({ domain: "example.com", address: ADDR, signature: SIG }).error, /date/);
});

test("one click: a signed link to the provider's own page, sig last and verifiable", async () => {
  const { pem, publicKey } = await keyPair();
  const { f } = provider();
  const r = await oneClick({ domain: "api.example.com", address: ADDR, keyPem: pem, fetch: f, doh: "https://doh.test/dns-query" });
  assert.equal(r.supported, true);
  assert.equal(r.provider, "Cloudflare");
  assert.deepEqual(r.record, { name: "_x402-payto.api.example.com", value: `v=x402payto1; a=${ADDR}` });
  const u = new URL(r.url);
  assert.equal(u.origin + u.pathname, "https://dash.cloudflare.com/domainconnect/v2/domainTemplates/providers/settlewatch.com/services/payoutproof/apply");
  const raw = r.url.split("?")[1];
  assert.match(raw, new RegExp(`&key=${KEY_HOST}&sig=[^&]+$`));
  const signed = raw.replace(/&key=[^&]*&sig=[^&]*$/, "");
  assert.equal(signed, `address=${ADDR}&domain=example.com&host=api`);
  const sig = Uint8Array.from(atob(decodeURIComponent(raw.match(/&sig=([^&]+)$/)[1])), (c) => c.charCodeAt(0));
  assert.ok(await crypto.subtle.verify("RSASSA-PKCS1-v1_5", publicKey, sig, new TextEncoder().encode(signed)));
});

test("one click: the signed template carries issued and signature, and the signature is checked", async () => {
  const { pem } = await keyPair();
  const { f } = provider();
  let asked = null;
  const r = await oneClick({ domain: "example.com", address: ADDR, issued: "2026-12-21", signature: SIG, keyPem: pem, fetch: f,
    verify: async (a, m, s) => { asked = m; return true; } });
  assert.equal(r.supported, true);
  assert.equal(r.template, "payoutproof-signed");
  assert.equal(r.signature_checked, true);
  assert.match(asked, /^x402 payout verification\n\nDomain: example.com\nPay-to: 0x749a/);
  assert.match(r.url, /\/services\/payoutproof-signed\/apply\?address=0x749a[^&]*&domain=example\.com&issued=2026-12-21&signature=0xabab/);
});

test("one click: says why it can't, without a link", async () => {
  const { pem } = await keyPair();
  let r = await oneClick({ domain: "example.com", address: ADDR, keyPem: pem, fetch: provider({ dc: null }).f });
  assert.deepEqual([r.supported, r.reason, r.url], [false, "provider_unsupported", undefined]);
  r = await oneClick({ domain: "example.com", address: ADDR, keyPem: pem, fetch: provider({ template: 404 }).f });
  assert.deepEqual([r.supported, r.reason, r.provider], [false, "template_not_supported", "Cloudflare"]);
  r = await oneClick({ domain: "example.com", address: ADDR, keyPem: pem, fetch: provider({ sync: false }).f });
  assert.equal(r.reason, "provider_unsupported");
  r = await oneClick({ domain: "example.com", address: ADDR, keyPem: "", fetch: provider().f });
  assert.equal(r.reason, "not_configured");
  r = await oneClick({ domain: "example.com", address: ADDR, keyPem: pem, fetch: provider({ dc: "evil.test:8080/x?y" }).f });
  assert.equal(r.reason, "provider_unsupported");
  r = await oneClick({ domain: "nope", address: ADDR, keyPem: pem, fetch: provider().f });
  assert.equal(r.reason, "invalid");
});
