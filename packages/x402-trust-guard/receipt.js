// Verify the signed receipt on a paid Settle Watch answer. Same rules as the API (worker/src/receipt.js):
// the receipt without `signature` is canonical JSON (sorted keys, no whitespace) signed with Ed25519,
// and result_sha256 is SHA-256 of the canonical answer with `receipt` removed.

const enc = new TextEncoder();

export function canonical(v) {
  if (v === null || typeof v !== "object") return JSON.stringify(v ?? null);
  if (Array.isArray(v)) return `[${v.map((x) => (x === undefined ? "null" : canonical(x))).join(",")}]`;
  const keys = Object.keys(v).filter((k) => v[k] !== undefined).sort();
  return `{${keys.map((k) => `${JSON.stringify(k)}:${canonical(v[k])}`).join(",")}}`;
}

const fromB64u = (s) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((s.length + 3) % 4)), (c) => c.charCodeAt(0));
const sha256hex = async (s) => [...new Uint8Array(await crypto.subtle.digest("SHA-256", enc.encode(s)))]
  .map((b) => b.toString(16).padStart(2, "0")).join("");

/**
 * @param {object} answer  a paid /v1/check answer, with its `receipt`
 * @param {object} [opts]
 * @param {object|object[]} [opts.keys]  the keys document, or its `keys` array (fetched when absent)
 * @param {string} [opts.keysUrl]
 * @param {typeof fetch} [opts.fetch]
 * @returns {Promise<{valid: boolean, reason: string}>}
 */
export async function verifyReceipt(answer, opts = {}) {
  const receipt = answer?.receipt;
  if (!receipt?.signature) return { valid: false, reason: "no receipt" };
  let keys = opts.keys;
  if (!keys) {
    const res = await (opts.fetch || globalThis.fetch)(opts.keysUrl || "https://api.settlewatch.com/.well-known/settlewatch-keys.json");
    if (!res.ok) return { valid: false, reason: `couldn't read the keys (HTTP ${res.status})` };
    keys = await res.json();
  }
  const list = Array.isArray(keys) ? keys : keys?.keys || [];
  const key = list.find((k) => k.kid === receipt.kid);
  if (!key) return { valid: false, reason: `unknown key ${receipt.kid}` };
  const { signature, ...body } = receipt;
  const pub = await crypto.subtle.importKey("raw", fromB64u(key.public_key), { name: "Ed25519" }, false, ["verify"]);
  const ok = await crypto.subtle.verify({ name: "Ed25519" }, pub, fromB64u(signature), enc.encode(canonical(body)));
  if (!ok) return { valid: false, reason: "bad signature" };
  const { receipt: _r, ...result } = answer;
  if ((await sha256hex(canonical(result))) !== receipt.result_sha256) return { valid: false, reason: "answer doesn't match the receipt" };
  return { valid: true, reason: key.status === "retired" ? "signed with a retired key" : "ok" };
}
