// Aggregate usage counters in KV (st:<YYYY-MM-DD>): how often Settle Watch is actually paid for and used.
// Private: GET /v1/stats needs ALERTS_TOKEN, and the board keeps the numbers off the published site.
// Payer addresses are public on-chain anyway; they're shortened in the output.

const DAY = 86400;
// Plain ASCII: some browsers show a JSON file's "…" as "â€¦".
const short = (a) => (a && a.length > 12 ? `${a.slice(0, 6)}...${a.slice(-4)}` : a || "?");
const usd = (price) => parseFloat(String(price || "0").replace("$", "")) || 0;

export async function countPaid(env, kind, settled, price) {
  if (!env.SIGNUPS) return;
  const key = `st:${new Date().toISOString().slice(0, 10)}`;
  const rec = JSON.parse((await env.SIGNUPS.get(key)) || "{}");
  rec[kind] = (rec[kind] || 0) + 1;
  rec[`${kind}_usd`] = Math.round(((rec[`${kind}_usd`] || 0) + usd(price)) * 1e6) / 1e6;
  const payer = String(settled?.payer || "").toLowerCase();
  if (payer) {
    rec.payers = rec.payers || {};
    rec.payers[payer] = (rec.payers[payer] || 0) + 1;
  }
  await env.SIGNUPS.put(key, JSON.stringify(rec), { expirationTtl: 400 * DAY });
}

// Free MCP use, kept apart from paid counts (fr:<YYYY-MM-DD>) so a lost update here never touches money.
// callers counts first calls of the day per network address; addresses themselves aren't stored.
export async function countFree(env, tool, firstToday, partner = null) {
  if (!env.SIGNUPS) return;
  const key = `fr:${new Date().toISOString().slice(0, 10)}`;
  const rec = JSON.parse((await env.SIGNUPS.get(key)) || "{}");
  if (partner) {
    rec.partners = rec.partners || {};
    rec.partners[partner] = (rec.partners[partner] || 0) + 1;
  } else if (env.OWN_CALL) {
    rec.own = (rec.own || 0) + 1; // Settle Watch's own connector: never in free_checks or callers
  } else {
    rec[tool] = (rec[tool] || 0) + 1;
    if (firstToday) rec.callers = (rec.callers || 0) + 1;
  }
  await env.SIGNUPS.put(key, JSON.stringify(rec), { expirationTtl: 400 * DAY });
}

async function readAll(env, prefix) {
  const out = {};
  let cursor;
  do {
    const page = await env.SIGNUPS.list({ prefix, cursor });
    for (const k of page.keys) out[k.name.slice(prefix.length)] = JSON.parse((await env.SIGNUPS.get(k.name)) || "{}");
    cursor = page.list_complete ? null : page.cursor;
  } while (cursor);
  return out;
}

// Wallets that pay every listing in a directory on a schedule (crawlers, sweeps). They do pay, but they aren't
// choosing Settle Watch, so their checks are reported apart from paid demand. SWEEP_PAYERS is a comma list of
// addresses (wrangler.toml). Applied when reading, so it also covers days counted before an address was added.
const sweepSet = (env) => new Set(String(env.SWEEP_PAYERS || "").split(",").map((a) => a.trim().toLowerCase()).filter(Boolean));

export async function stats(env) {
  const days = [];
  const sweeps = sweepSet(env);
  if (env.SIGNUPS) {
    const paid = await readAll(env, "st:");
    const free = await readAll(env, "fr:");
    for (const day of new Set([...Object.keys(paid), ...Object.keys(free)])) {
      const rec = paid[day] || {};
      const f = free[day] || {};
      let sweep = 0;
      const kept = {};
      for (const [p, n] of Object.entries(rec.payers || {})) {
        if (sweeps.has(p.toLowerCase())) sweep += n; else kept[p] = n;
      }
      const checks = rec.checks || 0;
      const perCheck = checks ? (rec.checks_usd || 0) / checks : 0;
      const payers = Object.fromEntries(Object.entries(kept).map(([p, n]) => [short(p), n]));
      days.push({ day, checks: Math.max(0, checks - sweep),
        checks_usd: Math.round(Math.max(0, (rec.checks_usd || 0) - sweep * perCheck) * 1e6) / 1e6,
        sweep_checks: sweep,
        plans: rec.plans || 0, plans_usd: rec.plans_usd || 0, payers,
        free: { check_payment: f.check_payment || 0, check_listing: f.check_listing || 0, callers: f.callers || 0 },
        own_checks: f.own || 0,
        partners: f.partners || {} });
    }
  }
  days.sort((a, b) => (a.day < b.day ? 1 : -1));
  const since = (n) => new Date(Date.now() - n * DAY * 1000).toISOString().slice(0, 10);
  const total = (n) => {
    const d = days.filter((x) => x.day > since(n));
    const payers = new Set(d.flatMap((x) => Object.keys(x.payers)));
    return { checks: d.reduce((s, x) => s + x.checks, 0), plans: d.reduce((s, x) => s + x.plans, 0),
      usd: Math.round(d.reduce((s, x) => s + x.checks_usd + x.plans_usd, 0) * 100) / 100, payers: payers.size,
      free_checks: d.reduce((s, x) => s + x.free.check_payment + x.free.check_listing, 0),
      free_caller_days: d.reduce((s, x) => s + x.free.callers, 0),
      sweep_checks: d.reduce((s, x) => s + x.sweep_checks, 0),
      partner_checks: d.reduce((s, x) => s + Object.values(x.partners).reduce((a, b) => a + b, 0), 0),
      own_checks: d.reduce((s, x) => s + x.own_checks, 0) };
  };
  return { generated_at: new Date().toISOString(), last_7_days: total(7), last_30_days: total(30), days: days.slice(0, 90),
    note: "checks, plans, usd and payers count settled payments only (paid checks at /v1/check and seller-plan payments); " +
      "payers are shortened wallet addresses. free_checks counts free MCP tool calls; free_caller_days counts, per day, " +
      "the network addresses that made at least one (addresses aren't stored). Counting free calls began 2026-11-25. " +
      "own_checks counts Settle Watch's own calls through its connector (the owner's chats and testing), kept out of " +
      "free_checks from 2026-12-05; before that they are mixed in. partner_checks counts checks through marketplace listings (Apify Store) and platform pilots, by key. " +
      "sweep_checks counts paid checks from wallets that pay every listing on a schedule (directory sweeps); they're kept " +
      "out of checks, usd and payers." };
}
