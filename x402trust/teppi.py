"""Teppi's record of payout addresses that kept payments for nothing usable.

Teppi (teppi.xyz) pays for calls and checks what comes back. Its list at /v1/policy/payouts names the
payout addresses where paid calls settled with nothing usable returned, with the evidence on Teppi's
side. The board reads the plain form once a day and shows a match on the seller's page and in its JSON,
next to the board's own grade and never inside it. The grade stays what the board measures; Teppi keeps
its grades to calls it paid for in the same way. If the two disagree, both stay visible.

A failed read keeps the last good list for up to three days, then shows nothing rather than a stale list.
"""

import re
import urllib.request
from datetime import datetime, timedelta, timezone

from . import config, db, netguard

SITE = "https://teppi.xyz"
READ_EVERY_HOURS = 20
STALE_AFTER_DAYS = 3
MAX_ADDRESSES = 20000

SCHEMA = """
CREATE TABLE IF NOT EXISTS teppi_kept (
    address     TEXT PRIMARY KEY,   -- as Teppi wrote it (Solana addresses are case-sensitive)
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS teppi_reads (
    id       INTEGER PRIMARY KEY CHECK (id = 1),
    read_at  TEXT NOT NULL,        -- last attempt
    ok_at    TEXT,                 -- last successful read
    note     TEXT
);
"""

_ADDRESS = re.compile(r"^(0x[0-9a-fA-F]{40}|[1-9A-HJ-NP-Za-km-z]{32,44})$")


def parse(text):
    """Addresses in the plain list: one per line (any whitespace), anything else ignored."""
    out = []
    for token in (text or "").split():
        if _ADDRESS.match(token) and token not in out:
            out.append(token)
        if len(out) >= MAX_ADDRESSES:
            break
    return out


def fetch(origin=None):
    url = f"{origin or config.TEPPI_ORIGIN}/v1/policy/payouts?format=plain"
    netguard.check_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT, "Accept": "text/plain"})
    with urllib.request.urlopen(req, timeout=config.PROBE_TIMEOUT) as resp:
        return parse(resp.read(2_000_000).decode("utf-8", "replace"))


def run(conn=None, log=print, now=None, origin=None):
    conn = conn or db.connect()
    conn.executescript(SCHEMA)
    now = now or datetime.now(timezone.utc)
    ts = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    last = conn.execute("SELECT read_at FROM teppi_reads WHERE id = 1").fetchone()
    if last and last[0] >= (now - timedelta(hours=READ_EVERY_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ"):
        return {"read": False}
    try:
        addresses = fetch(origin)
    except Exception as exc:
        conn.execute("INSERT INTO teppi_reads (id, read_at, note) VALUES (1, ?, ?) "
                     "ON CONFLICT(id) DO UPDATE SET read_at = excluded.read_at, note = excluded.note",
                     (ts, f"read failed: {str(exc)[:120]}"))
        conn.commit()
        log(f"Teppi payout list: read failed ({exc}); keeping the last good list")
        return {"read": False, "error": str(exc)}
    for a in addresses:
        conn.execute("INSERT INTO teppi_kept VALUES (?,?,?) ON CONFLICT(address) DO UPDATE SET last_seen = excluded.last_seen",
                     (a, ts, ts))
    # Off Teppi's list means Teppi no longer holds it against the address.
    conn.execute("DELETE FROM teppi_kept WHERE last_seen < ?", (ts,))
    conn.execute("INSERT INTO teppi_reads (id, read_at, ok_at, note) VALUES (1, ?, ?, ?) "
                 "ON CONFLICT(id) DO UPDATE SET read_at = excluded.read_at, ok_at = excluded.ok_at, note = excluded.note",
                 (ts, ts, f"{len(addresses)} addresses"))
    conn.commit()
    log(f"Teppi payout list: {len(addresses)} addresses")
    return {"read": True, "addresses": len(addresses)}


def load(conn, now=None):
    """{lower-case address: address as written} from the last good read, or {} once it's stale."""
    conn.executescript(SCHEMA)
    now = now or datetime.now(timezone.utc)
    ok = conn.execute("SELECT ok_at FROM teppi_reads WHERE id = 1").fetchone()
    if not ok or not ok[0] or ok[0] < (now - timedelta(days=STALE_AFTER_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ"):
        return {}
    return {a.lower(): a for (a,) in conn.execute("SELECT address FROM teppi_kept")}


def link(address):
    return f"{SITE}/seller/{address}"
