// Live payout-proof checks (docs/payout-proof-spec.md), shared by the check API and x402-trust-guard.
// packages/x402-trust-guard/proofs.js must stay a copy of this file (a test enforces it).
//
// Cache policy (spec section 6.1): keep a domain's proof set for min(record TTL, 24h). A quoted payTo
// that's in the set costs nothing. Only an address that isn't in it triggers a fresh DNS lookup before
// deciding, and those re-checks are rate-limited per domain so a hostile server can't make the client
// hammer DNS. A legitimate rotation passes the re-check; a swapped address on a compromised server
// fails it, because the attacker can't change the domain's DNS.

import PSL from "./psl.js";

export const DOH = "https://cloudflare-dns.com/dns-query";
export const MAX_SECONDS = 86400;
export const MIN_SECONDS = 60;
export const RECHECK_SECONDS = 60;

// Hosting platforms where many unrelated people share one parent domain: a record there proves nothing
// about a customer's subdomain (spec 3.1). The Public Suffix List's private section is the main source; this
// short list stays on top as a safety net for platforms the list covers only in part (amazonaws.com) or not
// at all. Same list as the board's x402trust/payout.py.
export const SHARED_SUFFIXES = [
  "workers.dev", "pages.dev", "onrender.com", "vercel.app", "netlify.app", "fly.dev",
  "up.railway.app", "railway.app", "herokuapp.com", "github.io", "hf.space", "sslip.io",
  "nip.io", "run.app", "appspot.com", "amazonaws.com", "cloudfront.net", "azurewebsites.net",
  "duckdns.org", "ngrok.app", "ngrok-free.app", "replit.app", "repl.co", "deno.dev",
  "supabase.co", "firebaseapp.com", "web.app", "elestio.app", "base44.app",
];
const norm = (a) => String(a || "").trim().toLowerCase();
/** A wallet as it's compared (spec 6, step 3): capitals don't matter in a 0x address, and do in every other kind. */
export const walletKey = (a) => { const s = String(a || "").trim(); return EVM.test(s) ? s.toLowerCase() : s; };

let rules = null;
function pslRules() {
  if (!rules) {
    rules = new Map();
    for (const r of PSL.icann.split("\n")) rules.set(r, "icann");
    for (const r of PSL.private.split("\n")) rules.set(r, "private");
  }
  return rules;
}

/**
 * The public suffix of a host by the full Public Suffix List (ICANN and private sections): the longest matching
 * rule, wildcards and exceptions included, else the last label. `private` is true when the rule comes from the
 * private section (a hosting platform or similar, where customers don't run the parent's DNS).
 */
export function publicSuffix(host) {
  const labels = norm(host).replace(/\.$/, "").split(".");
  const r = pslRules();
  for (let i = 0; i < labels.length; i++) {
    const name = labels.slice(i).join(".");
    if (r.has("!" + name)) return { suffix: labels.slice(i + 1).join("."), private: r.get("!" + name) === "private" };
    if (r.has(name)) return { suffix: name, private: r.get(name) === "private" };
    const wild = "*." + labels.slice(i + 1).join(".");
    if (i + 1 < labels.length && r.has(wild)) return { suffix: name, private: r.get(wild) === "private" };
  }
  return { suffix: labels[labels.length - 1], private: false };
}

/** The registrable domain: the public suffix plus one label (null for a suffix itself or a bare name). */
export function registrable(host) {
  const h = norm(host).replace(/\.$/, "");
  const { suffix } = publicSuffix(h);
  if (!h.endsWith("." + suffix)) return null;
  const rest = h.slice(0, -(suffix.length + 1)).split(".");
  return `${rest[rest.length - 1]}.${suffix}`;
}

/** The host and its parents a DNS proof could sit on, stopping before the public suffix (spec 3.1); empty for
 *  IPs, bare names and shared hosting. */
export function dnsNames(host) {
  const h = norm(host).replace(/\.$/, "");
  if (!h.includes(".") || /^[0-9.]+$/.test(h) || h.includes(":")) return [];
  if (SHARED_SUFFIXES.some((s) => h === s || h.endsWith("." + s))) return [];
  const { suffix, private: shared } = publicSuffix(h);
  if (shared || h === suffix) return [];
  const labels = h.split(".");
  const out = [];
  for (let i = 0; i < labels.length; i++) {
    const name = labels.slice(i).join(".");
    if (name === suffix) break;
    out.push(name);
  }
  return out;
}

/** The signed message (spec section 4). A network-scoped proof (c=, or a file entry's network) adds its Network line. */
export const message = (domain, address, issued, network = null) =>
  `x402 payout verification\n\nDomain: ${norm(domain)}\nPay-to: ${address.startsWith("0x") ? norm(address) : address}\n` +
  (network ? `Network: ${network}\n` : "") + `Issued: ${issued}`;

/** One DoH TXT answer's data -> the record text, joining its character strings (signatures exceed 255 bytes). */
export function joinTxt(data) {
  const parts = [...String(data).matchAll(/"((?:[^"\\]|\\.)*)"/g)].map((m) => m[1].replace(/\\(.)/g, "$1"));
  return parts.length ? parts.join("") : String(data);
}

const EVM = /^0x[0-9a-fA-F]{40}$/;
const LEGACY = /^[1-9A-HJ-NP-Za-km-z]{32,44}$/;      // untagged non-EVM records predate n= and were Solana (base58)
const TAGGED = /^[-.%a-zA-Z0-9]{1,128}$/;            // CAIP-10 account address, when n= names the family
const NAMESPACE = /^[-a-z0-9]{3,8}$/;                // CAIP-2 namespace
const CAIP2 = /^([-a-z0-9]{3,8}):([-_a-zA-Z0-9]{1,32})$/; // CAIP-2 chain ID, for c= and a file entry's network

const SOLANA = { mainnet: "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp", devnet: "EtWTRABZaYq6iMfeYKouRu166VU2xqa1",
  testnet: "4uhcVJyU9pJkvQyS88uRDiswHXSCkY3z" };
// Names some 402s use for a network (x402 v1 does), by CAIP-2 id. Same list as the board's payout.py.
const NETWORKS = new Map(Object.entries({
  base: "eip155:8453", "base-sepolia": "eip155:84532", ethereum: "eip155:1", sepolia: "eip155:11155111",
  polygon: "eip155:137", "polygon-amoy": "eip155:80002", avalanche: "eip155:43114", "avalanche-fuji": "eip155:43113",
  arbitrum: "eip155:42161", optimism: "eip155:10", solana: `solana:${SOLANA.mainnet}`, "solana-mainnet": `solana:${SOLANA.mainnet}`,
  "solana-devnet": `solana:${SOLANA.devnet}`, "solana-testnet": `solana:${SOLANA.testnet}`,
}));

/**
 * A quote's network as a CAIP-2 id, or null when it has none. A 402 can write the same network several ways ("base",
 * "EIP155:8453", "eip155:08453", Solana's whole genesis hash), and some payers accept them all. Compared as written, a swapped wallet
 * quoted on "base" isn't on the network a c= proof names, so it would read absent and get paid.
 */
export function networkId(network) {
  const n = String(network || "").trim();
  const low = n.toLowerCase();
  if (NETWORKS.has(low)) return NETWORKS.get(low);
  const i = low.indexOf(":");
  if (i < 0) return n || null;
  const [space, ref] = [low.slice(0, i), low.slice(i + 1)];
  if (space === "solana") {
    const known = Object.values(SOLANA).find((s) => ref.startsWith(s.toLowerCase()));
    if (known) return `solana:${known}`;
  }
  // Payers read an EVM chain as a number, so "eip155:08453" is paid on 8453.
  if (space === "eip155") return `eip155:${/^[0-9]+$/.test(ref) ? ref.replace(/^0+(?=[0-9])/, "") : ref}`;
  return `${space}:${n.slice(i + 1)}`;
}

/** An EVM chain whose number isn't plain digits. Some payers still find a chain in it ("eip155:8453abc" as 8453). */
const unreadableChain = (id) => /^eip155:(?![0-9]+$)/.test(id || "");

/**
 * Does a proof count for a quote on this network? A network-scoped proof counts only on its own network (spec 3.1).
 * When the quote's EVM chain can't be read, it can't be ruled out either, so the seller's EVM proofs all count.
 */
export const appliesTo = (proof, network) => {
  if (!proof.network) return true;
  const own = networkId(proof.network), quoted = networkId(network);
  return own === quoted || (unreadableChain(quoted) && own.startsWith("eip155:"));
};

/**
 * Why no proof counts for a quote although the domain publishes some (spec 6.2, reported beside `absent`):
 *   "network"  a proof in the quote's chain family exists, for another network. A buyer's wallet can sign on every
 *              network of its family, so a hijacked server can quote a network the proof leaves out
 *   "family"   the only proofs are for other chain families: the seller never said anything about this one
 *   null       the domain publishes no proof at all, or one that counts
 */
export function uncoveredBy(proofs, payTo, network) {
  if (!proofs.length || proofs.some((p) => appliesTo(p, network) && sameFamily(p, payTo, network))) return null;
  return proofs.some((p) => sameFamily(p, payTo, network)) ? "network" : "family";
}
function sameFamily(p, payTo, network) {
  const fam = quoteFamily(payTo, network), own = familyOf(p.address, p.family);
  return fam === null || own === null || own === fam;
}

/** The weakest DNSSEC state across answers (spec 6.2): validated only when every answer was. */
export function combineDnssec(states) {
  if (!states.length) return "unknown";
  if (states.includes("insecure")) return "insecure";
  return states.every((x) => x === "validated") ? "validated" : "unknown";
}
const dnssecOf = (ad) => (ad === true ? "validated" : ad === false ? "insecure" : "unknown");

/**
 * An address's chain family (spec 6.2): its tag when it has one, eip155 for a 0x address, else null (unknown).
 * For a quote, pass its CAIP-2 network: the part before the colon decides.
 */
export function familyOf(address, tag) {
  if (tag) return tag;
  return EVM.test(String(address || "")) ? "eip155" : null;
}
export function quoteFamily(payTo, network) {
  const n = networkId(network) || "";
  return n.includes(":") ? n.slice(0, n.indexOf(":")) : familyOf(payTo, null);
}

/** One address with its optional family tag -> null if usable, else why not (spec 3.1, 3.2). */
function badAddress(a, n) {
  if (!a) return "no address";
  if (n !== undefined && n !== null && !NAMESPACE.test(n)) return "bad namespace";
  if (n === "eip155" && !EVM.test(a)) return "eip155 tag on a non-0x address";
  if (EVM.test(a)) return null;
  return (n ? TAGGED : LEGACY).test(a) ? null : "unrecognised address";
}

/** One TXT record -> a proof, { malformed: true } for an x402payto1 record that can't be used, or null. */
export function parseRecord(text, domain) {
  const f = {};
  let ours = false, repeated = false;
  for (const part of text.split(";")) {
    const i = part.indexOf("=");
    const k = i > 0 ? part.slice(0, i).trim().toLowerCase() : "";
    if (!k) continue;
    if (Object.hasOwn(f, k)) repeated = true;
    f[k] = part.slice(i + 1).trim();
    if (k === "v" && f.v === "x402payto1") ours = true;
  }
  if (!ours) return null; // some other TXT record at that name
  if (repeated) return { malformed: true }; // the same key twice: verifiers could keep different values (spec 3.1)
  const n = f.n === undefined ? null : f.n.toLowerCase();
  // c= scopes the proof to one network; its namespace is the family, and an n= that disagrees is malformed.
  let network = null;
  if (f.c !== undefined) {
    const m = CAIP2.exec(f.c);
    if (!m || (n !== null && n !== m[1])) return { malformed: true };
    network = f.c;
  }
  const tag = n ?? (network ? network.slice(0, network.indexOf(":")) : null);
  if (badAddress(f.a, tag === null ? undefined : tag)) return { malformed: true };
  return { domain, address: f.a, issued: f.d || null, signature: f.s || null, family: familyOf(f.a, tag), network };
}

/** The forwarded list's signed message (spec 4.4). */
export function forwardedMessage(domain, issued, addresses) {
  const list = [...new Set(addresses.map((a) => (EVM.test(a) ? a.toLowerCase() : a)))].sort();
  return `x402 payout forwarding\n\nDomain: ${norm(domain)}\nIssued: ${issued}\nForwarded:\n${list.join("\n")}`;
}

const sameAddress = (a, b) => (EVM.test(a) && EVM.test(b) ? a.toLowerCase() === b.toLowerCase() : a === b);

/**
 * A file's forwarded list (spec 3.2, 4.4): { status: none | invalid | unproven-signer | valid | unverifiable,
 * addresses } where addresses is non-empty only when valid. `proven` lists the domain's own addresses at its
 * deciding level (its DNS proofs when it has any); the signer must be one of them.
 */
export async function checkForwarded(domain, fw, proven, verify) {
  if (fw === undefined || fw === null) return { status: "none", addresses: [] };
  if (typeof fw !== "object") return { status: "invalid", addresses: [] };
  const addrs = Array.isArray(fw.addresses) ? fw.addresses.filter((a) => typeof a === "string") : [];
  if (addrs.length > 256 || !fw.issued || !fw.signature || !EVM.test(String(fw.signer || ""))) return { status: "invalid", addresses: [] };
  if (!proven.some((a) => sameAddress(a, fw.signer))) return { status: "unproven-signer", addresses: [] };
  if (!verify) return { status: "unverifiable", addresses: [] };
  let ok = null;
  try { ok = await verify(fw.signer, forwardedMessage(domain, fw.issued, addrs), fw.signature); } catch { ok = null; }
  if (ok === true) return { status: "valid", addresses: addrs };
  return { status: ok === false ? "invalid" : "unverifiable", addresses: [] };
}

/**
 * The whole decision of spec 6 and 6.2 for one quote, from proofs already in hand (no fetching, no cache, no
 * history): the reference the shared vectors (docs/payout-proof-vectors.json) are checked against.
 *   dns      TXT record texts found for the host and its parents ([] = a clean answer with no record)
 *   file     the parsed /.well-known/x402-payto.json, or null
 *   verify   async (address, message, signature) => true | false | null
 * Returns { outcome, level?, signature?, forwarded_list, history: "none" }.
 */
export async function decide({ host, dns = [], file = null, payTo, network = null, verify = null, dnssec = null }) {
  const h = norm(host);
  const check = async (address, msg, sig) => {
    if (!sig) return "none";
    if (!verify) return "unverifiable";
    try {
      const ok = await verify(address, msg, sig);
      return ok === true ? "valid" : ok === false ? "invalid" : "unverifiable";
    } catch { return "unverifiable"; }
  };
  let malformed = false;
  let dnsBroken = false;
  const dnsProofs = [];
  for (const text of dns) {
    const r = parseRecord(text, h);
    if (!r) continue;
    if (r.malformed) { malformed = dnsBroken = true; continue; }
    dnsProofs.push({ ...r, source: "dns" });
  }
  const fileOk = file && typeof file === "object" && norm(file.domain) === h;
  if (file && !fileOk) malformed = true;
  const fileProofs = [];
  if (fileOk) {
    for (const e of (Array.isArray(file.payTo) ? file.payTo : []).slice(0, 20)) {
      const entry = typeof e === "string" ? { address: e } : e || {};
      // A CAIP-2 network scopes the entry like c= (spec 3.2); a namespace that disagrees with it is malformed.
      let scope = null;
      let ns = entry.namespace;
      if (typeof entry.network === "string" && entry.network.includes(":")) {
        const m = CAIP2.exec(entry.network);
        if (!m || (ns !== undefined && ns !== null && ns !== m[1])) { malformed = true; continue; }
        scope = entry.network;
        ns = ns ?? m[1];
      }
      if (badAddress(entry.address, ns)) { malformed = true; continue; }
      fileProofs.push({ domain: h, address: entry.address, issued: entry.issued || null, signature: entry.signature || null,
        family: familyOf(entry.address, ns), network: scope, source: "site" });
    }
  }
  // DNS decides when it exists (spec 6, step 1); file entries then don't count for any family.
  // A broken record isn't "no record": the seller uses DNS, so the file can't stand in for it. Whoever takes over
  // the web server can write that file.
  const own = dnsProofs.length ? dnsProofs : dnsBroken ? [] : fileProofs;
  for (const p of own) {
    p.signatureStatus = p.issued ? await check(p.address, message(p.domain, p.address, p.issued, p.network), p.signature)
      : p.signature ? "unverifiable" : "none";
    p.level = p.signatureStatus === "valid" ? `${p.source}_signed` : p.source;
  }
  // The forwarded list counts only under a signature from a wallet the domain proves at its deciding level.
  const { status: forwardedList, addresses: forwarded } =
    await checkForwarded(h, fileOk ? file.forwarded : null, own.map((p) => p.address), verify);
  const H = { forwarded_list: forwardedList, history: "none", ...(dnssec ? { dnssec } : {}) };
  // Only proofs that count for this quote's network (spec 3.1 c=, 6.2): a scoped proof is as if not published elsewhere.
  const mine = own.find((p) => sameAddress(p.address, payTo) && appliesTo(p, network));
  if (mine) return { outcome: "verified", level: mine.level, signature: mine.signatureStatus, ...H };
  if (forwarded.some((a) => sameAddress(a, payTo))) return { outcome: "forwarded", ...H };
  const fam = quoteFamily(payTo, network);
  const inFamily = own.filter((p) => appliesTo(p, network) && (fam === null || p.family === null || p.family === fam));
  if (!inFamily.length) {
    const uncovered = uncoveredBy(own, payTo, network);
    return { outcome: malformed && !own.length ? "malformed" : "absent", ...(uncovered ? { uncovered } : {}), ...H };
  }
  return { outcome: "mismatch", ...H };
}

/**
 * Per-process cache of live DNS proofs.
 *   fetch   fetch implementation
 *   doh     DNS-over-HTTPS JSON endpoint (Cloudflare and Google style ?name=&type=TXT)
 *   verify  optional async (address, message, signature) => true | false | null. true makes the level
 *           "dns_signed"; anything else leaves it "dns" (a smart-contract wallet can't be checked
 *           without a chain call, so a signature that doesn't recover is never treated as a mismatch).
 */
export class ProofCache {
  constructor({ fetch: f = globalThis.fetch, doh = DOH, verify = null, now = () => Date.now() } = {}) {
    this.fetch = (...args) => f(...args); // unbound: Workers reject fetch called as a method
    this.doh = doh; this.verify = verify; this.now = now;
    this.entries = new Map(); // host -> { proofs: Map(address -> level), until, fetchedAt }
  }

  async query(name) {
    const res = await this.fetch(`${this.doh}?name=${encodeURIComponent(`_x402-payto.${name}`)}&type=TXT`,
      { headers: { accept: "application/dns-json" } });
    if (!res.ok) throw new Error(`DNS-over-HTTPS returned HTTP ${res.status}`);
    const j = await res.json();
    if (j.Status !== 0 && j.Status !== 3) throw new Error(`DNS lookup failed (status ${j.Status})`);
    // NXDOMAIN reached through a CNAME means the chain points at a name that doesn't exist (a typo or a
    // deleted zone): the seller set up DNS, so that's unchecked and worth reporting, never absent (spec 3.1).
    if (j.Status === 3 && (j.Answer || []).some((a) => a.type === 5)) {
      throw new Error("the _x402-payto CNAME points at a name that doesn't exist");
    }
    // A CNAME at _x402-payto (spec 3.1) arrives as the chain: CNAME answers, then the TXT records at its end.
    // Keep the TXT records wherever they sit, and cache no longer than the shortest link.
    const answers = (j.Answer || []).filter((a) => a.type === 16);
    const ttl = Math.min(...(j.Answer || []).map((a) => a.TTL), ...(j.Authority || []).map((a) => a.TTL), MAX_SECONDS);
    const parsed = answers.map((a) => parseRecord(joinTxt(a.data), name)).filter(Boolean);
    return { records: parsed.filter((r) => !r.malformed), malformed: parsed.some((r) => r.malformed), ttl,
      dnssec: dnssecOf(j.AD) };
  }

  async load(host) {
    const proofs = new Map(); // address -> best level, across networks (the host's proven set, for forwarded lists)
    const list = []; // every proof: { key, level, signature, issued, family, network } (spec 6.2: status rides with it)
    const dnssec = [];
    let ttl = MAX_SECONDS;
    let malformed = false;
    for (const name of dnsNames(host)) {
      const r = await this.query(name);
      ttl = Math.min(ttl, r.ttl);
      malformed = malformed || r.malformed;
      dnssec.push(r.dnssec);
      for (const rec of r.records) {
        let signature = rec.signature ? "unverifiable" : "none";
        if (rec.signature && rec.issued && this.verify) {
          try {
            const ok = await this.verify(rec.address, message(rec.domain, rec.address, rec.issued, rec.network), rec.signature,
              { network: rec.network });
            // false only when the verifier is sure (it can check contract wallets); null means "can't tell here".
            if (ok === true) signature = "valid";
            else if (ok === false) signature = "invalid";
          } catch { /* unverifiable here; still a DNS proof */ }
        }
        const key = walletKey(rec.address);
        const level = signature === "valid" ? "dns_signed" : "dns";
        if (proofs.get(key) !== "dns_signed") proofs.set(key, level);
        list.push({ key, level, signature, issued: rec.issued, family: rec.family ?? null, network: rec.network ?? null });
      }
    }
    // The strongest proof first, so a lookup finds a signed one before an unsigned one for the same address.
    list.sort((a, b) => (a.level === "dns_signed" ? 0 : 1) - (b.level === "dns_signed" ? 0 : 1));
    const now = this.now();
    const entry = { proofs, list, dnssec: combineDnssec(dnssec), malformed, fetchedAt: now,
      until: now + Math.max(MIN_SECONDS, Math.min(ttl, MAX_SECONDS)) * 1000 };
    this.entries.set(norm(host), entry);
    return entry;
  }

  /**
   * The host's forwarded list (spec 3.2), read from /.well-known/x402-payto.json only when a quote would otherwise
   * be a mismatch, and cached with the DNS entry. The signer must be one of the host's DNS-proven addresses (DNS
   * decides here: this cache only runs when DNS proofs exist). No redirects, at most 64 KB.
   */
  async forwardedFor(host, entry) {
    if (entry.forwarded !== undefined) return entry.forwarded;
    entry.forwarded = null;
    const res = await this.fetch(`https://${norm(host)}/.well-known/x402-payto.json`,
      { redirect: "manual", headers: { accept: "application/json" } });
    if (res.status !== 200) return null;
    const text = await res.text();
    if (text.length > 65536) return null;
    let file;
    try { file = JSON.parse(text); } catch { return null; }
    if (!file || typeof file !== "object" || norm(file.domain) !== norm(host)) return null;
    entry.forwarded = await checkForwarded(norm(host), file.forwarded, [...entry.proofs.keys()], this.verify);
    return entry.forwarded;
  }

  /**
   * Is payTo in the seller's live DNS proofs? `outcome` uses the spec's names (section 6.2); `status` is the
   * older field, kept for compatibility.
   *   outcome "absent"     status "none"      no DNS proof (absence proves nothing), or shared hosting. With
   *                                           `uncovered` ("network" | "family") when there are proofs, but for others
   *   outcome "malformed"  status "none"      an x402payto1 record exists but can't be used; decide as if absent
   *   outcome "verified"   status "match"     it's proven: { level, signature, issued }
   *   outcome "mismatch"   status "mismatch"  proofs exist and this address isn't in them: { proven, rechecked }
   *   outcome "forwarded"  status "none"      not the host's own, but in its signed forwarded list (a relay)
   *   outcome "unchecked"  status "error"     DNS couldn't be read; decide on other evidence
   * signature: "valid" | "invalid" | "unverifiable" | "none" (a contract wallet without a chain check is
   * "unverifiable", never "invalid").
   * fresh: true skips the cache (still rate-limited per domain).
   */
  async check(host, payTo, { fresh = false, network = null } = {}) {
    // Every result reports the verifier's history mode (spec 6.2): this cache keeps no record of a domain's
    // earlier addresses, so "none". The board, which does, reports "monitor".
    const H0 = { history: "none" };
    if (!payTo || !dnsNames(host).length) return { status: "none", outcome: "absent", ...H0 };
    // dnssec (spec 6.2): whether the DNS answers this result rests on were validated. Changes no outcome.
    const H = (e) => ({ ...H0, dnssec: e.dnssec || "unknown" });
    const none = (e) => ({ status: "none", outcome: e.malformed ? "malformed" : "absent", ...H(e) });
    // Only proofs that count for the quote's network (c=, spec 3.1) and, toward a mismatch, its chain family
    // (spec 6.2); untagged non-EVM proofs and quotes of unknown family count everywhere, as before the rule.
    const applicable = (e) => e.list.filter((p) => appliesTo(p, network));
    const mine = (e) => applicable(e).find((p) => p.key === walletKey(payTo));
    const match = (e, p) => ({ status: "match", outcome: "verified", level: p.level, signature: p.signature,
      issued: p.issued, ...(p.network ? { network: p.network } : {}), ...H(e) });
    const fam = quoteFamily(payTo, network);
    const inFamily = (e) => applicable(e).some((p) => fam === null || p.family === null || p.family === fam);
    const elsewhere = (e) => {
      const uncovered = uncoveredBy(e.list.map((p) => ({ ...p, address: p.key })), payTo, network);
      return { status: "none", outcome: "absent", other_families: true, uncovered,
        reason: uncoveredReason(uncovered, network, coveredNetworks(e.list)), ...H(e) };
    };
    const key = norm(host);
    try {
      let entry = this.entries.get(key);
      const canRefetch = !entry || this.now() - entry.fetchedAt >= RECHECK_SECONDS * 1000;
      let rechecked = false;
      if (!entry || this.now() >= entry.until || (fresh && canRefetch)) {
        entry = await this.load(host);
        rechecked = true;
      }
      if (!entry.list.length) return none(entry);
      let p = mine(entry);
      if (p) return match(entry, p);
      if (!inFamily(entry)) return elsewhere(entry);
      if (!rechecked && canRefetch) {
        entry = await this.load(host); // the only path that pays for a live lookup
        rechecked = true;
        if ((p = mine(entry))) return match(entry, p);
        if (!entry.list.length) return none(entry);
        if (!inFamily(entry)) return elsewhere(entry);
      }
      // Before calling it a mismatch: is it in the host's signed forwarded list (a relay paying a publisher)?
      const fw = await this.forwardedFor(host, entry).catch(() => null);
      if (fw?.addresses.some((a) => sameAddress(a, payTo))) {
        return { status: "none", outcome: "forwarded", forwarded_list: fw.status, ...H(entry) };
      }
      return { status: "mismatch", outcome: "mismatch", proven: [...new Set(applicable(entry).map((q) => q.key))], rechecked,
        ...(fw ? { forwarded_list: fw.status } : {}), ...H(entry) };
    } catch (e) {
      return { status: "error", outcome: "unchecked", error: String(e.message || e), ...H0 };
    }
  }
}

/** The networks scoped proofs name, for telling a person where the seller's proof does count. */
export const coveredNetworks = (proofs) => [...new Set(proofs.map((p) => p.network).filter(Boolean))];

/** What `uncovered` means for this payment, in a sentence. `covers` are the networks the seller's proofs name. */
export function uncoveredReason(kind, network, covers = []) {
  if (kind === "family") return "The seller has a payout proof, but not for this kind of chain, so it says nothing about this address.";
  const where = covers.length ? covers.join(", ") : "another network";
  return network
    ? `The seller's payout proof covers ${where}, and this payment is on ${networkId(network)}. A hijacked server can switch networks to get around a proof, so pay on a network it covers, or ask the seller to add a record for this one.`
    : `The seller's payout proof covers ${where}, and the 402's network wasn't given. Check again with it.`;
}

const UNCOVERED = /^The seller('s payout proof covers | has a payout proof, but not for this kind of chain)/;
const PROOF_REASON = "The address you're about to pay isn't in the payout proof this seller published.";
const HELD = "The seller's DNS proof lists this address, but it's new: payout addresses count only after a 72-hour hold " +
  "(a domain takeover looks exactly like a wallet change at first). If the seller changed wallets on purpose, it clears by itself.";

/** What `proof_gone_since` means for this payment, in a sentence. */
export const goneReason = (since) => `${GONE} until ${String(since).slice(0, 10)}, and the board found no working one there since. ` +
  "This address isn't one it listed. The seller may have taken it down, or someone else may have. Check with the seller before paying.";
const GONE = "The seller had a payout proof in its DNS";

/** The board's seller data with one more proof (kept for callers that rebuild a verdict). */
export const withProof = (seller, proof) =>
  seller ? { ...seller, payout: { ...(seller.payout || {}), proofs: [...(seller.payout?.proofs || []), proof] } } : seller;

/** The spec-named fields of a live check, for the result (spec 6.2). */
const liveFields = (live) => ({
  dns_outcome: live.outcome || null,
  ...(live.history ? { dns_history: live.history } : {}),
  ...(live.dnssec ? { dns_dnssec: live.dnssec } : {}),
  ...(live.signature ? { dns_signature: live.signature } : {}),
  ...(live.issued ? { dns_issued: live.issued } : {}),
});

/**
 * Combine a verdict built from the board's data (refreshed every few hours) with a live DNS check.
 *   - The live proof lists the address, but the board's record of this seller doesn't (yet), or holds it as new:
 *     the address is bound to the domain but inside the hold for new payout addresses (spec 6.2 and section 7).
 *     It reads verified with held (pay_to.on_hold, not contradicts_seller_proof), and the hold is what stops
 *     the payment: "avoid". A seller who lists the new address first and waits out the hold never gets here.
 *   - The board saw nothing wrong, but the live DNS proof doesn't list the address: "avoid".
 * The third argument is accepted and ignored (older callers passed a verdict rebuilder).
 */
export function reconcile(result, live) {
  if (!result || !result.pay_to || !live) return result;
  const out = { ...result, reasons: [...(result.reasons || [])], pay_to: { ...result.pay_to }, dns_live: live.status,
    ...liveFields(live) };
  // The answer no longer carries the held list (no addresses in answers); the verdict marks the quoted one.
  const held = result.pay_to.on_hold === true;
  // A record that was gone and is back answers for itself. If the board never saw it list this wallet, it's a new one.
  const gone = !!result.pay_to.proof_gone_since;
  if (gone && (live.status === "match" || live.status === "mismatch")) {
    delete out.pay_to.proof_gone_since;
    out.reasons = out.reasons.filter((r) => !r.startsWith(GONE));
  }
  if (live.status === "match" && (result.pay_to.contradicts_seller_proof || held || gone)) {
    out.pay_to.contradicts_seller_proof = false;
    out.pay_to.proven_by_seller = live.level;
    out.pay_to.on_hold = true;
    out.reasons = out.reasons.filter((r) => r !== PROOF_REASON && !r.startsWith("The seller's payout proof lists this address, but it's new"));
    if (!out.reasons.includes(HELD)) out.reasons.push(HELD);
    out.verdict = "avoid";
    return out;
  }
  if (live.status === "match" && out.pay_to.uncovered) {
    delete out.pay_to.uncovered;
    out.reasons = out.reasons.filter((r) => !UNCOVERED.test(r));
  }
  if (live.uncovered) {
    out.pay_to.uncovered = live.uncovered;
    out.reasons = [...out.reasons.filter((r) => !UNCOVERED.test(r)), live.reason];
    if (live.uncovered === "network" && out.verdict === "ok") out.verdict = "caution";
  }
  if (live.status === "match" && !out.pay_to.proven_by_seller) out.pay_to.proven_by_seller = live.level;
  if (live.status === "mismatch") {
    out.pay_to.contradicts_seller_proof = true;
    if (!out.reasons.includes(PROOF_REASON)) out.reasons.push(PROOF_REASON);
    out.verdict = "avoid";
  }
  return out;
}
