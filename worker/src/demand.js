// Which sellers agents are about to pay: a per-day count of checks by seller host, from the free MCP
// tool and the paid check. Only the host is kept: no path, no payout address, nothing about who asked.
// Hosts the board has never seen are kept apart, so the board can go and read their own manifests.
//
// It also counts the verdicts those checks gave (ok, caution, avoid, unknown): how often a check told an
// agent to stop. Totals only, never tied to a host or a caller; Settle Watch's own calls aren't counted.
//
// Private: the board reads it with ALERTS_TOKEN (GET /v1/demand); nothing here is published.

const DAY = 86400;
const MAX_HOSTS_PER_DAY = 1000;
const HOST = /^[a-z0-9.-]{1,253}(:\d{1,5})?$/;

const VERDICTS = new Set(["ok", "caution", "avoid", "unknown"]);

export async function countDemand(env, host, known, verdict = null) {
  if (!env.SIGNUPS || !host) return;
  const h = String(host).toLowerCase();
  if (!HOST.test(h)) return;
  const key = `dm:${new Date().toISOString().slice(0, 10)}`;
  const rec = JSON.parse((await env.SIGNUPS.get(key)) || "{}");
  if (VERDICTS.has(verdict) && !env.OWN_CALL) {
    rec.verdicts = rec.verdicts || {};
    rec.verdicts[verdict] = (rec.verdicts[verdict] || 0) + 1;
  }
  const bucket = known ? "checked" : "unknown";
  rec[bucket] = rec[bucket] || {};
  if (h in rec[bucket] || Object.keys(rec[bucket]).length < MAX_HOSTS_PER_DAY) rec[bucket][h] = (rec[bucket][h] || 0) + 1;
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
      out.push({ day, checked: rec.checked || {}, unknown: rec.unknown || {}, verdicts: rec.verdicts || {} });
    }
    cursor = page.list_complete ? null : page.cursor;
  } while (cursor);
  out.sort((a, b) => (a.day < b.day ? 1 : -1));
  const total = (field) => {
    const t = {};
    for (const d of out) for (const [h, n] of Object.entries(d[field])) t[h] = (t[h] || 0) + n;
    return Object.fromEntries(Object.entries(t).sort((a, b) => b[1] - a[1]));
  };
  const verdicts = {};
  for (const d of out) for (const [v, n] of Object.entries(d.verdicts)) verdicts[v] = (verdicts[v] || 0) + n;
  const stopped = verdicts.avoid || 0;
  const answered = Object.values(verdicts).reduce((a, b) => a + b, 0);
  return { generated_at: new Date().toISOString(), days: out,
    totals: { checked: total("checked"), unknown: total("unknown"), verdicts,
      // How often a check told the agent not to pay (avoid). Counting began 2026-12-18.
      stopped, stopped_share: answered ? Math.round((1000 * stopped) / answered) / 10 : null } };
}
