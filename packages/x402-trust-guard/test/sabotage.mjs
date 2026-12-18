// Negative self-test for the manifest vectors (x402-foundation/x402#4564): break the verifier in each of the
// twelve ways the reference verifiers do, run the 91 shared vectors against the broken copy, and check that exactly the
// expected cases fail. The patches are applied to a temporary copy inside the package, removed afterwards; manifest.js itself is never changed, and
// nothing here ships in the npm package.
//
//   node test/sabotage.mjs
//
// The expected failures are exactly the reference verifiers' (vectors v1.5.0, verificador/resultados.txt), the same
// set in Node, Python and Rust.
import { readFileSync, writeFileSync, mkdtempSync, copyFileSync, rmSync } from "node:fs";
import { join } from "node:path";
import { pathToFileURL, fileURLToPath } from "node:url";

const here = fileURLToPath(new URL(".", import.meta.url));
const pkg = join(here, "..");
const doc = JSON.parse(readFileSync(join(here, "fixtures/manifest-vectors.json"), "utf8"));
const FIELDS = ["outcome", "reason", "freshness", "binding", "rollback", "rollback_reason"];

const NO_KEY = `    return done(result("not-checked", { reason: "no-key-record", rollback: "not-checked", rollbackReason: "no-key-record" }));`;

const IF = '  if (hasFloor && stoppedAt6or7) return { ...r, rollback: "refused", rollback_reason: "floor-unverifiable" };';
const STEP67 = ["tampered-entry", "wrong-key", "no-key-record", "alg-mismatch", "mldsa65-key-hash-mismatch", "mldsa65-tampered",
      "rollback-v5-warm-no-floor", "bad-signature-with-valid-4524-proof", "k-not-base64url", "k-wrong-length", "h-without-pub",
      "h-not-sha256", "k-not-base64url-with-valid-4524-proof", "record-duplicate-tag", "record-two-valid",
      "warm-not-checked-keeps-floor", "floor-unverifiable-warm-with-valid-4524-proof", "floor-unverifiable-pinned-no-key-record",
      "floor-unverifiable-pinned-bad-key-with-valid-4524-proof"];

const SABOTAGE = {
  // A cold, DNS-only floor reported as a checked rollback and a plain "verified".
  "collapse-rollback": {
    patches: [
      ['const rollback = cold ? "not-checked-cold-floor" : "checked";', 'const rollback = "checked";'],
      ['const outcome = listed ? (cold ? "not-checked-cold-floor" : "verified")', 'const outcome = listed ? "verified"'],
    ],
    expect: ["valid-v7-cold-dns-floor", "rollback-v5-cold-min-lowered", "complete-absent-excluded-cold", "rollback-cold-then-warm",
      "floor-unreadable-highest-seen-string", "floor-unreadable-highest-seen-negative", "floor-unreadable-highest-seen-fraction",
      "floor-unreadable-highest-seen-too-large", "floor-null-is-cold", "floor-absent-is-cold"],
  },
  // A missing key record treated as min=0: the signature is skipped and the unauthenticated sequence is used.
  "missing-key-as-min0": {
    patches: [
      ["  if (records.length !== 1) {\n" + NO_KEY, "  if (false) {\n" + NO_KEY],
      ["  const rec = records[0];", "  const rec = records.length === 1 ? records[0] : { alg: m.alg, min: 0, missing: true };"],
      ['  if (rec.alg !== m.alg) return sigFail("alg-mismatch");', '  if (!rec.missing) {\n  if (rec.alg !== m.alg) return sigFail("alg-mismatch");'],
      ['  if (!sigBytes || !(await verify(sigBytes, signed, pub))) return sigFail("bad-signature");',
        '  if (!sigBytes || !(await verify(sigBytes, signed, pub))) return sigFail("bad-signature");\n  }'],
      ["  let pub;", "  var pub;"],
      ["  const { sig, ...unsigned } = m;", "  var { sig, ...unsigned } = m;"],
      ["  const signed = enc.encode", "  var signed = enc.encode"],
    ],
    expect: ["no-key-record", "rollback-v5-cold-no-floor", "rollback-v5-warm-no-floor", "stripped-record-with-valid-4524-proof",
      "record-duplicate-tag", "record-two-valid", "warm-not-checked-keeps-floor", "floor-unverifiable-warm-with-valid-4524-proof",
      "floor-unverifiable-pinned-no-key-record", "floor-unreadable-step6-with-valid-4524-proof"],
  },
  // An unverifiable key record treated as a refusal (open question 1, resolved the other way).
  "unverified-record-accuses": {
    patches: [[NO_KEY, NO_KEY.replace('result("not-checked"', 'result("refused-rollback"').replace('rollback: "not-checked"', 'rollback: "refused"')]],
    expect: ["no-key-record", "rollback-v5-cold-no-floor", "rollback-v5-warm-no-floor", "stripped-record-with-valid-4524-proof",
      "record-duplicate-tag", "record-two-valid", "warm-not-checked-keeps-floor", "floor-unverifiable-warm-with-valid-4524-proof",
      "floor-unverifiable-pinned-no-key-record", "floor-unreadable-step6-with-valid-4524-proof"],
  },
  // An unsupported v or alg treated as a refusal, but only when the client has a #4524 result to override, so the
  // plain unknown-alg and unknown-version vectors can't catch it (vectors v1.3.0, AMBIGUEDADES.md C3).
  "unsupported-accuses": {
    patches: [
      ['return done(result("not-checked", { reason: "unsupported-version", rollback: "not-checked", rollbackReason: "unsupported-version" }));',
        'return done(payoutProof4524 != null ? result("refused-rollback", { reason: "unsupported-version", rollback: "refused", rollbackReason: "unsupported-version" }) : result("not-checked", { reason: "unsupported-version", rollback: "not-checked", rollbackReason: "unsupported-version" }));'],
      ['return done(result("not-checked", { reason: "unsupported-alg", rollback: "not-checked", rollbackReason: "unsupported-alg" }));',
        'return done(payoutProof4524 != null ? result("refused-rollback", { reason: "unsupported-alg", rollback: "refused", rollbackReason: "unsupported-alg" }) : result("not-checked", { reason: "unsupported-alg", rollback: "not-checked", rollbackReason: "unsupported-alg" }));'],
    ],
    expect: ["unknown-alg-with-valid-4524-proof", "unknown-version-with-valid-4524-proof", "v2-renamed-fields-with-valid-4524-proof"],
  },
  // The v1.3.0 combining rule (D1 in v1.4.0): only not-checked takes the #4524 result, so a manifest that fails
  // or verifies can paper over a #4524 mismatch.
  "manifest-overrides-4524": {
    patches: [["export function withPayoutProof(r, payoutProof4524) {\n  if (!PROOF_4524.has(payoutProof4524)) return r;",
      "export function withPayoutProof(r, payoutProof4524) {\n  if (!PROOF_4524.has(payoutProof4524)) return r;\n" +
      "  return r.outcome === \"not-checked\" ? { ...r, binding: payoutProof4524 } : r;"]],
    expect: ["malformed-with-4524-mismatch", "bad-signature-with-4524-mismatch", "origin-mismatch-with-4524-mismatch",
      "not-listed-with-4524-mismatch", "verified-with-4524-mismatch", "bad-signature-with-valid-4524-proof",
      "k-not-base64url-with-valid-4524-proof", "floor-unverifiable-pinned-bad-key-with-valid-4524-proof",
      "cold-bad-key-with-valid-4524-proof"],
  },
  // The v1.3.0 order (C1): the v1 schema before the version check, so a future version reads as malformed.
  "schema-before-version": {
    patches: [["    if (m.v === 1) checkSchema(m);", "    checkSchema(m);"]],
    expect: ["v2-renamed-fields", "v2-renamed-fields-with-valid-4524-proof", "v2-minimal"],
  },
  // Client state: a fetch that ends without passing steps 1 to 8 clears highest_seen instead of keeping it.
  "not-checked-resets-floor": {
    patches: [["  const done = (r) => ({ ...withPayoutProof(r, payoutProof4524), client: state });",
      "  const done = (r) => ({ ...withPayoutProof(r, payoutProof4524), client: r.freshness == null ? { ...state, highest_seen: null } : state });"]],
    expect: ["warm-not-checked-keeps-floor", "refused-fetch-keeps-floor", "rollback-cold-then-warm"],
  },
  // Unverifiable floor (D2, v1.5.0). The v1.4.0 behaviour: a warm or pinned client stopped at step 6 or 7 keeps
  // rollback not-checked.
  "floor-skipped": {
    patches: [[IF, IF.replace("hasFloor && stoppedAt6or7", "false")]],
    expect: [...STEP67, "bad-signature-with-4524-mismatch"],
  },
  // floor-unverifiable leaks into binding as a mismatch (its case already a #4524 mismatch can't tell).
  "floor-unverifiable-accuses": {
    patches: [[IF, IF.replace('{ ...r, rollback', '{ ...r, binding: "mismatch", rollback')]],
    expect: STEP67,
  },
  // Applied to a cold client too, which has no floor to protect.
  "floor-unverifiable-cold": {
    patches: [["  const hasFloor = hs.value !== null || pf.value !== null;", "  const hasFloor = true;"]],
    expect: ["rollback-v5-cold-no-floor", "stripped-record-with-valid-4524-proof", "cold-bad-key-with-valid-4524-proof"],
  },
  // Applied at steps 3 and 5 too (unsupported v or alg), which are body-side.
  "floor-unverifiable-body-side": {
    patches: [['r.outcome === "refused-signature";', 'r.outcome === "refused-signature" ||\n    (r.outcome === "not-checked" && (r.reason === "unsupported-version" || r.reason === "unsupported-alg"));']],
    expect: ["unknown-alg", "unknown-version", "unknown-alg-with-valid-4524-proof", "unknown-version-with-valid-4524-proof",
      "v2-renamed-fields", "v2-renamed-fields-with-valid-4524-proof", "v2-minimal"],
  },
  // Client state: a stored floor that isn't an integer in 0..2^53-1 read as no floor (cold, fail-open).
  "floor-unreadable-as-cold": {
    patches: [['  if ((hs.unreadable || pf.unreadable) && r.outcome !== "refused-rollback") {', '  if (false) {']],
    expect: ["floor-unreadable-highest-seen-string", "floor-unreadable-highest-seen-negative", "floor-unreadable-highest-seen-fraction",
      "floor-unreadable-highest-seen-too-large", "floor-unreadable-pinned-string", "floor-unreadable-step6-with-valid-4524-proof"],
  },
};

const pick = (r) => JSON.stringify(FIELDS.map((k) => r[k] ?? null));

async function failures(verifyManifest) {
  const failed = [];
  for (const v of doc.vectors) {
    const run = (step, client) => verifyManifest({ request: step.request, manifestText: step.manifest_text,
      txt: (name) => (step.dns || {})[name] || [], client, payoutProof4524: step.payout_proof_4524 });
    let ok = true;
    try {
      if (v.input.steps) {
        let client = { ...v.input.client };
        for (const [i, step] of v.input.steps.entries()) {
          const r = await run(step, client);
          const want = v.expected.steps[i];
          if (pick(r) !== pick(want) || JSON.stringify(r.client) !== JSON.stringify(want.client_after)) ok = false;
          client = r.client;
        }
      } else if (pick(await run(v.input, v.input.client)) !== pick(v.expected)) ok = false;
    } catch {
      ok = false;
    }
    if (!ok) failed.push(v.id);
  }
  return failed;
}

let bad = 0;
const clean = await failures((await import(pathToFileURL(join(pkg, "manifest.js")).href)).verifyManifest);
console.log(`unmodified: ${doc.vectors.length - clean.length}/${doc.vectors.length} pass`);
if (clean.length) bad++;

const src = readFileSync(join(pkg, "manifest.js"), "utf8");
for (const [mode, { patches, expect }] of Object.entries(SABOTAGE)) {
  // Inside the package, so the copy resolves the same optional dependencies (@noble/post-quantum for ML-DSA).
  const dir = mkdtempSync(join(pkg, `.sabotage-${mode}-`));
  try {
    let s = src;
    for (const [from, to] of patches) {
      if (s.split(from).length !== 2) throw new Error(`${mode}: patch target not found exactly once: ${from.slice(0, 60)}`);
      s = s.replace(from, to);
    }
    writeFileSync(join(dir, "manifest.js"), s);
    copyFileSync(join(pkg, "receipt.js"), join(dir, "receipt.js"));
    const failed = await failures((await import(pathToFileURL(join(dir, "manifest.js")).href)).verifyManifest);
    const match = JSON.stringify([...failed].sort()) === JSON.stringify([...expect].sort());
    console.log(`${mode}: fails ${failed.length} (${failed.join(", ")}) ${match ? "as expected" : `EXPECTED ${expect.join(", ")}`}`);
    if (!match) bad++;
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}
process.exit(bad ? 1 : 0);
