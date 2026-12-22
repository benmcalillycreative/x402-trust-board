"""How the market has moved, month by month, from the board's own history. Private: printed, never published.

    python3 -m x402trust market

Payments are real USDC payments into the pay-to addresses the board watches (Base and Solana), from the
daily rollups plus the raw rows not rolled up yet. Because the board watches more addresses as sellers list,
each month is also shown on a fixed basis: only the addresses that were already paid in the first full month,
so growth in what the board covers isn't mistaken for growth in the market.
"""

from collections import defaultdict


def _daily(conn):
    """{(chain, address, day): (payments, usdc_atomic)} for incoming payments, rollups first, live rows after."""
    out = {}
    for chain, addr, day, n, v in conn.execute(
            "SELECT chain, address, day, payments, usdc FROM chain_daily WHERE direction='in'"):
        out[(chain, addr, day)] = (n, v)
    live = []
    try:
        live += conn.execute(
            "SELECT 'base', to_addr, substr(ts,1,10), COUNT(*), SUM(value) FROM chain_transfers "
            "GROUP BY to_addr, substr(ts,1,10)").fetchall()
    except Exception:
        pass
    try:
        live += conn.execute(
            "SELECT 'solana', account, substr(ts,1,10), COUNT(*), SUM(value) FROM sol_txs WHERE value > 0 "
            "GROUP BY account, substr(ts,1,10)").fetchall()
    except Exception:
        pass
    for chain, addr, day, n, v in live:
        out.setdefault((chain, addr, day), (n, v or 0))   # a rolled-up day wins over a partial live copy
    return out


def monthly(conn):
    daily = _daily(conn)
    months = defaultdict(lambda: {"payments": 0, "usdc": 0, "addresses": set(), "days": set(),
                                  "by_chain": defaultdict(int)})
    for (chain, addr, day), (n, v) in daily.items():
        m = months[day[:7]]
        m["payments"] += n
        m["usdc"] += v
        m["addresses"].add((chain, addr))
        m["days"].add(day)
        m["by_chain"][chain] += n
    return dict(sorted(months.items())), daily


def text(conn):
    months, daily = monthly(conn)
    if not months:
        return "No on-chain payment history yet."
    full = [k for k, m in months.items() if len(m["days"]) >= 28]
    base_month = full[0] if full else next(iter(months))
    basis = months[base_month]["addresses"]
    fixed = defaultdict(lambda: [0, 0])
    for (chain, addr, day), (n, v) in daily.items():
        if (chain, addr) in basis:
            fixed[day[:7]][0] += n
            fixed[day[:7]][1] += v
    hosts_new = dict(conn.execute(
        "SELECT substr(fs,1,7), COUNT(*) FROM (SELECT host, MIN(first_seen) fs FROM endpoints GROUP BY host) GROUP BY 1"))
    lines = [f"Incoming USDC payments to watched sellers, by month (fixed basis = addresses paid in {base_month}):", ""]
    lines.append(f"{'month':8} {'days':>4} {'payments':>12} {'USDC':>14} {'per day':>10} {'paid addrs':>10} "
                 f"{'fixed: pay/day':>15} {'fixed: USDC/day':>16} {'new hosts':>9}")
    for k, m in months.items():
        d = len(m["days"]) or 1
        fp, fv = fixed.get(k, (0, 0))
        lines.append(f"{k:8} {len(m['days']):>4} {m['payments']:>12,} {m['usdc'] / 1e6:>14,.0f} "
                     f"{m['payments'] / d:>10,.0f} {len(m['addresses']):>10,} {fp / d:>15,.0f} {fv / 1e6 / d:>16,.0f} "
                     f"{hosts_new.get(k, 0):>9,}")
    lines += ["", "Per-day figures make a part month comparable with a whole one. Chains per month: "
              + "; ".join(f"{k} " + ", ".join(f"{c} {n:,}" for c, n in sorted(m["by_chain"].items()))
                          for k, m in months.items())]
    return "\n".join(lines)
