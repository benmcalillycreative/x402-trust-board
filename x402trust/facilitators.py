"""Facilitator settlement wallets on Base: a private daily snapshot, nothing published.

A facilitator settles an x402 payment by sending a transaction from one of its own wallets. If that wallet
runs out of ETH for gas, or its transactions start reverting, payments to every seller behind it fail at
once. This records, once a day, for each known settlement wallet:

- its ETH balance and nonce (from the board's Base RPCs), so a draining wallet and the day's transaction
  count show up over time;
- the transactions it sent since the last snapshot (up to SAMPLE_CAP of the latest, from Blockscout's public
  API), how many of them reverted, and the gas they cost.

The wallet list is x402scan's public facilitator registry (facilitator_wallets.json), Base addresses not
marked deprecated. It only collects: the board's grades, pages and JSON don't read this table, and
`python -m x402trust facilitators` prints a summary on this machine.

A reverted transaction is only one kind of failed settlement. Most failures never reach the chain (the
facilitator's own pre-check refuses them), so a count of zero here doesn't mean nothing failed.
"""

import json
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import chain, config, db, netguard

WALLETS_FILE = Path(__file__).with_name("facilitator_wallets.json")
BLOCKSCOUT = "https://base.blockscout.com/api"
SAMPLE_CAP = 1000            # transactions read per wallet per day; busier wallets are sampled (capped = 1)
BLOCKS_PER_DAY = 432_000     # Base: five blocks a second since November 5, 2026
EVERY_HOURS = 20             # one snapshot a day, whatever time the cycle runs
PACE = 0.25                  # seconds between Blockscout requests (its public limit is 10 a second)
MAX_SECONDS = 600

SCHEMA = """
CREATE TABLE IF NOT EXISTS facilitator_snapshots (
    ts           TEXT NOT NULL,      -- when this wallet was read (UTC)
    facilitator  TEXT NOT NULL,      -- x402scan's id
    address      TEXT NOT NULL,
    balance_wei  TEXT,               -- ETH for gas, as a decimal string
    nonce        INTEGER,
    from_block   INTEGER,            -- the window the transactions below were read for
    to_block     INTEGER,
    txs          INTEGER,            -- transactions it sent in the window (at most SAMPLE_CAP)
    reverted     INTEGER,            -- of those, how many reverted
    gas_wei      TEXT,               -- what those transactions cost in gas
    capped       INTEGER,            -- 1 when it sent more than SAMPLE_CAP; txs/reverted are the latest SAMPLE_CAP
    error        TEXT,               -- why a part of the read failed, if it did
    PRIMARY KEY (ts, address)
);
CREATE INDEX IF NOT EXISTS facilitator_snapshots_addr ON facilitator_snapshots (address, ts);
"""


def wallets(path=WALLETS_FILE):
    """[(facilitator id, name, address)] from the registry file."""
    data = json.loads(Path(path).read_text())
    return [(fid, f["name"], a.lower()) for fid, f in sorted(data["facilitators"].items()) for a in f["base"]]


def _get_json(url):
    netguard.check_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=config.PROBE_TIMEOUT) as resp:
        return json.loads(resp.read(20_000_000))


def sent_since(address, from_block, get_json=_get_json, base=BLOCKSCOUT):
    """The latest SAMPLE_CAP transactions `address` sent from `from_block` on: (txs, reverted, gas_wei, capped)."""
    q = urllib.parse.urlencode({"module": "account", "action": "txlist", "address": address,
                                "startblock": from_block, "endblock": 99_999_999, "page": 1,
                                "offset": SAMPLE_CAP, "sort": "desc"})
    out = get_json(f"{base}?{q}")
    rows = out.get("result")
    if out.get("status") != "1":
        if isinstance(rows, list) and not rows:   # "No transactions found"
            return 0, 0, 0, 0
        raise RuntimeError(f"blockscout: {out.get('message') or rows}")
    rows = [r for r in rows if str(r.get("from", "")).lower() == address]
    reverted = sum(1 for r in rows if r.get("isError") == "1" or r.get("txreceipt_status") == "0")
    gas = 0
    for r in rows:
        try:
            gas += int(r.get("gasUsed") or 0) * int(r.get("gasPrice") or 0)
        except ValueError:
            pass
    return len(rows), reverted, gas, int(len(rows) >= SAMPLE_CAP)


def due(conn, now=None):
    now = now or datetime.now(timezone.utc)
    last = conn.execute("SELECT max(ts) FROM facilitator_snapshots").fetchone()[0]
    if not last:
        return True
    return datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc) <= now - timedelta(hours=EVERY_HOURS)


def run(conn=None, log=print, force=False, rpc=None, get_json=_get_json, base=BLOCKSCOUT,
        wallets_path=WALLETS_FILE, now=None, budget_seconds=MAX_SECONDS, pace=PACE):
    conn = conn or db.connect()
    conn.executescript(SCHEMA)
    if not force and not due(conn, now):
        return 0
    rpc = rpc or chain.rpc
    head = int(rpc("eth_blockNumber", []), 16)
    started = time.monotonic()
    ts = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    done = 0
    for fid, _name, addr in wallets(wallets_path):
        if time.monotonic() - started > budget_seconds:
            log(f"Facilitator snapshot stopped at {done} wallets (time budget); the rest wait for tomorrow.")
            break
        prev = conn.execute("SELECT to_block FROM facilitator_snapshots WHERE address = ? AND to_block IS NOT NULL "
                            "ORDER BY ts DESC LIMIT 1", (addr,)).fetchone()
        from_block = max(prev[0] + 1, head - 7 * BLOCKS_PER_DAY) if prev else head - BLOCKS_PER_DAY
        errors, balance, nonce, txs, reverted, gas, capped = [], None, None, None, None, None, None
        try:
            balance = str(int(rpc("eth_getBalance", [addr, hex(head)]), 16))
            nonce = int(rpc("eth_getTransactionCount", [addr, hex(head)]), 16)
        except chain.RateLimited:
            raise
        except Exception as exc:
            errors.append(f"rpc: {exc}"[:200])
        try:
            txs, reverted, g, capped = sent_since(addr, from_block, get_json=get_json, base=base)
            gas = str(g)
        except Exception as exc:
            errors.append(f"txs: {exc}"[:200])
        if pace:
            time.sleep(pace)
        conn.execute("INSERT OR REPLACE INTO facilitator_snapshots VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                     (ts, fid, addr, balance, nonce, from_block if txs is not None else None,
                      head if txs is not None else None, txs, reverted, gas, capped, "; ".join(errors) or None))
        done += 1
    conn.commit()
    log(f"Facilitator snapshot: {done} wallets at block {head}.")
    return done


def summary(conn, days=14):
    """Per facilitator over the last `days`: lines for this machine's terminal."""
    conn.executescript(SCHEMA)
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = conn.execute(
        "SELECT facilitator, count(DISTINCT address), count(DISTINCT substr(ts,1,10)), sum(txs), sum(reverted), "
        "max(capped), sum(error IS NOT NULL) FROM facilitator_snapshots WHERE ts >= ? GROUP BY facilitator "
        "ORDER BY sum(reverted) * 1.0 / max(sum(txs), 1) DESC, facilitator", (since,)).fetchall()
    lines = [f"Facilitator settlement wallets on Base, last {days} days (private; nothing here is published)",
             f"{'facilitator':<18}{'wallets':>8}{'days':>6}{'txs':>9}{'reverted':>10}{'rate':>8}  low gas  notes"]
    for fid, nw, nd, txs, rev, capped, errs in rows:
        low = conn.execute(
            "SELECT count(*) FROM facilitator_snapshots s WHERE facilitator = ? AND ts = "
            "(SELECT max(ts) FROM facilitator_snapshots WHERE address = s.address) "
            "AND balance_wei IS NOT NULL AND CAST(balance_wei AS REAL) < ?", (fid, LOW_GAS_WEI)).fetchone()[0]
        rate = f"{(rev or 0) / txs:.2%}" if txs else "-"
        notes = ", ".join(n for n in ("sampled" if capped else "", f"{errs} read errors" if errs else "") if n)
        lines.append(f"{fid:<18}{nw:>8}{nd:>6}{txs or 0:>9}{rev or 0:>10}{rate:>8}  {low or '':>7}  {notes}")
    if len(lines) == 2:
        lines.append("(no snapshots yet)")
    return "\n".join(lines)


LOW_GAS_WEI = 2 * 10**15   # 0.002 ETH: a few hundred settlements at today's Base gas prices
