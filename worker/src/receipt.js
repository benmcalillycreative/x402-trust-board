// Signed receipts for paid checks.
//
// A paid /v1/check answer carries `receipt`: what was checked, when, the verdict, a hash of the whole
// answer, and the wallet that paid, signed by Settle Watch with Ed25519. An agent (or the company
// running it) can keep the receipt as proof that it checked the payee before paying, and anyone can
// verify it later against the public keys at /.well-known/settlewatch-keys.json. Free answers (MCP, the
// board's files) carry no receipt.
//
// Signed bytes: the receipt without `signature`, as canonical JSON (keys sorted, no whitespace; RFC 8785
// for the strings, integers and booleans used here). result_sha256 is SHA-256 of the canonical answer
// with `receipt` removed.
//
// The private key lives only in the Worker secret RECEIPT_KEY (an Ed25519 JWK with d and x), created by
// the "Create receipt key" workflow. Without it, answers simply carry no receipt.

const enc = new TextEncoder();

export function canonical(v) {
  if (v === null || typeof v !== "object") return JSON.stringify(v ?? null);
  if (Array.isArray(v)) return `[${v.map((x) => (x === undefined ? "null" : canonical(x))).join(",")}]`;
  const keys = Object.keys(v).filter((k) => v[k] !== undefined).sort();
  return `{${keys.map((k) => `${JSON.stringify(k)}:${canonical(v[k])}`).join(",")}}`;
}

const b64u = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
const fromB64u = (s) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((s.length + 3) % 4)), (c) => c.charCodeAt(0));
const hex = (buf) => [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
export const sha256hex = async (s) => hex(await crypto.subtle.digest("SHA-256", enc.encode(s)));
export const keyId = async (x) => `sw-${(await sha256hex(x)).slice(0, 16)}`;

let cached = null;
async function signingKey(env) {
  if (!env.RECEIPT_KEY) return null;
  if (cached?.raw === env.RECEIPT_KEY) return cached;
  const jwk = JSON.parse(env.RECEIPT_KEY);
  const key = await crypto.subtle.importKey("jwk", { kty: "OKP", crv: "Ed25519", d: jwk.d, x: jwk.x },
    { name: "Ed25519" }, false, ["sign"]);
  cached = { raw: env.RECEIPT_KEY, key, x: jwk.x, kid: await keyId(jwk.x) };
  return cached;
}

/** The public keys document. Retired keys stay listed so old receipts keep verifying. */
export async function publicKeys(env) {
  const keys = [];
  const k = await signingKey(env).catch(() => null);
  if (k) keys.push({ kid: k.kid, alg: "Ed25519", public_key: k.x, status: "active" });
  let retired = [];
  try { retired = JSON.parse(env.RECEIPT_RETIRED_KEYS || "[]"); } catch { /* ignore a bad value */ }
  for (const r of retired) if (r?.public_key) keys.push({ kid: r.kid || (await keyId(r.public_key)), alg: "Ed25519", public_key: r.public_key, status: "retired" });
  return {
    issuer: "settlewatch.com",
    receipts: "Paid /v1/check answers carry a receipt signed with one of these keys. Signed bytes: the receipt " +
      "without `signature`, as canonical JSON (sorted keys, no whitespace). result_sha256 is SHA-256 of the " +
      "canonical answer with `receipt` removed. `checked` names what was checked: url and pay_to, and the " +
      "quote's amount, network and asset when the caller passed them (null otherwise). Public keys are raw " +
      "Ed25519, base64url.",
    keys,
  };
}

/** The paying wallet from the x402 payment header, if it can be read (EVM exact: authorization.from). */
export function payerOf(header) {
  if (!header) return null;
  try {
    const p = JSON.parse(atob(header));
    const from = p?.payload?.authorization?.from || p?.payload?.permit2Authorization?.from || null;
    return typeof from === "string" && /^0x[0-9a-fA-F]{40}$/.test(from) ? from.toLowerCase() : null;
  } catch {
    return null;
  }
}

/**
 * A signed receipt for one paid answer, or null when no key is configured. `quote` is the amount, network and
 * asset from the 402 the caller is about to pay, when it passed them; the receipt names them (null if not
 * given), so it can't be reused as proof for a different payment to the same payTo.
 */
export async function signReceipt(env, { result, url, payTo, quote = {}, payer, now }) {
  const k = await signingKey(env);
  if (!k) return null;
  const body = {
    v: 1,
    issuer: "settlewatch.com",
    kid: k.kid,
    issued_at: (now || new Date()).toISOString(),
    checked: { url, pay_to: payTo || null, amount: quote.amount ?? null, network: quote.network ?? null,
      asset: quote.asset ?? null },
    verdict: result.verdict,
    result_sha256: await sha256hex(canonical(result)),
    paid_by: payer || null,
  };
  const sig = await crypto.subtle.sign({ name: "Ed25519" }, k.key, enc.encode(canonical(body)));
  return { ...body, signature: b64u(sig) };
}

/** Does the receipt's `checked` name what the caller expected? 0x addresses compare without case. */
export function checkedMismatch(checked, expect = {}) {
  const fold = (v) => (typeof v === "string" && /^0x[0-9a-fA-F]+$/.test(v) ? v.toLowerCase() : v == null ? null : String(v));
  const field = { url: "url", payTo: "pay_to", amount: "amount", network: "network", asset: "asset" };
  for (const [k, f] of Object.entries(field)) {
    if (expect[k] === undefined) continue;
    if (fold(checked?.[f]) !== fold(expect[k])) return f;
  }
  return null;
}

/**
 * Check a paid answer's receipt. `keys` is the keys document (or its `keys` array). `expect` (optional) holds
 * the url, payTo, amount, network and asset the receipt should name; each one given is compared.
 * Returns { valid, reason } — valid only when the signature checks out with a listed key and the hash
 * matches the answer it came with.
 */
export async function verifyReceipt(answer, keys, expect) {
  const receipt = answer?.receipt;
  if (!receipt?.signature) return { valid: false, reason: "no receipt" };
  const list = Array.isArray(keys) ? keys : keys?.keys || [];
  const key = list.find((k) => k.kid === receipt.kid);
  if (!key) return { valid: false, reason: `unknown key ${receipt.kid}` };
  const { signature, ...body } = receipt;
  const pub = await crypto.subtle.importKey("raw", fromB64u(key.public_key), { name: "Ed25519" }, false, ["verify"]);
  const ok = await crypto.subtle.verify({ name: "Ed25519" }, pub, fromB64u(signature), enc.encode(canonical(body)));
  if (!ok) return { valid: false, reason: "bad signature" };
  const { receipt: _r, ...result } = answer;
  if ((await sha256hex(canonical(result))) !== receipt.result_sha256) return { valid: false, reason: "answer doesn't match the receipt" };
  const off = checkedMismatch(receipt.checked, expect);
  if (off) return { valid: false, reason: `the receipt is for a different ${off}` };
  // A retired key still verifies old receipts; `retired` says so as a field, not only in the reason.
  const retired = key.status === "retired";
  return { valid: true, reason: retired ? "signed with a retired key" : "ok", retired };
}
