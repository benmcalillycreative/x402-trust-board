// One-click payout proofs through Domain Connect (synchronous flow).
//
//   GET /v1/domain-connect?domain=api.example.com&address=0x…[&issued=YYYY-MM-DD&signature=0x…][&network=solana:…]
//
// Finds the domain's DNS provider (TXT _domainconnect.<zone>, then its settings), checks the provider supports
// Settle Watch's template, and returns a signed link to the provider's own page, where the seller sees the exact
// record and approves it. Nothing is written by Settle Watch: the provider writes it after the seller says yes.
//
// Templates (Domain-Connect/Templates#4256, docs/domain-connect/):
//   payoutproof          _x402-payto TXT "v=x402payto1; a=%address%"
//   payoutproof-network  _x402-payto TXT "v=x402payto1; a=%address%; c=%network%"
//   payoutproof-signed   _x402-payto TXT "v=x402payto1; a=%address%; d=%issued%; s=%signature%"
//
// Signing (draft-ietf-dconn-domainconnect): the query string, every parameter but sig and key, RFC 3986 encoded
// and sorted by encoded name, is signed RS256 with DC_SIGNING_KEY (a PKCS#8 PEM Worker secret). The public key is
// published as TXT records at <KEY_HOST>.settlewatch.com ("p=1,a=RS256,d=…"). sig goes last, as Cloudflare asks.

import { DOH, SHARED_SUFFIXES, message, registrable, publicSuffix } from "./proofs.js";

export const PROVIDER_ID = "settlewatch.com";
export const KEY_HOST = "_dck1";
const EVM = /^0x[0-9a-fA-F]{40}$/;
const ACCOUNT = /^[-.%a-zA-Z0-9]{20,128}$/;
const CAIP2 = /^[-a-z0-9]{3,8}:[-_a-zA-Z0-9]{1,32}$/;
const DATE = /^\d{4}-\d{2}-\d{2}$/;
const SIG = /^0x[0-9a-fA-F]{130,1000}$/;
const DOMAIN = /^[a-z0-9-]+(\.[a-z0-9-]+)+$/;
// What a _domainconnect record may point at: a host name, optionally with a path (no scheme, port or query).
const API_ROOT = /^[a-z0-9-]+(\.[a-z0-9-]+)+(\/[-._~a-z0-9/]*)?$/i;

/** RFC 3986 percent-encoding (encodeURIComponent leaves !'()* alone). */
export const rfc3986 = (s) => encodeURIComponent(String(s)).replace(/[!'()*]/g, (c) => "%" + c.charCodeAt(0).toString(16).toUpperCase());

/** The string that is signed: name=value pairs, encoded, sorted by encoded name, joined with &. */
export function canonicalQuery(params) {
  return Object.entries(params)
    .map(([k, v]) => [rfc3986(k), rfc3986(v)])
    .sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0))
    .map(([k, v]) => `${k}=${v}`)
    .join("&");
}

const b64 = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf)));

export async function importSigningKey(pem) {
  const body = String(pem).replace(/-----[^-]+-----/g, "").replace(/\s+/g, "");
  const der = Uint8Array.from(atob(body), (c) => c.charCodeAt(0));
  return crypto.subtle.importKey("pkcs8", der, { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["sign"]);
}

export async function signQuery(key, query) {
  return b64(await crypto.subtle.sign("RSASSA-PKCS1-v1_5", key, new TextEncoder().encode(query)));
}

/** Which template and variables a request needs, or { error }. */
export function planFor({ domain, address, network, issued, signature }) {
  const host = String(domain || "").trim().toLowerCase().replace(/^https?:\/\//, "").replace(/[/?#:].*$/, "").replace(/\.$/, "");
  const addr = String(address || "").trim();
  if (!DOMAIN.test(host) || host.length > 253) return { error: "Enter a domain like api.example.com." };
  if (SHARED_SUFFIXES.some((s) => host === s || host.endsWith("." + s)) || publicSuffix(host).private) {
    return { error: "This domain is on shared hosting, so a DNS record can't prove it's yours. Use the file instead." };
  }
  const zone = registrable(host);
  if (!zone) return { error: "Enter a domain like api.example.com." };
  const sub = host === zone ? "" : host.slice(0, -(zone.length + 1));
  if (signature) {
    if (!EVM.test(addr)) return { error: "Signed records are for 0x… addresses." };
    if (!DATE.test(String(issued || ""))) return { error: "issued should be the date you signed, YYYY-MM-DD." };
    if (!SIG.test(String(signature))) return { error: "signature should be the 0x… signature from your wallet." };
    return { host, zone, sub, service: "payoutproof-signed",
      properties: { address: addr, issued: String(issued), signature: String(signature) },
      record: `v=x402payto1; a=${addr}; d=${issued}; s=${signature}` };
  }
  if (network) {
    if (!CAIP2.test(String(network))) return { error: "network should be a CAIP-2 chain id, like solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp." };
    if (!EVM.test(addr) && !ACCOUNT.test(addr)) return { error: "Enter the address your 402 asks to be paid at." };
    return { host, zone, sub, service: "payoutproof-network", properties: { address: addr, network: String(network) },
      record: `v=x402payto1; a=${addr}; c=${network}` };
  }
  if (!EVM.test(addr)) return { error: "For an address that isn't 0x…, pass its network (a CAIP-2 chain id)." };
  return { host, zone, sub, service: "payoutproof", properties: { address: addr }, record: `v=x402payto1; a=${addr}` };
}

async function getJson(f, url, accept = "application/json", ms = 5000) {
  const res = await f(url, { headers: { accept }, signal: AbortSignal.timeout(ms) });
  if (!res.ok) return { status: res.status, body: null };
  let body = null;
  try { body = JSON.parse(await res.text()); } catch {}
  return { status: res.status, body };
}

/** The zone's Domain Connect settings, or null when its DNS provider doesn't offer the synchronous flow. */
export async function discover(f, zone, doh = DOH) {
  // DoH JSON needs its own media type: cloudflare-dns.com refuses plain application/json.
  const { body } = await getJson(f, `${doh}?name=${encodeURIComponent("_domainconnect." + zone)}&type=TXT`, "application/dns-json");
  const txt = (body?.Answer || []).filter((a) => a.type === 16).map((a) => String(a.data).replace(/^"|"$/g, "").replace(/"\s*"/g, ""))[0];
  if (!txt || !API_ROOT.test(txt)) return null;
  const { body: s } = await getJson(f, `https://${txt.replace(/\/+$/, "")}/v2/${zone}/settings`);
  if (!s || typeof s.urlSyncUX !== "string" || typeof s.urlAPI !== "string") return null;
  if (!/^https:\/\//.test(s.urlSyncUX) || !/^https:\/\//.test(s.urlAPI)) return null;
  return { name: String(s.providerDisplayName || s.providerName || "your DNS provider").slice(0, 80),
    urlSyncUX: s.urlSyncUX.replace(/\/+$/, ""), urlAPI: s.urlAPI.replace(/\/+$/, "") };
}

/** Everything the verify page needs to offer (or not offer) a one-click button. */
export async function oneClick({ domain, address, network = null, issued = null, signature = null, keyPem = "",
                                  verify = null, fetch: f = (...a) => fetch(...a), doh = DOH }) {
  const p = planFor({ domain, address, network, issued, signature });
  if (p.error) return { supported: false, reason: "invalid", error: p.error };
  const base = { domain: p.host, record: { name: `_x402-payto.${p.host}`, value: p.record }, template: p.service };
  let signatureChecked = null;
  if (p.service === "payoutproof-signed" && verify) {
    try { signatureChecked = (await verify(p.properties.address, message(p.host, p.properties.address, p.properties.issued), p.properties.signature)) === true; }
    catch { signatureChecked = false; }
    base.signature_checked = signatureChecked;
  }
  if (!keyPem) return { ...base, supported: false, reason: "not_configured" };
  let provider;
  try { provider = await discover(f, p.zone, doh); } catch { provider = null; }
  if (!provider) return { ...base, supported: false, reason: "provider_unsupported" };
  let supported = false;
  try {
    const r = await f(`${provider.urlAPI}/v2/domainTemplates/providers/${PROVIDER_ID}/services/${p.service}`,
      { signal: AbortSignal.timeout(5000) });
    supported = r.status >= 200 && r.status < 300;
  } catch {}
  if (!supported) return { ...base, supported: false, reason: "template_not_supported", provider: provider.name };
  const params = { domain: p.zone, ...(p.sub ? { host: p.sub } : {}), ...p.properties };
  const query = canonicalQuery(params);
  const sig = await signQuery(await importSigningKey(keyPem), query);
  const url = `${provider.urlSyncUX}/v2/domainTemplates/providers/${PROVIDER_ID}/services/${p.service}/apply?` +
    `${query}&key=${KEY_HOST}&sig=${rfc3986(sig)}`;
  return { ...base, supported: true, provider: provider.name, url };
}
