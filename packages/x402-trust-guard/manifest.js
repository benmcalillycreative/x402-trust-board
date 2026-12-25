// Signed payout manifest with a sequence floor: the rollback profile in x402-foundation/x402#4564,
// additive to the payout proof (#4524). The manifest at /.well-known/x402-payto-manifest.json lists an
// origin's payout addresses with a monotonic `sequence`, signed by a key published in DNS at `kid`
// (`<selector>._x402key.<host>`). Restoring an old, honestly signed manifest is refused once the client
// has a floor: the highest sequence it has already verified, or one pinned from somewhere other than the
// origin. A client whose only floor is the DNS `min` a TXT writer controls gets not-checked-cold-floor,
// never verified.
//
// Every result carries two fields that must not be flattened: `binding` (the #4524 outcome, in #4524's
// words) and `rollback` (whether the floor was checked), each with its own reason. The shared vectors in
// test/fixtures/manifest-vectors.json pin the behavior.

import { canonical } from "./receipt.js";
import { walletKey } from "./proofs.js";

export const MANIFEST_PATH = "/.well-known/x402-payto-manifest.json";
export const MAX_MANIFEST_BYTES = 65536;
const SIGNING_PREFIX = "x402-payto-manifest:v1\n";
const MAX_SEQUENCE = Number.MAX_SAFE_INTEGER; // 2^53 - 1
const enc = new TextEncoder();

// ---------------------------------------------------------------- strict JSON

/** A number the format doesn't allow (fraction, exponent, negative, unsafe). Parsing keeps going, so a
 *  document with an unsupported `v` still reads as not-checked; the v1 schema then refuses it. */
class BadNumber {
  constructor(lexeme) {
    this.lexeme = lexeme;
  }
}

class Refused extends Error {
  constructor(reason) {
    super(reason);
    this.reason = reason;
  }
}

/**
 * RFC 8259 + I-JSON, stricter than JSON.parse: duplicate member names and lone surrogates are refused, so
 * two conforming verifiers can't read one document two ways. A number that isn't an integer in 0..2^53-1
 * comes back as a BadNumber, which the v1 schema refuses. Throws Refused("invalid-json" | "duplicate-key").
 */
export function parseStrict(text) {
  let i = 0;
  const n = text.length;
  const fail = (reason = "invalid-json") => { throw new Refused(reason); };
  const ws = () => { while (i < n && " \t\n\r".includes(text[i])) i++; };

  function str() {
    if (text[i] !== '"') fail();
    i++;
    let out = "";
    for (;;) {
      if (i >= n) fail();
      const c = text[i];
      const code = c.charCodeAt(0);
      if (c === '"') { i++; break; }
      if (code < 0x20) fail();
      if (c === "\\") {
        const e = text[i + 1];
        i += 2;
        if (e === "u") {
          const hex = text.slice(i, i + 4);
          if (!/^[0-9a-fA-F]{4}$/.test(hex)) fail();
          out += String.fromCharCode(parseInt(hex, 16));
          i += 4;
        } else {
          const map = { '"': '"', "\\": "\\", "/": "/", b: "\b", f: "\f", n: "\n", r: "\r", t: "\t" };
          if (!(e in map)) fail();
          out += map[e];
        }
      } else {
        out += c;
        i++;
      }
    }
    // I-JSON: no lone surrogates, whether escaped or raw.
    for (let k = 0; k < out.length; k++) {
      const u = out.charCodeAt(k);
      if (u >= 0xd800 && u <= 0xdbff) {
        const lo = out.charCodeAt(k + 1);
        if (!(lo >= 0xdc00 && lo <= 0xdfff)) fail();
        k++;
      } else if (u >= 0xdc00 && u <= 0xdfff) fail();
    }
    return out;
  }

  function num() {
    const m = /^-?(0|[1-9][0-9]*)(\.[0-9]+)?([eE][+-]?[0-9]+)?/.exec(text.slice(i));
    if (!m) fail();
    i += m[0].length;
    // Well-formed JSON, but the format allows only integer tokens in 0..2^53-1.
    if (!/^(0|[1-9][0-9]*)$/.test(m[0]) || !Number.isSafeInteger(Number(m[0]))) return new BadNumber(m[0]);
    return Number(m[0]);
  }

  function value() {
    ws();
    const c = text[i];
    if (c === "{") {
      i++;
      const obj = {};
      const seen = new Set();
      ws();
      if (text[i] === "}") { i++; return obj; }
      for (;;) {
        ws();
        const k = str();
        if (seen.has(k)) fail("duplicate-key");
        seen.add(k);
        ws();
        if (text[i] !== ":") fail();
        i++;
        const v = value();
        Object.defineProperty(obj, k, { value: v, enumerable: true, writable: true, configurable: true });
        ws();
        if (text[i] === ",") { i++; continue; }
        if (text[i] === "}") { i++; return obj; }
        fail();
      }
    }
    if (c === "[") {
      i++;
      const arr = [];
      ws();
      if (text[i] === "]") { i++; return arr; }
      for (;;) {
        arr.push(value());
        ws();
        if (text[i] === ",") { i++; continue; }
        if (text[i] === "]") { i++; return arr; }
        fail();
      }
    }
    if (c === '"') return str();
    if (text.startsWith("true", i)) { i += 4; return true; }
    if (text.startsWith("false", i)) { i += 5; return false; }
    if (text.startsWith("null", i)) { i += 4; return null; }
    if (c === "-" || (c >= "0" && c <= "9")) return num();
    return fail();
  }

  if (typeof text !== "string") fail();
  const v = value();
  ws();
  if (i !== n) fail();
  return v;
}

// ---------------------------------------------------------------- schema

const isObj = (v) => v !== null && typeof v === "object" && !Array.isArray(v) && !(v instanceof BadNumber);
const isStr = (v) => typeof v === "string";
const isInt = (v) => Number.isSafeInteger(v) && v >= 0 && v <= MAX_SEQUENCE;
const CAIP2 = /^[-a-z0-9]{3,8}:[-_a-zA-Z0-9]{1,32}$/;
// RFC 3339 UTC: an optional 1-9 digit fraction, ASCII digits, a real calendar date, second 00-60.
const RFC3339_UTC = /^([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(\.[0-9]{1,9})?Z$/;

function isRfc3339Utc(s) {
  const m = RFC3339_UTC.exec(s);
  if (!m) return false;
  const [y, mo, d, h, mi, se] = m.slice(1, 7).map(Number);
  const leap = (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0;
  const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][mo - 1];
  return mo >= 1 && mo <= 12 && d >= 1 && d <= days && h <= 23 && mi <= 59 && se <= 60;
}

/** Every number anywhere in the document is an integer in 0..2^53-1 (unknown members included). */
const allNumbersInt = (v) =>
  v instanceof BadNumber ? false
    : Array.isArray(v) ? v.every(allNumbersInt)
      : isObj(v) ? Object.values(v).every(allNumbersInt)
        : true;

function checkSchema(m) {
  const ok =
    isObj(m) && allNumbersInt(m) &&
    isInt(m.v) &&
    isStr(m.origin) &&
    isInt(m.sequence) &&
    isStr(m.issued_at) && isRfc3339Utc(m.issued_at) &&
    typeof m.complete === "boolean" &&
    Array.isArray(m.entries) && m.entries.length >= 1 && m.entries.length <= 256 &&
    m.entries.every((e) => isObj(e) && isStr(e.network) && CAIP2.test(e.network) &&
      isStr(e.address) && e.address.length >= 1 && e.address.length <= 128 &&
      (e.asset === undefined || isStr(e.asset)) && (e.wallet_sig === undefined || isStr(e.wallet_sig))) &&
    isStr(m.alg) &&
    isStr(m.kid) &&
    (m.pub === undefined || isStr(m.pub)) &&
    isStr(m.sig);
  if (!ok) throw new Refused("schema");
}

// ---------------------------------------------------------------- key record

// tag-spec = *WSP tag-name *WSP "=" *WSP tag-value *WSP; tags separated by ";", one optional trailing ";".
const TAG_SPEC = /^[ \t]*([A-Za-z][A-Za-z0-9_]*)[ \t]*=[ \t]*((?:[\x21-\x3a\x3c-\x7e]+(?:[ \t]+[\x21-\x3a\x3c-\x7e]+)*)?)[ \t]*$/;

/**
 * One TXT record at `kid` -> { alg, k?, h?, min? }, or null when it isn't a valid x402key1 record (the ABNF in
 * #4564, "Key discovery"). Tag names are case-insensitive, a repeated tag invalidates the record, and `v=` may
 * appear anywhere. `k=` and `h=` are not decoded here: a key that doesn't decode is refused at step 7.
 */
export function parseKeyRecord(text) {
  const parts = String(text).split(";");
  if (parts.length > 1 && /^[ \t]*$/.test(parts[parts.length - 1])) parts.pop();
  const f = Object.create(null);
  for (const part of parts) {
    const t = TAG_SPEC.exec(part);
    if (!t) return null;
    const name = t[1].toLowerCase();
    if (name in f) return null;
    f[name] = t[2];
  }
  if (f.v !== "x402key1" || !f.alg || (f.k === undefined) === (f.h === undefined)) return null;
  if (f.use !== undefined && !f.use.split(",").map((s) => s.replace(/^[ \t]+|[ \t]+$/g, "")).includes("payto")) return null;
  if (f.min !== undefined && !(/^(0|[1-9][0-9]*)$/.test(f.min) && Number.isSafeInteger(Number(f.min)))) return null;
  const rec = { alg: f.alg };
  if (f.k !== undefined) rec.k = f.k;
  else rec.h = f.h;
  if (f.min !== undefined) rec.min = Number(f.min);
  return rec;
}

// ---------------------------------------------------------------- signatures

/** base64url without padding -> bytes, or null when the text isn't in that alphabet. */
const fromB64u = (s) => {
  if (typeof s !== "string" || !/^[A-Za-z0-9_-]*$/.test(s) || s.length % 4 === 1) return null;
  return Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((s.length + 3) % 4)), (c) => c.charCodeAt(0));
};
const KEY_BYTES = { Ed25519: 32, "ML-DSA-65": 1952 };
const hex = (buf) => [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");

let mldsa; // undefined: not looked for yet; null: not installed
async function loadMlDsa() {
  if (mldsa !== undefined) return mldsa;
  try {
    mldsa = (await import("@noble/post-quantum/ml-dsa.js")).ml_dsa65;
  } catch {
    mldsa = null;
  }
  return mldsa;
}

/**
 * The algorithms this client can check. ML-DSA-65 needs the optional peer dependency
 * @noble/post-quantum; without it an ML-DSA-65 manifest reads not-checked (unsupported-alg), never
 * refused and never verified. `opts.verifiers` can supply or override an algorithm:
 * { "ML-DSA-65": (sig, msg, pub) => boolean | Promise<boolean> }.
 */
async function verifierFor(alg, opts) {
  if (opts.verifiers && Object.hasOwn(opts.verifiers, alg)) {
    return typeof opts.verifiers[alg] === "function" ? opts.verifiers[alg] : null; // null switches it off
  }
  if (alg === "Ed25519") {
    return async (sig, msg, pub) => {
      try {
        const key = await crypto.subtle.importKey("raw", pub, { name: "Ed25519" }, false, ["verify"]);
        return await crypto.subtle.verify({ name: "Ed25519" }, key, sig, msg);
      } catch {
        return false;
      }
    };
  }
  if (alg === "ML-DSA-65") {
    const m = await loadMlDsa();
    if (!m) return null;
    return (sig, msg, pub) => {
      try {
        return m.verify(sig, msg, pub); // FIPS 204, empty context
      } catch {
        return false;
      }
    };
  }
  return null;
}

// ---------------------------------------------------------------- verification

const BINDING = {
  verified: "verified",
  "binding-mismatch": "mismatch",
  "not-checked-cold-floor": "verified",
  "refused-rollback": "mismatch",
  excluded: "mismatch",
  "not-listed": "absent",
  "refused-signature": "malformed",
  "refused-origin": "malformed",
  "refused-malformed": "malformed",
  "not-checked": "unchecked",
  absent: "absent",
};

const PROOF_4524 = new Set(["verified", "mismatch", "malformed", "absent", "unchecked"]);

/**
 * Combining with #4524 (#4564 "Combining with #4524", vectors v1.4.0 and v1.5.0), given the #4524 result the client got for
 * the plain payout proof:
 *   1. a #4524 mismatch is never lifted; over a manifest that verified, the outcome becomes binding-mismatch;
 *   2. only refused-rollback and excluded add a mismatch;
 *   3. verified and not-checked-cold-floor give verified;
 *   4. everything else passes the #4524 result through.
 * Without a #4524 result, each outcome keeps the table's binding. A key record the client couldn't verify
 * therefore never counts against the payTo, and a refused manifest never lifts a #4524 mismatch.
 */
export function withPayoutProof(r, payoutProof4524) {
  if (!PROOF_4524.has(payoutProof4524)) return r;
  const signedOk = r.outcome === "verified" || r.outcome === "not-checked-cold-floor";
  if (payoutProof4524 === "mismatch") {
    return { ...r, outcome: signedOk ? "binding-mismatch" : r.outcome, binding: "mismatch" };
  }
  if (r.outcome === "refused-rollback" || r.outcome === "excluded" || r.outcome === "binding-mismatch") {
    return { ...r, binding: "mismatch" };
  }
  return { ...r, binding: signedOk ? "verified" : payoutProof4524 };
}

function result(outcome, { reason = null, freshness = null, rollback, rollbackReason = null, sequence = null } = {}) {
  return { outcome, reason, freshness, binding: BINDING[outcome], rollback, rollback_reason: rollbackReason, sequence };
}

// CAIP-19 asset ids: an EVM token address is hex, so its case carries no meaning.
const sameAsset = (network, a, b) =>
  network.startsWith("eip155:") ? String(a).toLowerCase() === String(b).toLowerCase() : a === b;

const sameAddress = (network, a, b) =>
  network.startsWith("eip155:")
    ? /^0x[0-9a-fA-F]{40}$/.test(a) && /^0x[0-9a-fA-F]{40}$/.test(b) && a.toLowerCase() === b.toLowerCase()
    : a === b;

/**
 * Check one payment request against a payout manifest. Pure apart from signature checks: the caller
 * supplies the manifest text and the TXT records.
 *
 * @param {object} p
 * @param {{resource: string, network: string, payTo: string, asset?: string}} p.request  from the 402
 * @param {string|null} p.manifestText  the body at /.well-known/x402-payto-manifest.json, or null (none)
 * @param {(name: string) => string[] | Promise<string[]>} p.txt  TXT records at a name, each joined
 * @param {{highest_seen?: number|null, pinned_floor?: number|null}} [p.client]
 * @param {string} [p.payoutProof4524]  the #4524 outcome the client got for the plain payout proof
 *   (verified | mismatch | malformed | absent | unchecked), combined into `binding` (see withPayoutProof)
 * @param {{verifiers?: object}} [opts]
 * @returns {Promise<{outcome, reason, freshness, binding, rollback, rollback_reason, sequence, client}>}
 *   `client` is the client state to keep: highest_seen moves up only after steps 1 to 8 pass.
 *
 * Client floors (vectors v1.5.0): a stored highest_seen or pinned_floor that isn't an integer in 0..2^53-1 is
 * unreadable, never "no floor". It gives rollback refused / floor-unreadable on every path except a step-8
 * refusal against a readable floor, and highest_seen is left as it was. A client with a floor whose fetch stops
 * at step 6 (no valid key record) or step 7 (refused-signature) gives rollback refused / floor-unverifiable.
 * Both change only rollback and rollback_reason: outcome, reason, freshness and binding stay as they are, so
 * neither counts against the payTo. When both apply, floor-unreadable wins.
 */
export async function verifyManifest(p, opts = {}) {
  const client = p.client || {};
  const hs = readFloor(client.highest_seen);
  const pf = readFloor(client.pinned_floor);
  const r = await verifySteps({ ...p, client: { highest_seen: hs.value, pinned_floor: pf.value } }, opts);
  if ((hs.unreadable || pf.unreadable) && r.outcome !== "refused-rollback") {
    return { ...r, rollback: "refused", rollback_reason: "floor-unreadable", client: { highest_seen: client.highest_seen, pinned_floor: client.pinned_floor } };
  }
  const hasFloor = hs.value !== null || pf.value !== null;
  const stoppedAt6or7 = (r.outcome === "not-checked" && r.reason === "no-key-record") || r.outcome === "refused-signature";
  if (hasFloor && stoppedAt6or7) return { ...r, rollback: "refused", rollback_reason: "floor-unverifiable" };
  return r;
}

// null or absent: no floor. An integer in 0..2^53-1: the floor. Anything else: unreadable.
function readFloor(v) {
  if (v === null || v === undefined) return { value: null, unreadable: false };
  if (typeof v === "number" && Number.isSafeInteger(v) && v >= 0) return { value: v, unreadable: false };
  return { value: null, unreadable: true };
}

async function verifySteps({ request, manifestText, txt, client = {}, payoutProof4524 }, opts = {}) {
  const state = { highest_seen: client.highest_seen ?? null, pinned_floor: client.pinned_floor ?? null };
  const done = (r) => ({ ...withPayoutProof(r, payoutProof4524), client: state });

  // 1. No manifest.
  if (manifestText === null || manifestText === undefined) {
    return done(result("absent", { rollback: "not-checked", rollbackReason: "no-manifest" }));
  }
  // 2. Size (before parsing), strict JSON, an object with an integer v. 3. Version. Then the v1 schema, so a
  //    future version that renames v1 fields reads not-checked, like a 404, never refused-malformed.
  let m;
  try {
    if (enc.encode(manifestText).length > MAX_MANIFEST_BYTES) throw new Refused("too-large");
    m = parseStrict(manifestText);
    if (!isObj(m) || !isInt(m.v)) throw new Refused("schema");
    if (m.v === 1) checkSchema(m);
  } catch (e) {
    if (!(e instanceof Refused)) throw e;
    return done(result("refused-malformed", { reason: e.reason, rollback: "not-checked", rollbackReason: "malformed" }));
  }
  if (m.v !== 1) {
    return done(result("not-checked", { reason: "unsupported-version", rollback: "not-checked", rollbackReason: "unsupported-version" }));
  }
  // 4. Origin and key location.
  let url;
  try {
    url = new URL(request.resource);
  } catch {
    return done(result("refused-origin", { reason: "origin-mismatch", rollback: "not-checked", rollbackReason: "origin-not-verified" }));
  }
  if (m.origin !== url.origin) {
    return done(result("refused-origin", { reason: "origin-mismatch", rollback: "not-checked", rollbackReason: "origin-not-verified" }));
  }
  // The selector is one label of [a-z0-9_-]{1,63} after ASCII lowercasing (never Unicode lowercasing), matched
  // as a whole string; no trailing dot on kid.
  const suffix = `._x402key.${url.hostname.toLowerCase()}`;
  const kid = m.kid.replace(/[A-Z]/g, (c) => c.toLowerCase());
  if (!kid.endsWith(suffix) || !/^[a-z0-9_-]{1,63}$/.test(kid.slice(0, -suffix.length))) {
    return done(result("refused-origin", { reason: "kid-outside-origin", rollback: "not-checked", rollbackReason: "origin-not-verified" }));
  }
  // 5. Algorithm.
  const verify = await verifierFor(m.alg, opts);
  if (!verify) {
    return done(result("not-checked", { reason: "unsupported-alg", rollback: "not-checked", rollbackReason: "unsupported-alg" }));
  }
  // 6. Exactly one valid key record. A missing record is not min=0: nothing is verified, so stop here
  //    without comparing the (unauthenticated) sequence against anything.
  const records = ((await txt(kid)) || []).map(parseKeyRecord).filter(Boolean);
  if (records.length !== 1) {
    return done(result("not-checked", { reason: "no-key-record", rollback: "not-checked", rollbackReason: "no-key-record" }));
  }
  const rec = records[0];
  const sigFail = (reason) =>
    done(result("refused-signature", { reason, rollback: "not-checked", rollbackReason: "signature-not-verified" }));
  // 7. In order: alg, then the key (key-hash-mismatch / bad-key), then the signature.
  if (rec.alg !== m.alg) return sigFail("alg-mismatch");
  let pub;
  if (rec.k !== undefined) {
    pub = fromB64u(rec.k);
  } else {
    if (!rec.h.startsWith("sha256:") || m.pub === undefined) return sigFail("key-hash-mismatch");
    pub = fromB64u(m.pub);
    if (!pub || hex(await crypto.subtle.digest("SHA-256", pub)) !== rec.h.slice(7).toLowerCase()) return sigFail("key-hash-mismatch");
  }
  if (!pub || (Object.hasOwn(KEY_BYTES, m.alg) && pub.length !== KEY_BYTES[m.alg])) return sigFail("bad-key");
  const { sig, ...unsigned } = m;
  const signed = enc.encode(SIGNING_PREFIX + canonical(unsigned));
  const sigBytes = fromB64u(sig);
  if (!sigBytes || !(await verify(sigBytes, signed, pub))) return sigFail("bad-signature");
  // 8. Rollback, in this order.
  const refuse = (why) =>
    done(result("refused-rollback", { reason: why, rollback: "refused", rollbackReason: why, sequence: m.sequence }));
  if (state.highest_seen !== null && m.sequence < state.highest_seen) return refuse("below-highest-seen");
  if (state.pinned_floor !== null && m.sequence < state.pinned_floor) return refuse("below-pinned-floor");
  if (rec.min !== undefined && m.sequence < rec.min) return refuse("below-dns-min");
  // 9. Freshness, from the client's state before this manifest.
  const freshness = state.highest_seen !== null ? "warm" : state.pinned_floor !== null ? "pinned" : "dns-only";
  const cold = freshness === "dns-only";
  state.highest_seen = Math.max(state.highest_seen ?? m.sequence, m.sequence);
  const rollback = cold ? "not-checked-cold-floor" : "checked";
  const rollbackReason = cold ? "no-independent-floor" : null;
  // 10. Is payTo listed for this network (and asset, when the entry names one)?
  const listed = m.entries.some((e) =>
    e.network === request.network &&
    sameAddress(request.network, String(request.payTo ?? ""), e.address) &&
    (e.asset === undefined || sameAsset(request.network, e.asset, request.asset)));
  const outcome = listed ? (cold ? "not-checked-cold-floor" : "verified") : m.complete ? "excluded" : "not-listed";
  return done(result(outcome, { freshness, rollback, rollbackReason, sequence: m.sequence }));
}

// ---------------------------------------------------------------- from an x402 payment request

const NETWORK_ALIASES = { base: "eip155:8453", "base-sepolia": "eip155:84532" };

/** An x402 requirement (v1 or v2) -> the request fields the manifest check compares. */
export function manifestRequest(resource, req) {
  const network = NETWORK_ALIASES[req?.network] || req?.network || "";
  let asset = req?.asset;
  // x402 quotes an EVM token by its contract address; the manifest names assets in CAIP-19.
  if (asset && network.startsWith("eip155:") && /^0x[0-9a-fA-F]{40}$/.test(asset)) asset = `${network}/erc20:${asset}`;
  return { resource, network, payTo: req?.payTo, asset };
}

/**
 * Per-origin client state and a short result cache, for use inside a payment hook. highest_seen is kept in
 * memory: a fresh process starts cold. Pass `pinnedFloors` ({ "https://api.example.com": 7 }) for origins
 * whose current sequence you learned some other way, and `state` (a Map you keep) to carry highest_seen
 * across restarts.
 */
export class ManifestCache {
  constructor({ fetch: f = globalThis.fetch, doh, pinnedFloors = {}, state = new Map(), cacheSeconds = 300, verifiers } = {}) {
    Object.assign(this, { f, doh, pinnedFloors, state, cacheSeconds, verifiers, results: new Map() });
  }

  /** @param {{payoutProof4524?: string}} [o]  the #4524 result for this payTo, used as binding when not-checked */
  async check(request, { payoutProof4524 } = {}) {
    const origin = new URL(request.resource).origin;
    const key = [origin, request.network, walletKey(request.payTo), request.asset].join("|");
    const hit = this.results.get(key);
    if (hit && hit.until > Date.now()) return withPayoutProof(hit.result, payoutProof4524);
    const client = { highest_seen: null, ...this.state.get(origin), pinned_floor: this.pinnedFloors[origin] ?? null };
    const result = await checkManifest(request, { client, fetch: this.f, doh: this.doh, verifiers: this.verifiers });
    this.state.set(origin, { highest_seen: result.client.highest_seen });
    this.results.set(key, { result, until: Date.now() + this.cacheSeconds * 1000 });
    if (this.results.size > 1000) this.results.delete(this.results.keys().next().value);
    return withPayoutProof(result, payoutProof4524);
  }
}

// ---------------------------------------------------------------- live fetch

/**
 * Fetch an origin's manifest and DNS key record, then verify. DNS goes over DoH (Cloudflare by
 * default). The caller keeps `client` state per origin between calls; a cold client becomes warm
 * after its first successful check.
 */
export async function checkManifest(request, { client = {}, fetch: f = globalThis.fetch, doh = "https://cloudflare-dns.com/dns-query", payoutProof4524, ...opts } = {}) {
  const url = new URL(request.resource);
  let manifestText = null;
  const res = await f(url.origin + MANIFEST_PATH, { redirect: "manual", headers: { accept: "application/json" } });
  if (res.status === 200) {
    const buf = await res.arrayBuffer();
    if (buf.byteLength > MAX_MANIFEST_BYTES) manifestText = "x".repeat(MAX_MANIFEST_BYTES + 1); // refused as malformed
    else manifestText = new TextDecoder("utf-8", { fatal: false }).decode(buf);
  } else if (res.status !== 404 && res.status !== 410) {
    return { ...withPayoutProof(result("not-checked", { reason: `manifest-http-${res.status}`, rollback: "not-checked", rollbackReason: "no-manifest" }), payoutProof4524), client };
  }
  const txt = async (name) => {
    const r = await f(`${doh}?name=${encodeURIComponent(name)}&type=TXT`, { headers: { accept: "application/dns-json" } });
    if (!r.ok) return [];
    const j = await r.json();
    return (j.Answer || []).filter((a) => a.type === 16).map((a) => {
      const parts = [...String(a.data).matchAll(/"((?:[^"\\]|\\.)*)"/g)].map((x) => x[1].replace(/\\(.)/g, "$1"));
      return parts.length ? parts.join("") : String(a.data);
    });
  };
  return verifyManifest({ request, manifestText, txt, client, payoutProof4524 }, opts);
}
