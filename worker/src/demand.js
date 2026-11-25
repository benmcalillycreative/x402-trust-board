// Which sellers agents are about to pay: a per-day count of checks by seller host, from the free MCP
// tool and the paid check. Only the host is kept: no path, no payout address, nothing about who asked.
// Hosts the board has never seen are kept apart, so the board can go and read their own manifests.
//
// Private: the board reads it with ALERTS_TOKEN (GET /v1/demand); nothing here is published.

const DAY = 86400;
const MAX_HOSTS_PER_DAY = 1000;
const HOST = /^[a-z0-9.-]{1,253}(:\d{1,5})?$/;

export async function countDemand(env, host, known) {
  if (!env.SIGNUPS || !host) return;
  const h = String(host).toLowerCase();
  if (!HOST.test(h)) return;
  const key = `dm:${new Date().toISOString().slice(0, 10)}`;
  const rec = JSON.parse((await env.SIGNUPS.get(key)) || "{}");
  const bucket = known ? "checked" : "unknown";
  rec[bucket] = rec[bucket] || {};
  if (!(h in rec[bucket]) && Object.keys(rec[bucket]).length >= MAX_HOSTS_PER_DAY) return;
  rec[bucket][h] = (rec[bucket][h] || 0) + 1;
  await env.SIGNUPS.put(key, JSON.stringify(rec), { expirationTtl: 120 * DAY });
}

export async function demand(env, days = 30) {
  const since = new Date(Date.now() - days * DAY * 1000).toISOString().slice(0, 10);
  const out = [];
  let cursor;
  do {
    const page = await env.SIGNUPS.list({ prefix: "dm:", cursor });
    for (const k of page.keys) {
      const day = k.name.slice(3);
      if (day <= since) continue;
      const rec = JSON.parse((await env.SIGNUPS.get(k.name)) || "{}");
      out.push({ day, checked: rec.checked || {}, unknown: rec.unknown || {} });
    }
    cursor = page.list_complete ? null : page.cursor;
  } while (cursor);
  out.sort((a, b) => (a.day < b.day ? 1 : -1));
  const total = (field) => {
    const t = {};
    for (const d of out) for (const [h, n] of Object.entries(d[field])) t[h] = (t[h] || 0) + n;
    return Object.fromEntries(Object.entries(t).sort((a, b) => b[1] - a[1]));
  };
  return { generated_at: new Date().toISOString(), days: out, totals: { checked: total("checked"), unknown: total("unknown") } };
}
