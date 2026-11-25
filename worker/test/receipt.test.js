// Signed receipts: a paid answer's receipt verifies against the published key, and any change to the
// answer or the receipt breaks it. No key configured means no receipt.
import { test } from "node:test";
import assert from "node:assert/strict";
import { canonical, payerOf, publicKeys, signReceipt, verifyReceipt } from "../src/receipt.js";

async function env() {
  const pair = await crypto.subtle.generateKey({ name: "Ed25519" }, true, ["sign", "verify"]);
  const jwk = await crypto.subtle.exportKey("jwk", pair.privateKey);
  return { RECEIPT_KEY: JSON.stringify({ d: jwk.d, x: jwk.x }) };
}
const result = { url: "https://api.example.com/x", verdict: "ok", reasons: ["Graded A."], pay_to: { address: "0x" + "a1".repeat(20) } };

test("canonical JSON sorts keys and drops undefined", () => {
  assert.equal(canonical({ b: 1, a: [true, null, "x"], c: undefined }), '{"a":[true,null,"x"],"b":1}');
});

test("a paid answer's receipt verifies, and tampering is caught", async () => {
  const e = await env();
  const payer = "0x" + "c3".repeat(20);
  const receipt = await signReceipt(e, { result, url: result.url, payTo: result.pay_to.address, payer });
  assert.equal(receipt.verdict, "ok");
  assert.equal(receipt.paid_by, payer);
  assert.match(receipt.kid, /^sw-[0-9a-f]{16}$/);
  const keys = await publicKeys(e);
  assert.equal(keys.keys[0].status, "active");
  assert.deepEqual(await verifyReceipt({ ...result, receipt }, keys), { valid: true, reason: "ok" });

  const flipped = { ...result, verdict: "avoid", receipt };
  assert.equal((await verifyReceipt(flipped, keys)).reason, "answer doesn't match the receipt");
  const forged = { ...result, receipt: { ...receipt, verdict: "avoid" } };
  assert.equal((await verifyReceipt(forged, keys)).reason, "bad signature");
  const other = await publicKeys(await env());
  assert.match((await verifyReceipt({ ...result, receipt }, other)).reason, /unknown key/);
});

test("retired keys still verify old receipts; no key means no receipt", async () => {
  const e = await env();
  const receipt = await signReceipt(e, { result, url: result.url });
  const retired = { RECEIPT_RETIRED_KEYS: JSON.stringify([{ public_key: JSON.parse(e.RECEIPT_KEY).x }]) };
  assert.deepEqual(await verifyReceipt({ ...result, receipt }, await publicKeys(retired)),
    { valid: true, reason: "signed with a retired key" });
  assert.equal(await signReceipt({}, { result, url: result.url }), null);
});

test("payer is read from the payment header", () => {
  const from = "0x" + "AB".repeat(20);
  const header = btoa(JSON.stringify({ x402Version: 2, payload: { authorization: { from } } }));
  assert.equal(payerOf(header), from.toLowerCase());
  assert.equal(payerOf("not base64 json"), null);
  assert.equal(payerOf(null), null);
});
