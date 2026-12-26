// "Check my proof now" for the verify page: reads a seller's payout proof live, right after they publish it,
// and says in plain words whether it works and what to fix. Same decision as every client (proofs.js decide),
// read fresh: no cache, so a record published a minute ago shows up.

import { DOH, dnsNames, joinTxt, decide, combineDnssec, networkId } from "./proofs.js";

const DOMAIN = /^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$/;
const ADDRESS = /^(0x[0-9a-fA-F]{40}|[-.%a-zA-Z0-9]{20,128})$/;
const NETWORK = /^[-a-z0-9]{3,8}:[-_a-zA-Z0-9]{1,32}$/;
const FILE_LIMIT = 65536;
const TIMEOUT_MS = 5000;

const withTimeout = (p, ms) => Promise.race([p, new Promise((_, no) => setTimeout(() => no(new Error("timed out")), ms))]);

async function readDns(f, doh, names) {
  const texts = [];
  const dnssec = [];
  let error = null;
  for (const name of names) {
    try {
      const res = await withTimeout(f(`${doh}?name=${encodeURIComponent(`_x402-payto.${name}`)}&type=TXT`,
        { headers: { accept: "application/dns-json" } }), TIMEOUT_MS);
      if (!res.ok) throw new Error(`DNS-over-HTTPS returned HTTP ${res.status}`);
      const j = await res.json();
      if (j.Status !== 0 && j.Status !== 3) throw new Error(`DNS lookup failed (status ${j.Status})`);
      dnssec.push(j.AD === true ? "validated" : j.AD === false ? "insecure" : "unknown");
      for (const a of j.Answer || []) if (a.type === 16) texts.push(joinTxt(a.data));
    } catch (e) {
      error = String(e.message || e);
    }
  }
  return { texts, error, dnssec: combineDnssec(dnssec) };
}

async function readFile(f, host) {
  try {
    const res = await withTimeout(f(`https://${host}/.well-known/x402-payto.json`,
      { redirect: "manual", headers: { accept: "application/json" } }), TIMEOUT_MS);
    if (res.status >= 300 && res.status < 400) return { file: null, status: "redirect" };
    if (res.status === 404) return { file: null, status: "none" };
    if (res.status !== 200) return { file: null, status: `http_${res.status}` };
    const text = await res.text();
    if (text.length > FILE_LIMIT) return { file: null, status: "too_big" };
    try { return { file: JSON.parse(text), status: "found" }; } catch { return { file: null, status: "not_json" }; }
  } catch (e) {
    return { file: null, status: "unreachable", error: String(e.message || e) };
  }
}

function advice(r, { shared, fileStatus, dnsCount, dnsError }) {
  const later = "The board picks it up within a day, and then your badge reads \"payout verified\". Agents that check " +
    "DNS live see it now. A new address waits out a 72-hour hold before payment checks treat it as proven.";
  switch (r.outcome) {
    case "verified":
      if (r.signature === "valid") return `It works: your ${r.level === "dns_signed" ? "DNS record" : "file"} lists this address and the wallet's signature checks out. ${later}`;
      if (r.signature === "invalid") return "Found it, but the signature doesn't match. Sign the exact message again, with the same domain, address and date, and replace the signature.";
      if (r.signature === "unverifiable") return `Found it. The signature couldn't be checked here (common for smart wallets); the board checks those on Base, and the proof counts either way. ${later}`;
      return `Found it, but it isn't signed. It counts as a proof, and signing it with the wallet makes it the strongest kind. ` +
        (r.level === "dns" ? later.replace("payout verified", "payout in DNS") + " Once it's signed, the badge reads \"payout verified\"."
          : later.replace(/, and then your badge reads "payout verified"/, ""));
    case "forwarded":
      return "This address is in your signed forwarded list, so it counts.";
    case "mismatch":
      return "Your domain publishes a proof, but not for this address. Add this address to it, or check you typed the address your 402 asks to be paid at.";
    case "malformed":
      return "Something is published, but it can't be read. Copy the record or file again exactly as the page shows it.";
    default:
      if (shared) return fileStatus === "found" ? "The file is there but doesn't name this domain. Check the domain in the file matches exactly." :
        "Nothing found yet. This host is on shared hosting, so use the file option: it must be at /.well-known/x402-payto.json on this exact host.";
      if (dnsError && !dnsCount) return "Couldn't read DNS just now. Try again in a minute.";
      return dnsCount ? "A record is there, but not one this can read for this domain." :
        "Nothing found yet. DNS changes can take a few minutes to appear; try again shortly. For the file, check it's at /.well-known/x402-payto.json on this exact host.";
  }
}

/** Check a domain's payout proof for one address, live. Returns a plain answer for the verify page. */
export async function proofTest({ domain, address, network = null, verify = null, fetch: f = (...a) => fetch(...a), doh = DOH }) {
  const host = String(domain || "").trim().toLowerCase().replace(/^https?:\/\//, "").replace(/[/?#].*$/, "").replace(/\.$/, "");
  const addr = String(address || "").trim();
  if (!DOMAIN.test(host) || host.length > 253 || /^[0-9.]+$/.test(host)) return { error: "Enter a domain like api.example.com." };
  if (!ADDRESS.test(addr)) return { error: "Enter the address your 402 asks to be paid at." };
  const named = networkId(network);
  const net = named && NETWORK.test(named) ? named : null;
  const names = dnsNames(host);
  const [{ texts, error: dnsError, dnssec }, { file, status: fileStatus }] = await Promise.all([readDns(f, doh, names), readFile(f, host)]);
  const r = await decide({ host, dns: texts, file, payTo: addr, network: net, verify, dnssec: names.length ? dnssec : null });
  const shared = names.length === 0;
  return {
    domain: host, address: addr, outcome: r.outcome, level: r.level || null, signature: r.signature || null,
    ...(r.dnssec ? { dnssec: r.dnssec } : {}),
    checked: { dns_names: names.map((n) => `_x402-payto.${n}`), dns_records: texts.length, ...(dnsError ? { dns_error: dnsError } : {}),
      file: fileStatus, shared_hosting: shared },
    message: advice(r, { shared, fileStatus, dnsCount: texts.length, dnsError }),
  };
}
