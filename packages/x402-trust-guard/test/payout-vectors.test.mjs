// The shared payout-proof vectors (docs/payout-proof-vectors.json): chain family and n= (spec 3.1, 6.2) and the
// signed forwarded list (3.2, 4.4). Each case runs through proofs.js decide(); then deliberate breaks of the
// rules must each fail exactly the cases written to catch them, so the vectors can't pass a verifier that
// skips a rule.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, writeFileSync, rmSync } from "node:fs";
import { recoverMessageAddress } from "viem";
import * as proofs from "../proofs.js";

const doc = JSON.parse(readFileSync(new URL("../../../docs/payout-proof-vectors.json", import.meta.url), "utf8"));
const verify = async (address, message, signature) =>
  (await recoverMessageAddress({ message, signature })).toLowerCase() === address.toLowerCase();
const run = (decide, c) => decide({ host: c.input.host, dns: c.input.dns, file: c.input.file,
  payTo: c.input.quote.payTo, network: c.input.quote.network, verify });

async function failures(decide) {
  const failed = [];
  for (const c of doc.cases) {
    const got = await run(decide, c).catch(() => null);
    const want = c.expected;
    const same = got && got.outcome === want.outcome && got.forwarded_list === want.forwarded_list &&
      got.uncovered === want.uncovered &&
      (want.level === undefined || got.level === want.level);
    if (!same) failed.push(c.id);
  }
  return failed;
}

test("vector file: 41 cases, test keys match their addresses", async () => {
  assert.equal(doc.cases.length, 41);
  const { privateKeyToAccount } = await import("viem/accounts");
  for (const k of doc.keys) assert.equal(privateKeyToAccount(k.private_key).address, k.address);
});

for (const c of doc.cases) {
  test(`payout vector ${c.id}`, async () => {
    const got = await run(proofs.decide, c);
    assert.equal(got.outcome, c.expected.outcome, c.why);
    assert.equal(got.forwarded_list, c.expected.forwarded_list);
    if (c.expected.level) assert.equal(got.level, c.expected.level);
    assert.equal(got.uncovered, c.expected.uncovered);
  });
}

const SABOTAGE = {
  // Every proof counts toward a mismatch, whatever its family (the rule before n=).
  "no-family-rule": [["const inFamily = own.filter((p) => appliesTo(p, network) && (fam === null || p.family === null || p.family === fam));",
    "const inFamily = own.filter((p) => appliesTo(p, network));"],
    ["algorand-quote-evm-only-proofs", "evm-quote-without-network"]],
  // A host-wide relay pass: any address outside the host's set reads forwarded once a valid list exists.
  "host-wide-relay": [['  return { outcome: "mismatch", ...H };\n}',
    '  return { outcome: forwardedList === "valid" ? "forwarded" : "mismatch", ...H };\n}'],
    ["relay-own-route-swapped"]],
  // The forwarded list counts without its signature being checked.
  "unsigned-list-counts": [['  const addrs = Array.isArray(fw.addresses) ? fw.addresses.filter((a) => typeof a === "string") : [];\n',
    '  const addrs = Array.isArray(fw.addresses) ? fw.addresses.filter((a) => typeof a === "string") : [];\n  return { status: "valid", addresses: addrs };\n'],
    ["forwarded-list-unsigned", "forwarded-list-tampered", "forwarded-list-unproven-signer", "forwarded-signer-only-in-file",
      "forwarded-list-other-domain", "forwarded-list-over-cap"]],
  // Sort the addresses as quoted, then lower-case them (4.4 is lower-case first).
  "sort-then-lower": [["const list = [...new Set(addresses.map((a) => (EVM.test(a) ? a.toLowerCase() : a)))].sort();",
    "const list = [...new Set([...addresses].sort().map((a) => (EVM.test(a) ? a.toLowerCase() : a)))];"], ["forwarded-list-case-order"]],
  // Remove duplicates before lower-casing, so a repeat in another case survives into the text.
  "dedupe-then-lower": [["const list = [...new Set(addresses.map((a) => (EVM.test(a) ? a.toLowerCase() : a)))].sort();",
    "const list = [...new Set(addresses)].map((a) => (EVM.test(a) ? a.toLowerCase() : a)).sort();"], ["forwarded-list-duplicate-address"]],
  // Treat a repeated address as a malformed list.
  "duplicates-invalid": [["if (addrs.length > 256 || !fw.issued",
    "if (new Set(addrs.map((a) => a.toLowerCase())).size !== addrs.length || addrs.length > 256 || !fw.issued"], ["forwarded-list-duplicate-address"]],
  // Compare only what a shortened display shows (0xabc…1234): the first 3 hex digits after 0x and the last 4.
  "shortened-compare": [["const sameAddress = (a, b) => (EVM.test(a) && EVM.test(b) ? a.toLowerCase() === b.toLowerCase() : a === b);",
    "const sameAddress = (a, b) => (EVM.test(a) && EVM.test(b) ? a.slice(0, 5).toLowerCase() === b.slice(0, 5).toLowerCase() && a.slice(-4).toLowerCase() === b.slice(-4).toLowerCase() : a === b);"],
    ["evm-lookalike-address"]],
  // No cap on the list's length.
  "no-cap": [["if (addrs.length > 256 || !fw.issued", "if (!fw.issued"], ["forwarded-list-over-cap"]],
  // The list's signer may be any wallet the file names, even when DNS decides.
  "file-signer-over-dns": [["await checkForwarded(h, fileOk ? file.forwarded : null, own.map((p) => p.address), verify);",
    "await checkForwarded(h, fileOk ? file.forwarded : null, [...own, ...fileProofs].map((p) => p.address), verify);"],
    ["forwarded-signer-only-in-file"]],
};

// Network scope (3.1 c=, 6.2): a scoped proof counts everywhere, as if c= weren't there.
SABOTAGE["no-network-scope"] = [["  if (!proof.network) return true;\n", "  return true;\n"],
  ["scoped-other-network", "scoped-quote-without-network", "scoped-swapped-other-network", "file-network-scoped-other"]];
// The signed message leaves out the Network line (spec 4).
SABOTAGE["message-without-network"] = [['(network ? `Network: ${network}\\n` : "")', '""'],
  ["scoped-own-network", "scoped-signed-without-network-line", "file-network-scoped-own"]];
// c= that disagrees with n= or isn't CAIP-2 is read as unscoped instead of malformed.
SABOTAGE["lenient-scope"] = [["if (!m || (n !== null && n !== m[1])) return { malformed: true };", "if (!m || (n !== null && n !== m[1])) { f.c = undefined; } else"],
  ["scope-family-disagrees", "scope-not-caip2"]];
// A repeated key keeps its last value instead of making the record malformed (spec 3.1).
SABOTAGE["last-key-wins"] = [["if (repeated) return { malformed: true };", ""],
  ["duplicate-address-key", "duplicate-key-other-case", "duplicate-key-same-value", "duplicate-key-beside-good-record"]];
// A repeated key keeps its first value.
SABOTAGE["first-key-wins"] = [["    if (Object.hasOwn(f, k)) repeated = true;", "    if (Object.hasOwn(f, k)) continue;"],
  ["duplicate-address-key", "duplicate-key-other-case", "duplicate-key-same-value"]];
// a= and A= are read as two different keys when looking for repeats.
SABOTAGE["repeat-check-case-sensitive"] = [["if (Object.hasOwn(f, k)) repeated = true;", "if (part.slice(0, i).trim() === k && Object.hasOwn(f, k)) repeated = true;"],
  ["duplicate-key-other-case"]];
// An untagged address of any shape is accepted.
SABOTAGE["untagged-anything"] = [["return (n ? TAGGED : LEGACY).test(a) ? null", "return TAGGED.test(a) ? null"], ["untagged-not-base58"]];

// A proof for another network is reported like a proof for another kind of chain, which clients let through.
SABOTAGE["network-gap-called-family"] = [['? "network" : "family";', '? "family" : "family";'],
  ["scoped-other-network", "scoped-quote-without-network", "scoped-swapped-other-network", "file-network-scoped-other"]];

const src = readFileSync(new URL("../proofs.js", import.meta.url), "utf8");
for (const [mode, [[from, to], expect]] of Object.entries(SABOTAGE)) {
  test(`sabotage ${mode} fails exactly its cases`, async () => {
    assert.equal(src.split(from).length, 2, `patch target for ${mode} found exactly once`);
    // Next to proofs.js, so the broken copy still finds ./psl.js; removed afterwards.
    const file = new URL(`../.sabotage-${mode}-${process.pid}.mjs`, import.meta.url);
    writeFileSync(file, src.replace(from, to));
    try {
      const broken = await import(file.href);
      assert.deepEqual((await failures(broken.decide)).sort(), [...expect].sort());
    } finally {
      rmSync(file, { force: true });
    }
  });
}
