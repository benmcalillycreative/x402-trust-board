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
  assert.deepEqual(await verifyReceipt({ ...result, receipt }, keys), { valid: true, reason: "ok", retired: false });

  const flipped = { ...result, verdict: "avoid", receipt };
  assert.equal((await verifyReceipt(flipped, keys)).reason, "answer doesn't match the receipt");
  const forged = { ...result, receipt: { ...receipt, verdict: "avoid" } };
  assert.equal((await verifyReceipt(forged, keys)).reason, "bad signature");
  const other = await publicKeys(await env());
  assert.match((await verifyReceipt({ ...result, receipt }, other)).reason, /unknown key/);
});

test("the receipt names the quote it vouches for; a different quote doesn't verify", async () => {
  const e = await env();
  const keys = await publicKeys(e);
  const quote = { amount: "10000", network: "eip155:8453", asset: "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913" };
  const receipt = await signReceipt(e, { result, url: result.url, payTo: result.pay_to.address, quote });
  assert.deepEqual(receipt.checked, { url: result.url, pay_to: result.pay_to.address, ...quote });
  const answer = { ...result, receipt };
  const asked = { url: result.url, payTo: result.pay_to.address.toUpperCase().replace("0X", "0x"), ...quote,
    asset: quote.asset.toLowerCase() };
  assert.deepEqual(await verifyReceipt(answer, keys, asked), { valid: true, reason: "ok", retired: false }, "0x case doesn't matter");
  assert.equal((await verifyReceipt(answer, keys, { ...asked, amount: "20000" })).reason, "the receipt is for a different amount");
  assert.equal((await verifyReceipt(answer, keys, { ...asked, network: "eip155:1" })).reason, "the receipt is for a different network");
  assert.equal((await verifyReceipt(answer, keys, { payTo: "0x" + "dd".repeat(20) })).reason, "the receipt is for a different pay_to");
  // Without a quote the fields are there, and null.
  const bare = await signReceipt(e, { result, url: result.url });
  assert.deepEqual(bare.checked, { url: result.url, pay_to: null, amount: null, network: null, asset: null });
  assert.equal((await verifyReceipt({ ...result, receipt: bare }, keys, { amount: "1" })).reason, "the receipt is for a different amount");
});

test("retired keys still verify old receipts; no key means no receipt", async () => {
  const e = await env();
  const receipt = await signReceipt(e, { result, url: result.url });
  const retired = { RECEIPT_RETIRED_KEYS: JSON.stringify([{ public_key: JSON.parse(e.RECEIPT_KEY).x }]) };
  assert.deepEqual(await verifyReceipt({ ...result, receipt }, await publicKeys(retired)),
    { valid: true, reason: "signed with a retired key", retired: true });
  assert.equal(await signReceipt({}, { result, url: result.url }), null);
});

test("payer is read from the payment header", () => {
  const from = "0x" + "AB".repeat(20);
  const header = btoa(JSON.stringify({ x402Version: 2, payload: { authorization: { from } } }));
  assert.equal(payerOf(header), from.toLowerCase());
  assert.equal(payerOf("not base64 json"), null);
  assert.equal(payerOf(null), null);
});
