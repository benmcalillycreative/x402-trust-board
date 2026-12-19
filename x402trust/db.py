"""SQLite storage. One file, no server."""

import json
import sqlite3
from datetime import datetime, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS endpoints (
    resource            TEXT PRIMARY KEY,
    host                TEXT,
    first_seen          TEXT NOT NULL,
    last_seen           TEXT NOT NULL,      -- last time it appeared in a catalog crawl
    delisted            INTEGER DEFAULT 0,  -- 1 if it dropped out of the catalog
    description         TEXT,
    service_name        TEXT,
    tags                TEXT,               -- JSON list
    x402_version        INTEGER,
    method              TEXT,
    network             TEXT,
    asset               TEXT,
    pay_to              TEXT,
    listed_amount       TEXT,               -- atomic units, as listed in the catalog
    listed_usd          REAL,
    curated             INTEGER DEFAULT 0,
    l30_calls           INTEGER,
    l30_payers          INTEGER,
    last_called_at      TEXT,
    catalog_json        TEXT,               -- the raw catalog entry, for later re-analysis
    protocol            TEXT DEFAULT 'x402' -- x402 (Coinbase Bazaar) | mpp (MPP directory) | l402 (402 Index)
);

CREATE TABLE IF NOT EXISTS probes (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    resource            TEXT NOT NULL,
    ts                  TEXT NOT NULL,
    outcome             TEXT NOT NULL,      -- healthy | free | broken_402 | http_error | unreachable | blocked
    status_code         INTEGER,
    latency_ms          INTEGER,
    protocol            TEXT,               -- v1 | v2 | mpp | l402 | none
    quoted_amount       TEXT,
    quoted_usd          REAL,
    quoted_network      TEXT,
    quoted_asset        TEXT,
    quoted_pay_to       TEXT,
    payto_matches       INTEGER,            -- 1/0/NULL vs. catalog listing
    price_matches       INTEGER,            -- 1/0/NULL vs. catalog listing
    error               TEXT
);
CREATE INDEX IF NOT EXISTS probes_resource_ts ON probes(resource, ts);

CREATE TABLE IF NOT EXISTS crawls (
    ts                  TEXT PRIMARY KEY,
    total_reported      INTEGER,
    fetched             INTEGER,
    new_endpoints       INTEGER,
    delisted            INTEGER
);

CREATE TABLE IF NOT EXISTS scores (
    resource            TEXT PRIMARY KEY,
    computed_at         TEXT NOT NULL,
    probes              INTEGER,
    uptime              REAL,
    p50_latency_ms      INTEGER,
    score               INTEGER,
    grade               TEXT,
    flags               TEXT,               -- JSON list
    uptime_30d          REAL,               -- share of counted checks that answered, last AVAILABILITY_DAYS
    probes_30d          INTEGER,
    history_days        INTEGER,            -- days of check history inside that window
    answers             TEXT                -- the protocol its live 402 actually uses: x402 | mpp | l402
);
"""


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path=None) -> sqlite3.Connection:
    path = path or config.DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    from . import history  # needs the migrated endpoint columns (protocol, source)
    history.migrate(conn)
    return conn


def _migrate(conn):
    """Add columns introduced after a database was first created."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(endpoints)")}
    if "protocol" not in cols:  # v0.7: endpoints from more than one catalog
        conn.execute("ALTER TABLE endpoints ADD COLUMN protocol TEXT DEFAULT 'x402'")
        conn.commit()
    if "source" not in cols:  # v0.9.4: x402 listings from Circle's marketplace as well as the Bazaar
        conn.execute("ALTER TABLE endpoints ADD COLUMN source TEXT DEFAULT 'bazaar'")
        conn.execute("ALTER TABLE endpoints ADD COLUMN circle_seen TEXT")
        conn.commit()
    scols = {r[1] for r in conn.execute("PRAGMA table_info(scores)")}
    if scols and "uptime_30d" not in scols:  # v0.10: 30-day availability next to Coinbase's 99% bar
        conn.execute("ALTER TABLE scores ADD COLUMN uptime_30d REAL")
        conn.execute("ALTER TABLE scores ADD COLUMN probes_30d INTEGER")
        conn.execute("ALTER TABLE scores ADD COLUMN history_days INTEGER")
        conn.commit()
    scols = {r[1] for r in conn.execute("PRAGMA table_info(scores)")}
    if scols and "answers" not in scols:  # a directory can list an endpoint under one protocol while it answers in another
        conn.execute("ALTER TABLE scores ADD COLUMN answers TEXT")
        conn.commit()
    pcols = {r[1] for r in conn.execute("PRAGMA table_info(probes)")}
    if "quoted_example" not in pcols:  # v0.9.4: the seller marked the quoted offer as an example
        conn.execute("ALTER TABLE probes ADD COLUMN quoted_example INTEGER")
        conn.commit()
    if "smaller_amount" not in pcols:  # a POST listing's quote for a smaller request, same payee or not
        conn.execute("ALTER TABLE probes ADD COLUMN smaller_amount TEXT")
        conn.execute("ALTER TABLE probes ADD COLUMN smaller_pay_to TEXT")
        conn.commit()


def dumps(value) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)
