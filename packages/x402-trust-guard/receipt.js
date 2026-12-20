// Verify the signed receipt on a paid Settle Watch answer. Same rules as the API (worker/src/receipt.js):
// the receipt without `signature` is canonical JSON (sorted keys, no whitespace) signed with Ed25519,
// and result_sha256 is SHA-256 of the canonical answer with `receipt` removed. `checked` names the url and payTo
// checked, and the quote's amount, network and asset when the caller passed them (receipts since Dec 2026).

const enc = new TextEncoder();

export function canonical(v) {
  if (v === null || typeof v !== "object") return JSON.stringify(v ?? null);
  if (Array.isArray(v)) return `[${v.map((x) => (x === undefined ? "null" : canonical(x))).join(",")}]`;
  const keys = Object.keys(v).filter((k) => v[k] !== undefined).sort();
  return `{${keys.map((k) => `${JSON.stringify(k)}:${canonical(v[k])}`).join(",")}}`;
}

const fromB64u = (s) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((s.length + 3) % 4)), (c) => c.charCodeAt(0));
export const sha256hex = async (s) => [...new Uint8Array(await crypto.subtle.digest("SHA-256", enc.encode(s)))]
  .map((b) => b.toString(16).padStart(2, "0")).join("");

/** Which field of the receipt's `checked` differs from `expect`, or null. 0x values compare without case. */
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
 * @param {object} answer  a paid /v1/check answer, with its `receipt`
 * @param {object} [opts]
 * @param {object|object[]} [opts.keys]  the keys document, or its `keys` array. Pin it: save it (or the public key)
 *        before your first payment and pass it here. Without it, the published document is fetched now, which
 *        trusts whatever that URL serves at verification time.
 * @param {string} [opts.keysUrl]
 * @param {typeof fetch} [opts.fetch]
 * @param {{url?: string, payTo?: string, amount?: string, network?: string, asset?: string}} [opts.expect]  what the
 *        receipt should name; each field given is compared with the receipt's `checked`
 * @param {number} [opts.maxAgeSeconds]  refuse a receipt issued longer ago than this. Leave it out to check a receipt
 *        as a record (an old receipt stays valid evidence); set it when the receipt is a gate before paying
 * @param {() => number} [opts.now]  clock, for tests (default Date.now)
 * @returns {Promise<{valid: boolean, reason: string, retired?: boolean}>}  `retired` is true when a key Settle Watch
 *          has since retired signed it (still valid for receipts issued while it was active)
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
  const off = checkedMismatch(receipt.checked, opts.expect);
  if (off) return { valid: false, reason: `the receipt is for a different ${off}` };
  // issued_at is inside the signed bytes, so its age can be trusted once the signature is.
  if (opts.maxAgeSeconds != null) {
    const issued = Date.parse(receipt.issued_at);
    if (!Number.isFinite(issued)) return { valid: false, reason: "the receipt has no readable issued_at" };
    const age = ((opts.now || Date.now)() - issued) / 1000;
    if (age < -300) return { valid: false, reason: "the receipt is dated in the future" };
    if (age > opts.maxAgeSeconds) return { valid: false, reason: `the receipt was issued ${Math.round(age)}s ago, over maxAgeSeconds (${opts.maxAgeSeconds})` };
  }
  // A retired key still verifies old receipts; `retired` says so as a field, not only in the reason.
  const retired = key.status === "retired";
  return { valid: true, reason: retired ? "signed with a retired key" : "ok", retired };
}

// SHA-256 of an answer as the board signs it (canonical JSON, `receipt` removed). On a paid answer it equals
// receipt.result_sha256, so a log line that carries it can be joined to the signed verdict it acted on.
export async function answerSha256(answer) {
  if (!answer || typeof answer !== "object") return null;
  const { receipt, ...rest } = answer;
  return sha256hex(canonical(rest));
}
