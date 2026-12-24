// Which site did the agent actually ask?
//
// A 402 names the site it's for (resource.url), but the seller's server writes that. Whoever swaps the wallet on
// a hijacked server can also write another site's name there, and a check of that other site finds nothing wrong.
// So the guard goes by the address the request was sent to.
//
// The x402 client doesn't hand that address to a before-payment hook. Node does: it announces every HTTP response
// on its diagnostics channels, for fetch and for node:http (axios, node-fetch, got). The guard listens there and
// matches each 402 to the payment being made, so there's nothing to set up. Nothing is changed or sent.
// Where Node's channels don't exist (Cloudflare Workers, Deno, Bun, browsers), wrap fetch with watchFetch().
//
// A redirect is followed back to where it started: a hijacked server that sends the agent on to another site is
// still the site the agent asked.
import { parseTarget } from "./verdict.js";

const KEEP_MS = 10 * 60_000;      // a person approving a payment can take minutes
const REDIRECT_MS = 60_000;
const MAX = 500;
const BODY_MAX = 1_000_000;

const sightings = [];             // newest last: { key, urls: [asked, ...redirects, answered], at }
const redirects = new Map();      // where a redirect points -> [{ urls so far, at }]
let watching = false;

const canon = (u) => { try { const x = new URL(u); x.hash = ""; return x.href; } catch { return null; } };
// What's being sold and who gets paid, as both the 402 and the payment hook carry it.
const keyOf = (pr) => JSON.stringify([pr?.resource ?? null, pr?.accepts ?? null]);

function decode(header) {
  try {
    const bytes = Uint8Array.from(atob(header), (c) => c.charCodeAt(0));
    const pr = JSON.parse(new TextDecoder().decode(bytes));
    return pr && typeof pr === "object" ? keyOf(pr) : null;
  } catch { return null; }
}

function remember(key, urls) {
  const at = Date.now();
  sightings.push({ key, urls, at });
  while (sightings.length > MAX || (sightings.length && at - sightings[0].at > KEEP_MS)) sightings.shift();
}

function answered(url, status, header) {
  const here = canon(url);
  if (!here) return;
  const at = Date.now();
  const waiting = (redirects.get(here) || []).filter((r) => at - r.at < REDIRECT_MS);
  const urls = [...(waiting.shift()?.urls || []), here].slice(-21);
  if (waiting.length) redirects.set(here, waiting); else redirects.delete(here);
  if (status === 402) return remember(header("payment-required") ? decode(header("payment-required")) : null, urls);
  if (status >= 300 && status < 400 && header("location")) {
    let to;
    try { to = canon(new URL(header("location"), here).href); } catch { return; }
    if (!to) return;
    redirects.set(to, [...(redirects.get(to) || []), { urls, at }].slice(-MAX));
    if (redirects.size > MAX) redirects.delete(redirects.keys().next().value);
  }
}

// An origin and a request path. The path is glued on, not resolved: new URL("//other.com/x", origin) is other.com.
const join = (origin, path) => (String(path).startsWith("/") ? String(origin).replace(/\/+$/, "") + path : String(path));

// undici hands over raw header pairs: [name, value, name, value], as Buffers or strings.
function rawHeader(headers, name) {
  if (!Array.isArray(headers)) { const v = headers?.[name]; return Array.isArray(v) ? v.join(", ") : v; }
  const found = [];
  for (let i = 0; i + 1 < headers.length; i += 2) {
    if (String(headers[i]).toLowerCase() === name) found.push(...[headers[i + 1]].flat().map(String));
  }
  return found.length ? found.join(", ") : undefined;
}

function listen(dc) {
  if (watching || typeof dc?.subscribe !== "function") return;
  watching = true;
  // A listener that throws would surface as an uncaught exception in the agent, so neither may.
  const safely = (f) => (m) => { try { f(m); } catch { /* the payment is then checked as the seller names it */ } };
  dc.subscribe("undici:request:headers", safely(({ request, response }) => {
    if (response.statusCode < 300) return;
    answered(join(request.origin, request.path), response.statusCode, (n) => rawHeader(response.headers, n));
  }));
  dc.subscribe("http.client.response.finish", safely(({ request, response }) => {
    if (response.statusCode < 300) return;
    const named = String(request.getHeader("host") || "");       // carries the port, but the caller can set it
    const host = named.replace(/:\d+$/, "") === request.host ? named : request.host;
    answered(join(`${request.protocol}//${host}`, request.path), response.statusCode, (n) => {
      const v = response.headers[n];
      return Array.isArray(v) ? v.join(", ") : v;
    });
  }));
}

/** Start listening, where the runtime allows it. Safe to call often. */
export function watch() {
  if (watching) return;
  const name = "node:diagnostics_channel";
  const now = globalThis.process?.getBuiltinModule?.(name);
  if (now) return listen(now);
  if (globalThis.process?.versions?.node) import(/* @vite-ignore */ /* webpackIgnore: true */ name).then(listen, () => {});
}

/**
 * fetch, with the address of every 402 noted for the guard. Needed only where Node's diagnostics channels don't
 * reach: Cloudflare Workers, Deno, Bun, browsers, or a custom transport.
 *
 *   const pay = wrapFetchWithPayment(watchFetch(fetch), client);
 */
export function watchFetch(fetchFn = globalThis.fetch) {
  return async (input, init) => {
    const asked = canon(typeof input === "string" ? input : input?.url ?? String(input));
    const res = await fetchFn(input, init);
    if (res.status === 402) {
      const header = res.headers.get("payment-required");
      const urls = [...new Set([asked, canon(res.url)].filter(Boolean))];
      if (urls.length) remember(header ? decode(header) : await bodyKey(res), urls);
    }
    return res;
  };
}

// x402 v1 puts the quote in the body.
async function bodyKey(res) {
  try {
    const reader = res.clone().body?.getReader();
    if (!reader) return null;
    const parts = [];
    for (let size = 0; ;) {
      const { done, value } = await reader.read();
      if (done) break;
      if ((size += value.length) > BODY_MAX) { reader.cancel().catch(() => {}); return null; }
      parts.push(value);
    }
    return keyOf(JSON.parse(await new Blob(parts).text()));
  } catch { return null; }
}

const hostOf = (u) => parseTarget(u)?.host ?? null;
// A raw IP address (an agent's own proxy, mostly) has no domain to hold a payment to.
const siteOf = (u) => { const h = hostOf(u); return h && !/^[\d.]+$/.test(h) ? h : null; };

/**
 * Where this 402 came from: the chains of addresses that could have sent it, newest first, each starting with the
 * one the agent asked. `certain` is false when a v1 quote (whose body Node doesn't announce) could be from any of
 * several. Null when nothing is known, or when the request went to something that isn't a public site, such as
 * the agent's own proxy on localhost.
 */
export function whoAsked(paymentRequired, offered, requestUrl = null) {
  const real = (list) => list.filter((urls) => siteOf(urls[0])).reverse();
  if (requestUrl && siteOf(requestUrl)) return { certain: true, chains: [[canon(requestUrl)]] };
  const now = Date.now();
  const recent = sightings.filter((s) => now - s.at < KEEP_MS);
  const key = keyOf(paymentRequired);
  const exact = recent.filter((s) => s.key === key);
  if (exact.length) { const chains = real(exact.map((s) => s.urls)); return chains.length ? { certain: true, chains } : null; }
  if (paymentRequired?.x402Version !== 1) return null;
  // v1, heard from Node: only the address is known. The site the seller names has to be one that just sent a 402.
  const loose = recent.filter((s) => s.key === null && now - s.at < REDIRECT_MS);
  const claimed = hostOf(paymentRequired?.resource?.url ?? offered?.resource);
  const same = loose.filter((s) => s.urls.every((u) => hostOf(u) === claimed));
  const chains = real((same.length ? same : loose).map((s) => s.urls));
  return chains.length ? { certain: same.length > 0 || new Set(chains.map((c) => hostOf(c[0]))).size === 1, chains } : null;
}

/**
 * The URL to judge a payment by: the seller's own wording while it names the site that was asked (it can carry the
 * exact endpoint), else the address asked, without its query (that can hold the agent's own search or data).
 */
export function trueUrl(paymentRequired, offered, requestUrl) {
  const claimed = paymentRequired?.resource?.url ?? offered?.resource;
  const asked = whoAsked(paymentRequired, offered, requestUrl);
  const first = asked?.chains[0][0];
  if (!first || hostOf(first) === hostOf(claimed)) return claimed;
  return asked.certain ? parseTarget(first).noQuery : claimed;
}

export const isWatching = () => watching;
