"""The Settle Watch Index: what share of the money agents pay x402 sellers on Base goes to a payout
address the seller has proven (a DNS record or a /.well-known file naming it).

One number, recomputed every board run over the last 7 days and kept once a day, so the trend builds
up. Published as proven-share.json and proven-share.html, aggregate only: no seller, address or payer.

  proven     the payTo is in the seller's DNS record or file (signed or not; an invalid signature doesn't count)
  strongest  the payTo is in a DNS record signed by the wallet itself

Counted: USDC transfers on Base into addresses the board tracks, from wallets that aren't the seller's
own (chain.own_wallets), for addresses scanned up to the chain head. Settle Watch's own payout address
is left out of both sides, so the index never reflects Settle Watch's own income.
"""

import json
from datetime import datetime, timedelta, timezone

from . import chain, config, db, payout

WINDOW_DAYS = 7
OWN_HOSTS = {"api.settlewatch.com", "check.benmcalilly.com", "settlewatch.com"}
SERIES_DAYS = 365

SCHEMA = """
CREATE TABLE IF NOT EXISTS proven_index (
    date TEXT PRIMARY KEY,   -- UTC day the 7-day window ends
    data TEXT NOT NULL       -- the computed numbers (JSON)
);
"""


def compute(conn, days=WINDOW_DAYS, now=None):
    conn.executescript(chain.SCHEMA)
    conn.executescript(payout.SCHEMA)
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    row = conn.execute("SELECT value FROM chain_meta WHERE key='head'").fetchone()
    if not row:
        return None
    ready_from = int(row[0]) - int(2 * 86400 / config.BASE_BLOCK_SECONDS)
    ready = {a for a, s in conn.execute("SELECT address, synced_to FROM chain_addresses") if s and s >= ready_from}

    proven, strongest, excluded = set(), set(), set()
    for host, source, address, signer in conn.execute("SELECT host, source, address, signer FROM payout_proofs"):
        a = (address or "").lower()
        if host in OWN_HOSTS:
            excluded.add(a)
            continue
        if signer == "invalid":
            continue
        proven.add(a)
        if source == "dns" and signer in ("wallet", "contract"):
            strongest.add(a)
    proven -= excluded
    strongest -= excluded

    own = chain.own_wallets(conn)
    total = prov = strong = 0
    paid, paid_proven = set(), set()
    for to, frm, value in conn.execute(
            "SELECT to_addr, from_addr, value FROM chain_transfers WHERE ts >= ?", (since,)):
        if to not in ready or to in excluded:
            continue
        if frm in (own.get(to, set()) | {to}):
            continue  # the seller paying itself
        total += value
        paid.add(to)
        if to in proven:
            prov += value
            paid_proven.add(to)
        if to in strongest:
            strong += value
    share = lambda part: round(part / total, 6) if total else 0.0
    return {
        "date": now.strftime("%Y-%m-%d"),
        "window_days": days,
        "usd_total": round(total / 1e6, 2),
        "usd_proven": round(prov / 1e6, 2),
        "usd_strongest": round(strong / 1e6, 2),
        "share_proven": share(prov),
        "share_strongest": share(strong),
        "addresses_paid": len(paid),
        "addresses_paid_proven": len(paid_proven),
        "addresses_proven": len(proven),
    }


def record(conn, now=None):
    """Compute today's reading, keep it (one row per day, the latest run wins), and return the series."""
    conn.executescript(SCHEMA)
    today = compute(conn, now=now)
    if today:
        conn.execute("INSERT OR REPLACE INTO proven_index VALUES (?, ?)", (today["date"], json.dumps(today)))
        conn.commit()
    cutoff = ((now or datetime.now(timezone.utc)) - timedelta(days=SERIES_DAYS)).strftime("%Y-%m-%d")
    series = [json.loads(d) for (d,) in conn.execute(
        "SELECT data FROM proven_index WHERE date >= ? ORDER BY date", (cutoff,))]
    return today, series


def pct(x):
    if not x:
        return "0%"
    p = x * 100
    return "under 0.01%" if p < 0.01 else f"{p:.2f}%" if p < 10 else f"{p:.1f}%"


def export(today, series, terms, terms_url):
    return {
        "generated_at": db.now(),
        "name": "Settle Watch Index",
        "measures": "Share of USDC paid to x402 sellers on Base, over the last 7 days, that went to a payout "
                    "address the seller has proven in its own DNS record or /.well-known/x402-payto.json file.",
        "method": {
            "proven": "the payTo is listed in the seller's DNS record or file (an invalid signature doesn't count)",
            "strongest": "the payTo is listed in a DNS record signed by the wallet itself",
            "counted": "USDC transfers on Base into payTo addresses the board tracks, from wallets other than "
                       "the seller's own, for addresses scanned up to the chain head",
            "excluded": "Settle Watch's own payout address, from both sides",
        },
        "terms": terms,
        "terms_url": terms_url,
        "latest": today,
        "series": [{k: d[k] for k in ("date", "share_proven", "share_strongest", "usd_total", "addresses_paid_proven")}
                   for d in series],
    }


def page_html(today, series, page, esc):
    if not today:
        body = '<h1>Settle Watch Index</h1><p>Not enough on-chain data yet. It appears after the next full run.</p>'
        return page("Settle Watch Index", body, "Share of agent payments on Base going to proven payout wallets.")
    rows = "".join(
        f'<tr><td>{esc(d["date"])}</td><td data-v="{d["share_proven"]}">{esc(pct(d["share_proven"]))}</td>'
        f'<td data-v="{d["share_strongest"]}">{esc(pct(d["share_strongest"]))}</td>'
        f'<td data-v="{d.get("addresses_paid_proven", 0)}">{d.get("addresses_paid_proven", 0)}</td></tr>'
        for d in reversed(series[-60:]))
    body = f"""<p class="muted"><a href="index.html">Settle Watch</a> / Index</p>
<h1>Settle Watch Index</h1>
<div class="card"><p style="font-size:2.2em;margin:.2em 0"><b>{esc(pct(today["share_proven"]))}</b></p>
<p>of the money agents paid x402 sellers on Base in the last 7 days went to a payout address the seller has proven
it owns. {esc(pct(today["share_strongest"]))} went to one proven the strongest way, in a DNS record signed by the wallet.</p>
<p class="muted">{today["addresses_paid_proven"]} of {today["addresses_paid"]} paid addresses are proven. Updated {esc(today["date"])}.</p></div>
<div class="card"><h2>Why it matters</h2>
<p>An agent can't tell an honest wallet change from a hijacked server by looking at a payment request. A seller that
publishes its wallet in its own DNS lets every agent check before it pays. This number is how much of the market
can be checked that way today.</p>
<p><b>Run an x402 service?</b> <a href="verify.html">Prove your payout address</a>: one DNS record, free, a few minutes.</p></div>
<div class="card"><h2>Daily readings</h2>
<table><thead><tr><th>Date</th><th>Proven</th><th>Strongest</th><th>Proven addresses paid</th></tr></thead>
<tbody>{rows}</tbody></table></div>
<div class="card"><h2>Method</h2>
<p>USDC transfers on Base into the payout addresses the board tracks, over the last 7 days, leaving out payments a
seller makes to itself. Proven means the address is in the seller's DNS record or <code>/.well-known/x402-payto.json</code>
file; strongest means a DNS record signed by the wallet. Settle Watch's own payout address is left out of both sides.
Aggregate only: no seller, address or buyer is named. Data: <a href="proven-share.json">proven-share.json</a>.</p></div>"""
    return page("Settle Watch Index", body,
                f"{pct(today['share_proven'])} of agent payments on Base go to a payout wallet the seller has proven.")
