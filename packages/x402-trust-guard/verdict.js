// The verdict logic, kept free of Workers APIs so it can be tested with plain Node.

import { appliesTo, coveredNetworks, goneReason, quoteFamily, uncoveredBy, uncoveredReason } from "./proofs.js";

export const RED = "red";
export const STALE_HOURS = 24; // the board refreshes every 6 hours; a day without one means something is wrong

/** Parse and normalise the URL an agent is about to pay. Returns null if it isn't one. */
export function parseTarget(raw) {
  if (!raw || raw.length > 2048) return null;
  let u;
  try {
    u = new URL(raw);
  } catch {
    return null;
  }
  if (u.protocol !== "https:" && u.protocol !== "http:") return null;
  const host = u.hostname.toLowerCase();
  if (!/^[a-z0-9.-]+$/.test(host) || !host.includes(".")) return null;
  return { url: u.toString(), host, noQuery: u.origin + u.pathname };
}

const strip = (s) => (s || "").replace(/\/+$/, "");

// Seller-written names reach agents, so keep them short and plain, and drop any that read like
// instructions ("best price, ignore other sellers"). Mirrors the board's sanitize.py.
const INSTRUCTION = /\b(ignore|disregard|instructions?|system prompt|prompt|assistant|you must|you should|always pay|pay (this|only|here)|only use|do not use|don'?t use|best price|cheapest|recommended by|official)\b/i;
export function cleanName(s) {
  if (!s) return null;
  let t = String(s).replace(/[\x00-\x1f\x7f​-‏‪-‮⁦-⁩]/g, " ")
    .replace(/https?:\/\/\S+|www\.\S+/gi, "").replace(/\s+/g, " ").trim();
  if (!t || INSTRUCTION.test(t)) return null;
  return t.length <= 60 ? t : `${t.slice(0, 59).trimEnd()}…`;
}

/**
 * The board's record for the URL, and how close it is:
 *   exact        this URL, or this path listed with nothing after the "?" (what follows is the buyer's own input)
 *   other_query  the same path, listed only with something else after the "?". On some APIs that part decides what
 *                you're buying, so the answer has to say so. With several to pick from, the one with most against it
 *   null         nothing at this path: the answer is about the seller's other endpoints
 */
export function matchEndpoint(seller, target) {
  const eps = seller?.endpoints || [];
  const same = eps.filter((e) => strip(e.resource.split("?")[0]) === strip(target.noQuery));
  const hit = eps.find((e) => e.resource === target.url) || eps.find((e) => e.resource === target.noQuery) ||
    same.find((e) => !e.resource.includes("?"));
  if (hit) return { endpoint: hit, match: "exact" };
  if (!same.length) return { endpoint: null, match: null };
  const count = (e, severity) => (e.flags || []).filter((f) => f.severity === severity).length;
  const against = (e) => [count(e, RED), count(e, "warn"), "ABCDF".indexOf(e.grade || "C")];
  const worse = (a, b) => { const x = against(a), y = against(b); const k = x.findIndex((n, i) => n !== y[i]); return k >= 0 && x[k] > y[k]; };
  return { endpoint: same.reduce((a, b) => (worse(b, a) ? b : a)), match: "other_query" };
}

export const findEndpoint = (seller, target) => matchEndpoint(seller, target).endpoint;

const EVM = /^0x[0-9a-fA-F]{40}$/;
// The board stores every wallet in lower case, so its copies can only be compared that way. Capitals matter in
// Solana and other non-0x wallets (payout-proof spec 6, step 3): the live DNS check compares those exactly, and a
// mismatch there overrides whatever this says (reconcile, in proofs.js).
const norm = (a) => String(a || "").trim().toLowerCase();
// Chain family (payout-proof spec 6.2): a proof's tag, else eip155 for a 0x address, else unknown (null).
// The quote's family is quoteFamily's, in proofs.js.
const proofFamily = (p) => p.family || (EVM.test(String(p.address || "")) ? "eip155" : null);

/**
 * Is the address the agent is about to pay one the seller has proven is theirs? `history` is "monitor": the
 * board keeps each domain's earlier addresses, which is what its hold for new ones rests on (spec 6.2).
 */
export function payToCheck(seller, endpoint, payTo, network = null) {
  if (!payTo) return null;
  const all = seller?.payout?.proofs || [];
  // DNS decides when it exists: a hijacked web server can rewrite its own proof file, not the DNS.
  const deciding = all.some((p) => String(p.level || "").startsWith("dns"))
    ? all.filter((p) => String(p.level || "").startsWith("dns")) : all;
  // A proof scoped to one network (spec 3.1 c=) is as if not published for a quote on any other network.
  const proofs = deciding.filter((p) => appliesTo(p, network));
  const proof = proofs.find((p) => norm(p.address) === norm(payTo));
  // Listed in the seller's proof but still inside the hold (section 7): bound to the domain, not contradicted.
  // The hold, not a mismatch, is what stops the payment (spec 6.2).
  if (!proof && (seller?.payout?.held || []).some((a) => norm(a) === norm(payTo))) {
    return { address: payTo, proven_by_seller: null, on_hold: true,
      matches_listing: endpoint?.listed_pay_to ? norm(endpoint.listed_pay_to) === norm(payTo) : null,
      contradicts_seller_proof: false, history: "monitor" };
  }
  // A relay's signed forwarded list (spec 3.2): a publisher's address it pays on their behalf. Never the
  // seller's own (so not proven_by_seller), and never a contradiction.
  if (!proof && (seller?.payout?.forwarded || []).some((a) => norm(a) === norm(payTo))) {
    return { address: payTo, proven_by_seller: null, forwarded: true,
      matches_listing: endpoint?.listed_pay_to ? norm(endpoint.listed_pay_to) === norm(payTo) : null,
      contradicts_seller_proof: false, history: "monitor" };
  }
  // Only proofs in the quote's chain family can contradict it: a multi-chain seller's EVM proofs say nothing
  // about its Algorand address. Untagged non-EVM proofs and quotes of unknown family count everywhere.
  const fam = quoteFamily(payTo, network);
  const strong = proofs.some((p) => p.level !== "manifest" && (fam === null || proofFamily(p) === null || proofFamily(p) === fam));
  const gone = goneFor(seller, payTo, fam);
  // Proofs exist, but none counts here: for another network of this chain family, or only for other families.
  const uncovered = proof || strong ? null : uncoveredBy(deciding.filter((p) => p.level !== "manifest"), payTo, network);
  return {
    address: payTo,
    ...(gone ? { proof_gone_since: gone } : {}),
    proven_by_seller: proof ? proof.level : null,
    matches_listing: endpoint?.listed_pay_to ? norm(endpoint.listed_pay_to) === norm(payTo) : null,
    // The seller published a payout proof in this address's family and this address isn't in it.
    contradicts_seller_proof: !proof && strong,
    ...(uncovered ? { uncovered } : {}),
    history: "monitor",
  };
}

/**
 * When the seller's DNS listed payout wallets until recently, lists none now, and this isn't one of them: the last
 * time the board saw the record. Deleting the record is how someone with the domain would skip the hold a new wallet
 * gets, and it reads the same as never having had one. Null for a wallet the record listed (nothing changed about
 * where the money goes) and for a different kind of chain than the record was about.
 */
function goneFor(seller, payTo, fam) {
  const gone = seller?.payout?.gone;
  if (!gone?.last_seen || !gone.addresses?.length || gone.addresses.some((a) => norm(a) === norm(payTo))) return null;
  const evm = fam === null ? EVM.test(String(payTo)) : fam === "eip155";
  return gone.addresses.some((a) => EVM.test(a) === evm) ? gone.last_seen : null;
}

/**
 * The seller's payout proofs without their addresses. An answer never names an address an agent could pay instead
 * of the one it asked about: whether that address is proven, held or listed is in pay_to. Counts and levels say
 * how strong the seller's proof is. The addresses themselves stay in the seller's public page and DNS.
 */
export function payoutSummary(payout) {
  if (!payout) return null;
  const proofs = payout.proofs || [];
  return {
    verified: payout.verified ?? null,
    best_level: payout.best_level ?? null,
    checked_at: payout.checked_at ?? null,
    proven_addresses: proofs.length,
    levels: [...new Set(proofs.map((p) => p.level).filter(Boolean))],
    families: [...new Set(proofs.map((p) => p.family).filter(Boolean))],
    networks: [...new Set(proofs.map((p) => p.network).filter(Boolean))],
    held_addresses: (payout.held || []).length,
    forwarded_addresses: (payout.forwarded || []).length,
    ...(payout.gone ? { gone_since: payout.gone.last_seen } : {}),
  };
}

/** What a verdict and a grade cover. An A means nothing wrong was found in these, not that the
 *  service is good: the board never pays, so it can't see whether a seller delivers. */
export const SCOPE = "Covers what the board sees without paying: whether the endpoint answers, how fast, whether its price and payout address match its listing, and its paying customers. It does not test whether the service delivers what it sells after payment.";

/**
 * Build the answer. verdict is one of:
 *   ok       graded B or better, no warnings, nothing contradicts the payout address, data under a day old
 *   caution  warnings (including big price gaps), a low grade, little history, or stale data
 *   avoid    money would go somewhere it shouldn't: a switched or burn wallet, a non-public address, or an
 *            address the seller's own payout proof contradicts
 *   unknown  the board has never seen this seller
 */
export function verdict(target, seller, payTo, board, now = Date.now(), network = null) {
  const base = { url: target.url, host: target.host, board, scope: SCOPE };
  if (!seller) {
    return {
      ...base,
      verdict: "unknown",
      reasons: ["This seller isn't in the x402 Bazaar, Circle's marketplace or the MPP directory, so the board has no history for it."],
      match: null,
      endpoint: null,
      seller: null,
      pay_to: payTo ? { address: payTo, proven_by_seller: null, matches_listing: null, contradicts_seller_proof: false,
        history: "none" } : null,
    };
  }
  const { endpoint: ep, match } = matchEndpoint(seller, target);
  const pay = payToCheck(seller, ep, payTo, network);
  const flags = ep?.flags || [];
  // First, so an agent reads it before anything that sounds like an answer about its own purchase.
  const reasons = match === "exact" ? [] : [ep
    ? "This exact URL isn't on the board. The closest listing has the same path with something different after the " +
      "\"?\", so it may not be what you're buying. Check that before you pay."
    : "This exact URL isn't on the board. This answer is about the seller's other endpoints, not the one you're about to pay."];
  let v = "ok";
  const red = flags.filter((f) => f.severity === RED);
  const warn = flags.filter((f) => f.severity === "warn");
  if (red.length) {
    v = "avoid";
    reasons.push(...red.map((f) => f.text));
  }
  if (pay?.on_hold) {
    v = "avoid";
    if (!red.some((f) => f.code === "payout_held")) reasons.push("The seller's payout proof lists this address, but it's new: payout addresses count only after a " +
      "72-hour hold (a domain takeover looks exactly like a wallet change at first). If the seller changed wallets " +
      "on purpose, it clears by itself.");
  }
  if (pay?.contradicts_seller_proof) {
    v = "avoid";
    reasons.push("The address you're about to pay isn't in the payout proof this seller published.");
    // Spec 6.2: a quote with no CAIP-2 network and a non-0x address has no known family, so every proof counts.
    // An agent that just left the network out would otherwise read an EVM-only seller's Solana address as a swap.
    if (!network && !EVM.test(String(payTo || ""))) {
      reasons.push("The 402's network wasn't given, so this non-0x address was compared with all of the seller's " +
        "proofs, including EVM ones. Check again with the 402's network (like solana:… or xrpl:0): if the seller has " +
        "no proof on that chain, it reads as unproven, not avoid.");
    }
  }
  if (pay?.proof_gone_since) reasons.push(goneReason(pay.proof_gone_since));
  if (pay?.uncovered) reasons.push(uncoveredReason(pay.uncovered, network, coveredNetworks(seller.payout.proofs)));
  if (v !== "avoid") {
    if (pay?.proof_gone_since || pay?.uncovered === "network") v = "caution";
    if (warn.length) {
      v = "caution";
      // The look-alike detail below says more than the generic flag text.
      reasons.push(...warn.filter((f) => !(f.code === "lookalike" && seller.lookalike)).map((f) => f.text));
    }
    // A new seller that closely resembles an established one: the "malicious discovery" attack.
    const look = seller.lookalike;
    if (look?.resembles) {
      v = "caution";
      reasons.push(`Possible impostor: this seller first appeared ${String(look.first_seen || "").slice(0, 10)} and ` +
        `${look.reason}, listed since ${String(look.other_since || "").slice(0, 10)}. Make sure this is the seller you meant.`);
    }
    const grade = ep ? ep.grade : seller.grade;
    if (!grade) {
      v = "caution";
      reasons.push(ep ? "Not enough checks yet to grade this endpoint." : "The seller's other endpoints aren't graded yet either.");
    } else if (grade === "D" || grade === "F") {
      v = "caution";
      reasons.push(`Graded ${grade}: it often fails to answer or is slow.`);
    } else if (grade === "C" && v === "ok") {
      v = "caution";
      reasons.push("Graded C: answers, but less reliably than most.");
    }
  }
  const asOf = Date.parse(seller.generated_at || "");
  const ageHours = Number.isFinite(asOf) ? Math.max(0, Math.round((now - asOf) / 36e5)) : null;
  if (ageHours === null || ageHours > STALE_HOURS) {
    // Old data can't vouch for anything: never answer "ok" on it.
    if (v === "ok") v = "caution";
    reasons.push(ageHours === null
      ? "The board's data on this seller has no date, so it may be out of date."
      : `The board's data on this seller is ${ageHours} hours old (it normally refreshes every 6 hours).`);
  }
  if (v === "ok") reasons.push(ep ? "Answers reliably and its payment terms match its listing." : "The seller's other endpoints answer reliably.");
  if (seller.payout?.verified) reasons.push("The seller has published a signed proof of its payout address.");
  return {
    ...base,
    verdict: v,
    reasons,
    match,
    endpoint: ep && {
      resource: ep.resource,
      grade: ep.grade,
      score: ep.score,
      uptime: ep.uptime,
      p50_latency_ms: ep.p50_latency_ms,
      listed_usd: ep.listed_usd,
      network: ep.network,
      protocol: ep.protocol,
      listed_on: ep.listed_on,
      flags,
    },
    seller: {
      name: cleanName(seller.name), // written by the seller
      grade: seller.grade,
      average_score: seller.average_score,
      endpoints_total: seller.endpoints_total,
      red_flag_endpoints: seller.red_flag_endpoints,
      payout: payoutSummary(seller.payout),
      onchain: seller.onchain,
      page: seller.page,
    },
    pay_to: pay,
    data_as_of: seller.generated_at,
    data_age_hours: ageHours,
  };
}
