// Where x402-trust-guard lands on the open items in the Rust verifier's AMBIGUEDADES.md
// (johnInarti/x402-payto-manifest-vectors, verificador/rust). Each probe is an unsigned manifest with no key
// record, so it shows which step an input reaches (step 2 schema, step 3 version, step 5 alg, step 6 lookup),
// not a final "verified". No network: DNS is a stub that records the name asked.
//
//   node test/ambiguities.mjs
import { verifyManifest } from "../manifest.js";
const req = { resource: "https://api.example.com/x", network: "eip155:8453", payTo: "0x" + "a".repeat(40) };
const base = { v: 1, origin: "https://api.example.com", sequence: 7, issued_at: "2026-11-17T00:00:00Z", complete: true,
  entries: [{ network: "eip155:8453", address: "0x" + "a".repeat(40) }], alg: "Ed25519", kid: "s1._x402key.api.example.com", sig: "AAAA" };
const looked = [];
const txt = (n) => { looked.push(n); return []; };
async function run(label, m, extra = {}) {
  looked.length = 0;
  const text = typeof m === "string" ? m : JSON.stringify(m);
  const r = await verifyManifest({ request: req, manifestText: text, txt, client: {}, ...extra });
  console.log(label.padEnd(38), r.outcome, r.reason, "binding=" + r.binding, "rollback=" + r.rollback, looked.length ? "looked up " + looked[0] : "");
}
await run("A1 fractional issued_at", { ...base, issued_at: "2026-11-17T00:00:00.5Z" });
await run("A2 unknown member -1", { ...base, x: -1 });
await run("A3 over 65,536 bytes", { ...base, pad: "x".repeat(65600) });
await run("C1 v2 doc without entries", { v: 2, origin: base.origin, sequence: 7, issued_at: base.issued_at, complete: true, alg: "Ed25519", kid: base.kid, sig: "AAAA" });
await run("C1 v2 doc with v1 fields", { ...base, v: 2 });
await run("C3 unknown alg + 4524 verified", { ...base, alg: "Foo-1" }, { payoutProof4524: "verified" });
await run("C3 unknown v + 4524 verified", { ...base, v: 9 }, { payoutProof4524: "verified" });
await run("C4 selector s_1", { ...base, kid: "s_1._x402key.api.example.com" });
await run("C5 address 300 chars", { ...base, entries: [{ network: "solana:x", address: "A".repeat(300) }] });
