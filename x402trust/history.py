"""History the board used to throw away, kept from now on.

The probes table has always been append-only. Other tables are rewritten in place each cycle, so what they said
yesterday was lost. These keep it, mostly with SQLite triggers so every crawler and scorer is covered without
changing how they write:

  listing_history   every change to what a listing advertises (wallet, network, asset, price, method, name,
                    description), every new listing, and every drop out of / return to a catalog. Starts with a
                    one-time 'baseline' row per endpoint holding the listing as it stood.
  scores_history    a row whenever an endpoint's grade or flags change: what the board was telling buyers, and when.
  chain_daily       per address and day, the on-chain payments counted, rolled up before the raw transfers expire
                    (chain.py, chain_sol.py).
  raw 402 answers   each probe's response status, headers and (capped) body, in DATA_DIR/raw/YYYY-MM-DD.jsonl.gz,
                    one JSON line per probe with the probe's row id. Outside the database so it stays small.

The payout-proof history lives with its table in payout.py (payout_history).
"""

import gzip
import json
import threading
from datetime import datetime, timezone

from . import config

LISTING_COLS = ("pay_to", "network", "asset", "listed_amount", "listed_usd", "method", "x402_version",
                "service_name", "description", "protocol", "source")
# The fields whose change counts as a change in what the listing advertises (not call counts or timestamps).
WATCHED = ("pay_to", "network", "asset", "listed_amount", "method", "x402_version", "service_name", "description")

_new_vals = ", ".join(f"NEW.{c}" for c in LISTING_COLS)
_changed = " OR ".join(f"OLD.{c} IS NOT NEW.{c}" for c in WATCHED)
NOW = "strftime('%Y-%m-%dT%H:%M:%SZ','now')"

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS listing_history (
    resource      TEXT NOT NULL,
    ts            TEXT NOT NULL,
    event         TEXT NOT NULL,      -- baseline | new | changed | delisted | relisted
    {", ".join(c + (" REAL" if c == "listed_usd" else " INTEGER" if c == "x402_version" else " TEXT") for c in LISTING_COLS)},
    catalog_json  TEXT                -- the raw listing (baseline, new, changed)
);
CREATE INDEX IF NOT EXISTS listing_history_resource ON listing_history (resource, ts);

CREATE TRIGGER IF NOT EXISTS listing_history_new AFTER INSERT ON endpoints BEGIN
    INSERT INTO listing_history (resource, ts, event, {", ".join(LISTING_COLS)}, catalog_json)
    VALUES (NEW.resource, COALESCE(NEW.first_seen, {NOW}), 'new', {_new_vals}, NEW.catalog_json);
END;
CREATE TRIGGER IF NOT EXISTS listing_history_changed AFTER UPDATE ON endpoints WHEN {_changed} BEGIN
    INSERT INTO listing_history (resource, ts, event, {", ".join(LISTING_COLS)}, catalog_json)
    VALUES (NEW.resource, COALESCE(NEW.last_seen, {NOW}), 'changed', {_new_vals}, NEW.catalog_json);
END;
CREATE TRIGGER IF NOT EXISTS listing_history_delisted AFTER UPDATE OF delisted ON endpoints
WHEN COALESCE(OLD.delisted, 0) IS NOT COALESCE(NEW.delisted, 0) BEGIN
    INSERT INTO listing_history (resource, ts, event, {", ".join(LISTING_COLS)})
    VALUES (NEW.resource, {NOW}, CASE WHEN NEW.delisted = 1 THEN 'delisted' ELSE 'relisted' END, {_new_vals});
END;

CREATE TABLE IF NOT EXISTS scores_history (
    resource    TEXT NOT NULL,
    ts          TEXT NOT NULL,        -- the cycle that first gave this grade and these flags
    grade       TEXT,
    score       INTEGER,
    uptime      REAL,
    uptime_30d  REAL,
    flags       TEXT                  -- JSON list, sorted
);
CREATE INDEX IF NOT EXISTS scores_history_resource ON scores_history (resource, ts);
CREATE TABLE IF NOT EXISTS scores_last (
    resource    TEXT PRIMARY KEY,
    grade       TEXT,
    flags       TEXT
);
CREATE TRIGGER IF NOT EXISTS scores_history_change AFTER INSERT ON scores
WHEN NOT EXISTS (SELECT 1 FROM scores_last l WHERE l.resource = NEW.resource AND l.grade IS NEW.grade
                 AND l.flags IS NEW.flags) BEGIN
    INSERT INTO scores_history VALUES (NEW.resource, NEW.computed_at, NEW.grade, NEW.score, NEW.uptime,
                                       NEW.uptime_30d, NEW.flags);
    INSERT OR REPLACE INTO scores_last VALUES (NEW.resource, NEW.grade, NEW.flags);
END;

CREATE TABLE IF NOT EXISTS chain_daily (
    chain       TEXT NOT NULL,        -- base | solana
    direction   TEXT NOT NULL,        -- in | out
    address     TEXT NOT NULL,        -- Base: the pay-to address; Solana: its USDC token account
    day         TEXT NOT NULL,        -- YYYY-MM-DD (UTC)
    payments    INTEGER NOT NULL,
    usdc        INTEGER NOT NULL,     -- atomic units (6 decimals)
    counterparties INTEGER,           -- distinct payers (in) or recipients (out)
    PRIMARY KEY (chain, direction, address, day)
);
"""


def migrate(conn):
    """Create the history tables, and on first use record each listing as it stands now ('baseline')."""
    conn.executescript(SCHEMA)
    if conn.execute("SELECT 1 FROM listing_history LIMIT 1").fetchone() is None:
        conn.execute(
            f"INSERT INTO listing_history (resource, ts, event, {', '.join(LISTING_COLS)}, catalog_json) "
            f"SELECT resource, COALESCE(last_seen, {NOW}), 'baseline', {', '.join(LISTING_COLS)}, catalog_json "
            "FROM endpoints")
        conn.commit()


def roll_up_base(conn, before_day):
    """Per-day totals of Base transfers on days before `before_day` (YYYY-MM-DD), kept before the rows expire.
    Only whole days are rolled up and the caller deletes whole days, so a day is never counted from part of it."""
    cut = f"{before_day}T00:00:00Z"
    conn.execute(
        "INSERT OR IGNORE INTO chain_daily SELECT 'base', 'in', to_addr, substr(ts,1,10), COUNT(*), SUM(value), "
        "COUNT(DISTINCT from_addr) FROM chain_transfers WHERE ts < ? GROUP BY to_addr, substr(ts,1,10)", (cut,))
    conn.execute(
        "INSERT OR IGNORE INTO chain_daily SELECT 'base', 'out', from_addr, substr(ts,1,10), COUNT(*), SUM(value), "
        "COUNT(DISTINCT to_addr) FROM chain_outgoing WHERE ts < ? GROUP BY from_addr, substr(ts,1,10)", (cut,))
    return cut


def roll_up_sol(conn, before_day):
    cut = f"{before_day}T00:00:00Z"
    conn.execute(
        "INSERT OR IGNORE INTO chain_daily SELECT 'solana', 'in', account, substr(ts,1,10), COUNT(*), SUM(value), "
        "COUNT(DISTINCT from_owner) FROM sol_txs WHERE ts < ? AND value > 0 GROUP BY account, substr(ts,1,10)",
        (cut,))
    return cut


# ---- raw 402 answers -------------------------------------------------------------------------------------

BODY_CAP_402 = 16384     # a 402's body carries the terms (x402 v1); keep it whole up to this
BODY_CAP_OTHER = 1024    # anything else: enough to see what it was
DROP_HEADERS = {"set-cookie", "cookie", "authorization"}


def keep_raw():
    return config.KEEP_RAW


def raw_record(status, headers, body):
    """The part of a response worth keeping: status, headers (no cookies), and a capped body."""
    cap = BODY_CAP_402 if status == 402 or (status and 200 <= status < 300) else BODY_CAP_OTHER
    b = body or b""
    return {
        "status": status,
        "headers": [[k, (v or "")[:4096]] for k, v in (headers or []) if k.lower() not in DROP_HEADERS],
        "body": b[:cap].decode("utf-8", errors="replace"),
        "body_bytes": len(b),
    }


class RawWriter:
    """Appends one JSON line per probe to DATA_DIR/raw/<UTC day>.jsonl.gz. Each open/close adds a gzip member;
    gzip readers (zcat, Python's gzip) read the members as one stream."""

    def __init__(self, directory=None):
        self.dir = directory or (config.DATA_DIR / "raw")
        self.lock = threading.Lock()
        self.day = None
        self.fh = None
        self.count = 0

    def write(self, probe_id, result, raw):
        if raw is None:
            return
        day = (result.get("ts") or datetime.now(timezone.utc).strftime("%Y-%m-%dT"))[:10]
        line = json.dumps({"id": probe_id, "resource": result.get("resource"), "ts": result.get("ts"),
                           "outcome": result.get("outcome"), **raw}, separators=(",", ":"))
        with self.lock:
            if day != self.day:
                self.close()
                self.dir.mkdir(parents=True, exist_ok=True)
                self.fh = gzip.open(self.dir / f"{day}.jsonl.gz", "at", encoding="utf-8")
                self.day = day
            self.fh.write(line + "\n")
            self.count += 1

    def close(self):
        if self.fh:
            self.fh.close()
            self.fh = None
            self.day = None
