"""What sits behind each payout address on Base, and when that changes.

A payTo can stay the same while the code behind it changes: an EIP-7702 account can point its
delegation at new code, and an upgradeable contract can swap its implementation. Either way the
address a buyer pinned still matches, but what controls the money is new. The board reads each
address's code with eth_getCode about once a day and keeps:

  payto_code          the current reading per address: kind (account | eip7702 | contract), the
                      7702 delegate, a hash of the code, when first seen, last checked, last changed
  payto_code_history  one row per address per distinct reading, so a change keeps what came before

A plain account (no code) is the common case and nothing is wrong with code either: many payout
wallets are smart accounts. What the board reports is a change, as information on the endpoints
that quote the address. Proxies that upgrade behind an unchanged contract (their code is the same
small forwarder) aren't seen by this; that needs reading implementation slots and is left for later.
"""

import hashlib
import time
from datetime import datetime, timedelta, timezone

from . import chain, db

SCHEMA = """
CREATE TABLE IF NOT EXISTS payto_code (
    address TEXT PRIMARY KEY, kind TEXT, delegate TEXT, code_hash TEXT,
    first_seen TEXT, checked_at TEXT, changed_at TEXT
);
CREATE TABLE IF NOT EXISTS payto_code_history (
    address TEXT, ts TEXT, kind TEXT, delegate TEXT, code_hash TEXT,
    PRIMARY KEY (address, ts)
);
"""

RECHECK_HOURS = 20          # about once a day per address
RECENT_DAYS = 7             # how long a change shows on the board
BUDGET_SECONDS = 180        # per cycle; a slow public RPC just means the round finishes next cycle
DELEGATION_PREFIX = "0xef0100"  # EIP-7702: 0xef0100 || 20-byte delegate address


def classify(code):
    """(kind, delegate, code_hash) for the hex code eth_getCode returned."""
    code = (code or "0x").lower()
    if code in ("0x", "0x0", ""):
        return "account", None, None
    if code.startswith(DELEGATION_PREFIX) and len(code) == 2 + 6 + 40:
        return "eip7702", "0x" + code[8:], None
    return "contract", None, hashlib.sha256(bytes.fromhex(code[2:])).hexdigest()


def _due(conn, addresses, now):
    cutoff = (now - timedelta(hours=RECHECK_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fresh = {a for (a,) in conn.execute("SELECT address FROM payto_code WHERE checked_at >= ?", (cutoff,))}
    never = [a for a in addresses if a not in fresh and not conn.execute(
        "SELECT 1 FROM payto_code WHERE address=?", (a,)).fetchone()]
    stale = [a for a in addresses if a not in fresh and a not in never]
    return never + stale  # addresses never read go first


def record(conn, address, code, ts=None):
    """Store one reading. Returns the previous (kind, delegate, code_hash) if this is a change, else None."""
    conn.executescript(SCHEMA)
    ts = ts or db.now()
    kind, delegate, h = classify(code)
    row = conn.execute("SELECT kind, delegate, code_hash FROM payto_code WHERE address=?", (address,)).fetchone()
    if row is None:
        conn.execute("INSERT INTO payto_code VALUES (?,?,?,?,?,?,NULL)", (address, kind, delegate, h, ts, ts))
        conn.execute("INSERT OR IGNORE INTO payto_code_history VALUES (?,?,?,?,?)", (address, ts, kind, delegate, h))
        return None
    before = (row[0], row[1], row[2])
    if before == (kind, delegate, h):
        conn.execute("UPDATE payto_code SET checked_at=? WHERE address=?", (ts, address))
        return None
    conn.execute("UPDATE payto_code SET kind=?, delegate=?, code_hash=?, checked_at=?, changed_at=? WHERE address=?",
                 (kind, delegate, h, ts, ts, address))
    conn.execute("INSERT OR IGNORE INTO payto_code_history VALUES (?,?,?,?,?)", (address, ts, kind, delegate, h))
    return before


def run(conn=None, log=print, budget_seconds=BUDGET_SECONDS, read=None):
    """Read the code behind every Base payout address that's due. `read` is for tests."""
    conn = conn or db.connect()
    conn.executescript(SCHEMA)
    read = read or (lambda a: chain.rpc("eth_getCode", [a, "latest"]))
    due = _due(conn, chain.tracked_addresses(conn), datetime.now(timezone.utc))
    started, done, changed = time.monotonic(), 0, 0
    for address in due:
        if time.monotonic() - started > budget_seconds:
            break
        try:
            code = read(address)
        except chain.RateLimited:
            break  # progress is saved; carry on next cycle
        except Exception:
            continue
        if record(conn, address, code) is not None:
            changed += 1
        done += 1
        if done % 100 == 0:
            conn.commit()
    conn.commit()
    if due:
        log(f"Payout address code: read {done:,} of {len(due):,} due; {changed:,} changed")
    return changed


def recent_changes(conn, days=RECENT_DAYS):
    """{address: {"at", "now": (kind, delegate), "before": (kind, delegate)}} for changes in the last `days`."""
    try:
        conn.executescript(SCHEMA)
    except Exception:
        return {}
    since = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = {}
    for address, kind, delegate, changed_at in conn.execute(
            "SELECT address, kind, delegate, changed_at FROM payto_code WHERE changed_at >= ?", (since,)):
        prev = conn.execute(
            "SELECT kind, delegate FROM payto_code_history WHERE address=? AND ts < ? ORDER BY ts DESC LIMIT 1",
            (address, changed_at)).fetchone()
        out[address] = {"at": changed_at, "now": (kind, delegate), "before": tuple(prev) if prev else (None, None)}
    return out
