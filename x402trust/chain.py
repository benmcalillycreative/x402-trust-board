"""Real payments, counted from the blockchain instead of taken from the catalog.

Coinbase's Bazaar publishes call and payer counts for each listing, and those
counts include a lot of self-dealing. Every x402 payment on Base is a USDC
transfer to the seller's pay-to address, so this module counts them directly:
for each address an endpoint asks to be paid to, every USDC transfer it received
in the last 30 days, who sent it, and how much.

It also asks one question about where the money came from: did it come from the
seller's own wallets? A payment from the receiving address itself, or from another
address the same service asks to be paid to, isn't a customer. (Sellers paying
other sellers is normal, since agents buy from each other, so that isn't counted
against anyone.)

How: eth_getLogs over the USDC contract, filtered to Transfer events whose recipient
is one of our addresses. The scan is incremental. Each address remembers the last
block it was synced to, a new address is backfilled 30 days, and every run is capped
in time so a slow public RPC just means the backfill finishes over a few cycles.
Block times are worked out from known points (Clock), which saves one RPC call per block. Base made a block every
2 seconds until its Denim upgrade on November 5, 2026 and makes five a second since. Until December 28, 2026 this
module still assumed 2 seconds, so a new address was backfilled 3 days instead of 30 and payments were dated up to
a couple of days early; _repair() puts that right once.

Once the incoming scan is caught up, the same addresses are scanned for USDC going out
(chain_outgoing), with whatever time is left in the run. That feeds outside_buyers(): how
much of a seller's income comes from distinct outside buyers rather than its own wallets or
wallets it pays. Those numbers are private for now (`python -m x402trust buyers HOST`).
"""

import bisect
import http.client
import json
import time
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from . import config, db, history
from .parse import norm_addr

TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
USDC_BASE = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913"
CHAIN = "eip155:8453"
BURN = {"0x" + "0" * 40, "0x000000000000000000000000000000000000dead"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS chain_addresses (
    address    TEXT PRIMARY KEY,   -- lowercase pay-to address on Base
    synced_to  INTEGER,            -- last block fully scanned for this address (NULL = not yet)
    added      TEXT
);
CREATE TABLE IF NOT EXISTS chain_transfers (
    tx         TEXT NOT NULL,
    log_index  INTEGER NOT NULL,
    block      INTEGER NOT NULL,
    ts         TEXT NOT NULL,      -- estimated from block number
    to_addr    TEXT NOT NULL,
    from_addr  TEXT NOT NULL,
    value      INTEGER NOT NULL,   -- USDC atomic units (6 decimals)
    PRIMARY KEY (tx, log_index)
);
CREATE INDEX IF NOT EXISTS chain_transfers_to ON chain_transfers (to_addr, ts);
-- Money going out of the same addresses (outgoing USDC transfers), for the outside-buyers numbers.
-- Kept apart from chain_transfers, which only ever holds money coming in. Private: nothing published reads it.
CREATE TABLE IF NOT EXISTS chain_outgoing (
    tx         TEXT NOT NULL,
    log_index  INTEGER NOT NULL,
    block      INTEGER NOT NULL,
    ts         TEXT NOT NULL,
    from_addr  TEXT NOT NULL,      -- one of our pay-to addresses
    to_addr    TEXT NOT NULL,
    value      INTEGER NOT NULL,
    PRIMARY KEY (tx, log_index)
);
CREATE INDEX IF NOT EXISTS chain_outgoing_from ON chain_outgoing (from_addr, ts);
CREATE TABLE IF NOT EXISTS chain_out_sync (
    address    TEXT PRIMARY KEY,
    synced_to  INTEGER             -- last block scanned for transfers out of this address
);
CREATE TABLE IF NOT EXISTS chain_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
-- When the chain head was at which block, one row per run: how Clock notices if Base changes speed again.
CREATE TABLE IF NOT EXISTS chain_clock (
    block INTEGER PRIMARY KEY,
    ts    INTEGER NOT NULL
);
-- Blocks an address still has to be read for, before the ones it was first read from (see _repair).
CREATE TABLE IF NOT EXISTS chain_gaps (
    direction TEXT NOT NULL,       -- 'in' or 'out'
    address   TEXT NOT NULL,
    lo        INTEGER NOT NULL,    -- next block to read
    hi        INTEGER NOT NULL,
    PRIMARY KEY (direction, address)
);
"""


# Base's genesis, and its Denim upgrade (November 5, 2026, 18:00 UTC): one block every 2 seconds between them.
GENESIS = (0, 1686789347)
DENIM = (53_556_127, 1793901600)
BLOCKS_PER_DAY = 432_000        # since Denim; used only where no clock has been stored yet
OLD_BACKFILL = 1_296_000        # blocks in 30 days at the old speed: what a new address was read back for


class Clock:
    """Block number <-> time, by drawing straight lines between known (block, unix time) points. Exact while the
    speed is constant between two points; before the first point and after the last it keeps the nearest speed."""

    def __init__(self, points):
        pts = []
        for b, t in sorted(set(points)):
            if not pts or (b > pts[-1][0] and t > pts[-1][1]):
                pts.append((b, t))
        if len(pts) < 2:
            pts = [GENESIS, DENIM]
        self.blocks, self.times = [p[0] for p in pts], [p[1] for p in pts]

    @staticmethod
    def _line(xs, ys, x):
        i = min(max(bisect.bisect_right(xs, x), 1), len(xs) - 1)
        return ys[i - 1] + (x - xs[i - 1]) * (ys[i] - ys[i - 1]) / (xs[i] - xs[i - 1])

    def time_of(self, block):
        return self._line(self.blocks, self.times, block)

    def block_at(self, unix_time):
        return max(0, int(self._line(self.times, self.blocks, unix_time)))

    def iso(self, block):
        return datetime.fromtimestamp(self.time_of(block), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def clock(conn, now_block=None, now_ts=None):
    """The clock from what earlier runs stored, plus the head just read."""
    points = [tuple(r) for r in conn.execute("SELECT block, ts FROM chain_clock")]
    if now_block is not None:
        points = [p for p in points if p[0] < now_block and p[1] < now_ts] + [(now_block, now_ts)]
    top = max((b for b, _ in points), default=None)
    return Clock([p for p in (GENESIS, DENIM) if top is None or p[0] < top] + points)


def ready_from(conn):
    """An address counts as read up to the head when it was read past this block: the head less two days."""
    row = conn.execute("SELECT value FROM chain_meta WHERE key='head'").fetchone()
    if not row:
        return None
    last = conn.execute("SELECT block, ts FROM chain_clock ORDER BY block DESC LIMIT 1").fetchone()
    if last and last[0] == int(row[0]):
        return clock(conn).block_at(last[1] - 2 * 86400)
    return int(row[0]) - 2 * BLOCKS_PER_DAY


class RangeTooBig(Exception):
    pass


class RateLimited(Exception):
    """Every RPC we know is refusing us for now. Progress is saved; the next cycle carries on."""


RANGE_WORDS = ("range", "too many", "limit", "exceed", "too large", "max", "timeout", "10000", "results")
_state = {"next": 0, "last": 0.0, "cooldown": {}}


def _urls():
    urls = list(dict.fromkeys(config.CHAIN_RPC_URLS or [config.BASE_RPC_URL]))
    return urls


def _error_from(raw):
    try:
        out = json.loads(raw)
    except Exception:
        return None
    return out.get("error") if isinstance(out, dict) else None


def rpc(method, params):
    """One JSON-RPC call to Base, spread across the configured RPCs.

    Paces requests, skips an RPC for a while after it rate-limits us (honouring Retry-After),
    and moves on to the next one. If they're all refusing, waits a little, and after a few
    rounds raises RateLimited so the caller can stop cleanly and resume next cycle."""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    urls = _urls()
    waited = 0.0
    for attempt in range(len(urls) * 4 + 20):
        now = time.monotonic()
        ready = [u for u in urls if _state["cooldown"].get(u, 0) <= now]
        if not ready:
            wait = max(1.0, min(_state["cooldown"].get(u, 0) for u in urls) - now)
            if waited + wait > config.CHAIN_MAX_WAIT:
                raise RateLimited("all Base RPCs are rate-limiting us")
            time.sleep(wait)
            waited += wait
            continue
        url = ready[_state["next"] % len(ready)]
        gap = config.CHAIN_MIN_INTERVAL - (time.monotonic() - _state["last"])
        if gap > 0:
            time.sleep(gap)
        _state["last"] = time.monotonic()
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/json", "User-Agent": config.USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 413:
                raise RangeTooBig("response too large")
            if exc.code == 429:
                try:
                    after = float(exc.headers.get("Retry-After") or 0)
                except ValueError:
                    after = 0
                _state["cooldown"][url] = time.monotonic() + max(after, 30)
                _state["next"] += 1
                continue
            if exc.code in (400, 403, 500, 502, 503, 504):
                err = _error_from(exc.read() or b"")
                if err and any(w in str(err.get("message", err)).lower() for w in RANGE_WORDS):
                    raise RangeTooBig(str(err))
                _state["cooldown"][url] = time.monotonic() + 60
                _state["next"] += 1
                continue
            raise
        except (OSError, http.client.HTTPException):
            # OSError covers URLError, timeouts on every Python (socket.timeout isn't a
            # TimeoutError before 3.10, as on macOS's own python3), resets and TLS errors.
            _state["cooldown"][url] = time.monotonic() + 60
            _state["next"] += 1
            continue
        try:
            out = json.loads(raw)
        except ValueError:
            _state["cooldown"][url] = time.monotonic() + 60
            _state["next"] += 1
            continue
        err = out.get("error")
        if err:
            msg = str(err.get("message", err)).lower()
            if any(w in msg for w in ("rate", "capacity", "credits", "throttl")) or err.get("code") == 429:
                _state["cooldown"][url] = time.monotonic() + 30
                _state["next"] += 1
                continue
            if any(w in msg for w in RANGE_WORDS):
                raise RangeTooBig(msg)
            raise RuntimeError(err)
        return out.get("result")
    raise RateLimited("all Base RPCs are rate-limiting or failing")


def _pad(addr):
    return "0x" + "0" * 24 + addr[2:].lower()


def head():
    blk = rpc("eth_getBlockByNumber", ["latest", False])
    return int(blk["number"], 16), int(blk["timestamp"], 16)


def get_logs(lo, hi, group, direction="in"):
    """Transfers to (or, with direction="out", from) any address in `group` in blocks lo..hi, splitting the
    request if it's too big."""
    padded = [_pad(a) for a in group]
    topics = [TRANSFER, None, padded] if direction == "in" else [TRANSFER, padded]
    try:
        return rpc("eth_getLogs", [{
            "fromBlock": hex(lo), "toBlock": hex(hi), "address": USDC_BASE, "topics": topics,
        }]) or []
    except RangeTooBig:
        if hi > lo:
            mid = (lo + hi) // 2
            return get_logs(lo, mid, group, direction) + get_logs(mid + 1, hi, group, direction)
        if len(group) > 1:
            half = len(group) // 2
            return get_logs(lo, hi, group[:half], direction) + get_logs(lo, hi, group[half:], direction)
        raise


def tracked_addresses(conn):
    """Every address a Base-USDC endpoint asked to be paid to recently, or lists."""
    since = (datetime.now(timezone.utc) - timedelta(days=config.SCORE_WINDOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = set()
    for (a,) in conn.execute(
            "SELECT DISTINCT quoted_pay_to FROM probes WHERE ts >= ? AND quoted_network = ? "
            "AND lower(quoted_asset) = ? AND quoted_pay_to IS NOT NULL", (since, CHAIN, USDC_BASE)):
        out.add(norm_addr(a))
    for (a,) in conn.execute(
            "SELECT DISTINCT pay_to FROM endpoints WHERE delisted = 0 AND network = ? AND lower(asset) = ? "
            "AND pay_to IS NOT NULL", (CHAIN, USDC_BASE)):
        out.add(norm_addr(a))
    return sorted(a for a in out if a and a.startswith("0x") and len(a) == 42 and a not in BURN)


def run(conn=None, log=print, budget_seconds=None):
    conn = conn or db.connect()
    conn.executescript(SCHEMA)
    started = time.monotonic()
    budget = budget_seconds if budget_seconds is not None else config.CHAIN_MAX_SECONDS
    try:
        now_block, now_ts = head()
    except RateLimited as exc:
        log(f"On-chain payments: skipped this cycle ({exc}); progress is kept")
        return {"addresses": 0, "transfers": 0, "finished": False, "rate_limited": True}
    clk = clock(conn, now_block, now_ts)
    ts_of = clk.iso
    floor = clk.block_at(now_ts - config.CHAIN_WINDOW_DAYS * 86400)
    _repair(conn, clk, floor)
    conn.execute("INSERT OR REPLACE INTO chain_meta VALUES ('head', ?)", (str(now_block),))
    conn.execute("INSERT OR REPLACE INTO chain_clock VALUES (?, ?)", (now_block, now_ts))
    conn.execute("DELETE FROM chain_clock WHERE ts < ?", (now_ts - 90 * 86400,))
    conn.commit()

    addrs = tracked_addresses(conn)
    conn.executemany("INSERT OR IGNORE INTO chain_addresses (address, added) VALUES (?, ?)",
                     [(a, db.now()) for a in addrs])
    conn.commit()
    wanted = set(addrs)

    found, finished, limited = _scan(conn, "in", wanted, floor, now_block, ts_of, started, budget)
    # Then money going out of the same addresses, with whatever time is left. Incoming comes first: it's
    # what the board shows. Outgoing only feeds the private outside-buyers numbers.
    if finished:
        conn.executemany("INSERT OR IGNORE INTO chain_out_sync (address) VALUES (?)", [(a,) for a in addrs])
        conn.commit()
        _, out_finished, out_limited = _scan(conn, "out", wanted, floor, now_block, ts_of, started, budget)
        limited = limited or out_limited
    else:
        out_finished = False
    # Last, the older days an address is still missing. New payments always come first.
    if finished and out_finished and not limited:
        limited = _fill_gaps(conn, floor, ts_of, started, budget)

    cutoff = ts_of(clk.block_at(now_ts - (config.CHAIN_WINDOW_DAYS + 5) * 86400))
    # Keep per-day totals before the transfers expire (history.py); whole days only, so none is counted in part.
    cutoff = history.roll_up_base(conn, cutoff[:10])
    conn.execute("DELETE FROM chain_transfers WHERE ts < ?", (cutoff,))
    conn.execute("DELETE FROM chain_outgoing WHERE ts < ?", (cutoff,))
    conn.commit()
    behind = conn.execute("SELECT COUNT(*) FROM chain_addresses WHERE synced_to IS NULL OR synced_to < ?",
                          (now_block,)).fetchone()[0]
    log(f"On-chain payments: {len(addrs):,} Base addresses, {found:,} new transfers"
        + ("" if finished else f"; {behind:,} addresses still catching up (continues next cycle)")
        + (f"; stopped early: {limited}" if limited else ""))
    return {"addresses": len(addrs), "transfers": found, "finished": finished, "outgoing_finished": out_finished,
            "rate_limited": bool(limited)}


def _store(conn, logs, direction, ts_of):
    n = 0
    for lg in logs:
        topics = lg.get("topics") or []
        if len(topics) < 3:
            continue
        block = int(lg["blockNumber"], 16)
        frm, to = "0x" + topics[1][-40:].lower(), "0x" + topics[2][-40:].lower()
        row = (lg["transactionHash"], int(lg["logIndex"], 16), block, ts_of(block))
        value = int(lg.get("data") or "0x0", 16)
        if direction == "in":
            conn.execute("INSERT OR IGNORE INTO chain_transfers VALUES (?,?,?,?,?,?,?)", row + (to, frm, value))
        else:
            conn.execute("INSERT OR IGNORE INTO chain_outgoing VALUES (?,?,?,?,?,?,?)", row + (frm, to, value))
        n += 1
    return n


def _repair(conn, clk, floor):
    """Once: undo what counting 2 seconds a block did after Denim. Re-dates the payments still stored (their block
    numbers were always right) and notes which older days each address was never read for, for _fill_gaps. Days already
    rolled into chain_daily keep the dates they were given: the payments behind them are gone."""
    if conn.execute("SELECT 1 FROM chain_meta WHERE key='denim_repair'").fetchone():
        return
    conn.create_function("block_ts", 1, clk.iso)
    for table in ("chain_transfers", "chain_outgoing"):
        conn.execute(f"UPDATE {table} SET ts = block_ts(block) WHERE block > ? AND ts <> block_ts(block)", (DENIM[0],))
    margin = 50_000
    first_out = conn.execute("SELECT MIN(block) FROM chain_outgoing").fetchone()[0]
    outs = {a for (a,) in conn.execute("SELECT address FROM chain_out_sync WHERE synced_to IS NOT NULL")}
    for addr, added in conn.execute("SELECT address, added FROM chain_addresses WHERE synced_to IS NOT NULL").fetchall():
        try:
            since = datetime.strptime(added, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
        except (TypeError, ValueError):
            continue
        read_from = clk.block_at(since) - OLD_BACKFILL
        if read_from > floor:
            conn.execute("INSERT OR IGNORE INTO chain_gaps VALUES ('in', ?, ?, ?)", (addr, floor, read_from + margin))
        if addr in outs:
            # Money out has only been read since that scan was added, for every address at once.
            out_from = max(read_from, first_out or 0)
            if out_from > floor:
                conn.execute("INSERT OR IGNORE INTO chain_gaps VALUES ('out', ?, ?, ?)", (addr, floor, out_from + margin))
    conn.execute("INSERT OR REPLACE INTO chain_meta VALUES ('denim_repair', ?)", (db.now(),))
    conn.commit()


def _fill_gaps(conn, floor, ts_of, started, budget):
    """Read the older blocks in chain_gaps with the time that's left. Returns why it stopped early, or None."""
    step, group_size = config.CHAIN_BLOCK_STEP, config.CHAIN_GROUP
    for direction in ("in", "out"):
        conn.execute("UPDATE chain_gaps SET lo = ? WHERE direction = ? AND lo < ?", (floor, direction, floor))
        while True:
            conn.execute("DELETE FROM chain_gaps WHERE lo > hi")
            conn.commit()
            lo = conn.execute("SELECT MIN(lo) FROM chain_gaps WHERE direction = ?", (direction,)).fetchone()[0]
            if lo is None:
                break
            if time.monotonic() - started > budget:
                return None
            hi = lo + step - 1
            group = [a for (a,) in conn.execute(
                "SELECT address FROM chain_gaps WHERE direction = ? AND lo = ? ORDER BY address", (direction, lo))]
            try:
                for i in range(0, len(group), group_size):
                    _store(conn, get_logs(lo, hi, group[i:i + group_size], direction), direction, ts_of)
            except (RateLimited, RangeTooBig) as exc:
                conn.commit()
                return str(exc)[:120]
            conn.execute("UPDATE chain_gaps SET lo = ? WHERE direction = ? AND lo = ?", (hi + 1, direction, lo))
    return None


def _scan(conn, direction, wanted, floor, now_block, ts_of, started, budget):
    """Fetch USDC transfers into (direction "in") or out of ("out") the wanted addresses, resuming each from
    where it stopped. Returns (transfers stored, finished, why it stopped early or None)."""
    sync_table = "chain_addresses" if direction == "in" else "chain_out_sync"
    # Group addresses by where their scan should resume, so each block range is fetched once.
    resume = defaultdict(list)
    for a, synced in conn.execute(f"SELECT address, synced_to FROM {sync_table}"):
        if a in wanted:
            resume[max(synced or 0, floor - 1)].append(a)
    step, group_size = config.CHAIN_BLOCK_STEP, config.CHAIN_GROUP
    found, finished, limited = 0, True, None
    for start in sorted(resume):
        group_all = resume[start]
        lo = start + 1
        while lo <= now_block:
            if time.monotonic() - started > budget:
                finished = False
                break
            hi = min(lo + step - 1, now_block)
            try:
                logs = [lg for i in range(0, len(group_all), group_size)
                        for lg in get_logs(lo, hi, group_all[i:i + group_size], direction)]
            except (RateLimited, RangeTooBig) as exc:
                limited = str(exc)[:120]
                finished = False
                break
            found += _store(conn, logs, direction, ts_of)
            conn.executemany(f"UPDATE {sync_table} SET synced_to=? WHERE address=?", [(hi, a) for a in group_all])
            conn.commit()
            lo = hi + 1
        if not finished:
            break
    return found, finished, limited


# ---------- summaries ----------

def own_wallets(conn):
    """{address: set(addresses the same service asks to be paid to)}, from recent quotes and listings."""
    by_host = defaultdict(set)
    since = (datetime.now(timezone.utc) - timedelta(days=config.SCORE_WINDOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for host, a in conn.execute(
            "SELECT e.host, p.quoted_pay_to FROM probes p JOIN endpoints e USING (resource) "
            "WHERE p.ts >= ? AND p.quoted_pay_to IS NOT NULL", (since,)):
        by_host[host].add(norm_addr(a))
    for host, a in conn.execute("SELECT host, pay_to FROM endpoints WHERE pay_to IS NOT NULL"):
        by_host[host].add(norm_addr(a))
    out = defaultdict(set)
    for addrs in by_host.values():
        for a in addrs:
            out[a] |= addrs
    return out


def summaries(conn):
    """{address: {payments, payers, usd, own_share, top_share, synced}} for the last 30 days."""
    conn.executescript(SCHEMA)
    since = (datetime.now(timezone.utc) - timedelta(days=config.CHAIN_WINDOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    own = own_wallets(conn)
    rows = defaultdict(list)
    for to, frm, value in conn.execute(
            "SELECT to_addr, from_addr, value FROM chain_transfers WHERE ts >= ?", (since,)):
        rows[to].append((frm, value))
    synced = {a: s for a, s in conn.execute("SELECT address, synced_to FROM chain_addresses")}
    # Only addresses scanned up to (nearly) the chain head: a 30-day count that stops
    # partway through the backfill would look like a seller with no customers.
    ready = ready_from(conn)
    if ready is None:
        ready = max((s for s in synced.values() if s), default=0) - 2 * BLOCKS_PER_DAY
    out = {}
    for addr, s in synced.items():
        if s is None or s < ready:
            continue  # still backfilling: partial counts would mislead
        txs = rows.get(addr, [])
        mine = own.get(addr, set()) | {addr}
        own_n = sum(1 for f, _ in txs if f in mine)
        senders = Counter(f for f, _ in txs if f not in mine)
        outside = len(txs) - own_n
        out[addr] = {
            "payments": len(txs),
            "payers": len(senders),
            "usd": round(sum(v for _, v in txs) / 1e6, 2),
            "own_share": round(own_n / len(txs), 3) if txs else 0.0,
            "top_share": round(senders.most_common(1)[0][1] / outside, 3) if outside else 0.0,
        }
    return out


# ---------- outside buyers (private) ----------
#
# How much of a seller's income comes from distinct outside buyers, rather than from its own wallets or from
# wallets it pays money to. Nothing on the board, the pages or the JSON reads this yet: each seller sees its own
# numbers first (`python -m x402trust buyers HOST`). Patterns here have innocent explanations (a seller
# testing its own endpoint, refunds, paying a contractor who also buys), so the wording is "share of outside
# buyers", never an accusation.
#
# Shares are by value over the window (30 days). Only transfers inside the window are seen, so a payer the
# seller funded before the window counts as outside.

def outside_buyers(conn):
    """{address: {...}} for addresses scanned up to (nearly) the head both ways."""
    conn.executescript(SCHEMA)
    since = (datetime.now(timezone.utc) - timedelta(days=config.CHAIN_WINDOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    since_block = ready_from(conn)
    if since_block is None:
        return {}
    missing = {a for (a,) in conn.execute("SELECT DISTINCT address FROM chain_gaps")}
    synced_in = {a: s for a, s in conn.execute("SELECT address, synced_to FROM chain_addresses")}
    synced_out = {a: s for a, s in conn.execute("SELECT address, synced_to FROM chain_out_sync")}
    ready = {a for a, s in synced_in.items()
             if s and s >= since_block and (synced_out.get(a) or 0) >= since_block and a not in missing}
    own = own_wallets(conn)
    incoming, outgoing = defaultdict(list), defaultdict(list)
    for to, frm, value, ts in conn.execute(
            "SELECT to_addr, from_addr, value, ts FROM chain_transfers WHERE ts >= ?", (since,)):
        incoming[to].append((frm, value, ts))
    for frm, to, value, ts in conn.execute(
            "SELECT from_addr, to_addr, value, ts FROM chain_outgoing WHERE ts >= ?", (since,)):
        outgoing[frm].append((to, value, ts))
    out = {}
    for addr in ready:
        mine = own.get(addr, set()) | {addr}
        # Everyone this service's wallets sent USDC to, and when they first did.
        first_sent = {}
        for w in mine:
            for to, _v, ts in outgoing.get(w, []):
                if to not in mine and (to not in first_sent or ts < first_sent[to]):
                    first_sent[to] = ts
        txs = incoming.get(addr, [])
        total = sum(v for _, v, _ in txs)
        own_v = sum(v for f, v, _ in txs if f in mine)
        by_payer, first_paid = Counter(), {}
        for f, v, ts in txs:
            if f in mine:
                continue
            by_payer[f] += v
            if f not in first_paid or ts < first_paid[f]:
                first_paid[f] = ts
        round_v = sum(v for f, v in by_payer.items() if f in first_sent)
        funded_v = sum(v for f, v in by_payer.items() if f in first_sent and first_sent[f] < first_paid[f])
        sent = outgoing.get(addr, [])
        share = lambda x: round(x / total, 3) if total else 0.0
        out[addr] = {
            "income_usd": round(total / 1e6, 2),
            "payments": len(txs),
            "outside_payers": len(by_payer),
            "top_payer_share": share(by_payer.most_common(1)[0][1]) if by_payer else 0.0,
            "own_share": share(own_v),
            "round_trip_share": share(round_v),        # from wallets this service also sent USDC to
            "seller_funded_share": share(funded_v),    # ...and sent it to them before they first paid
            "outside_share": share(total - own_v - round_v),
            "sent_out": len(sent),                     # any outgoing USDC: the key behind payTo is in use
            "sent_out_usd": round(sum(v for _, v, _ in sent) / 1e6, 2),
            "sent_to_own_usd": round(sum(v for t, v, _ in sent if t in mine) / 1e6, 2),
        }
    return out


def buyers_text(conn, host=None, limit=25):
    """Terminal text: one seller's numbers (to send it privately), or the sellers with the most income."""
    data = outside_buyers(conn)
    by_host = defaultdict(set)
    for h, a in conn.execute("SELECT host, pay_to FROM endpoints WHERE pay_to IS NOT NULL AND network = ?", (CHAIN,)):
        by_host[h].add(norm_addr(a))
    lines = [f"Outside buyers on Base, last {config.CHAIN_WINDOW_DAYS} days (private; nothing here is published)"]
    if host:
        addrs = sorted(a for a in by_host.get(host.lower(), ()) if a in data)
        if not addrs:
            return f"No Base payout address for {host} is fully scanned yet (or it has none)."
        for a in addrs:
            d = data[a]
            lines += [f"\n{host}  payTo {a}",
                      f"  income ${d['income_usd']:,.2f} in {d['payments']} payments from {d['outside_payers']} outside wallets",
                      f"  share of outside buyers  {d['outside_share']:.0%}",
                      f"  from its own wallets     {d['own_share']:.0%}",
                      f"  from wallets it also paid {d['round_trip_share']:.0%}"
                      f" (of which it paid them first: {d['seller_funded_share']:.0%})",
                      f"  largest single payer     {d['top_payer_share']:.0%}",
                      f"  USDC sent out            {d['sent_out']} transfers, ${d['sent_out_usd']:,.2f}"
                      f" (${d['sent_to_own_usd']:,.2f} to its own wallets)"]
        return "\n".join(lines)
    host_of = {a: h for h, addrs in by_host.items() for a in addrs}
    rows = sorted(data.items(), key=lambda kv: -kv[1]["income_usd"])[:limit]
    lines.append(f"{'host':<34}{'income':>10}{'payers':>8}{'outside':>9}{'own':>6}{'round':>7}{'top':>6}{'sent':>6}")
    for a, d in rows:
        lines.append(f"{(host_of.get(a) or a)[:33]:<34}{d['income_usd']:>10,.2f}{d['outside_payers']:>8}"
                     f"{d['outside_share']:>9.0%}{d['own_share']:>6.0%}{d['round_trip_share']:>7.0%}"
                     f"{d['top_payer_share']:>6.0%}{d['sent_out']:>6}")
    return "\n".join(lines)
