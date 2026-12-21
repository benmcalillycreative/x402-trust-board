"""vet402's record of whether paid calls were delivered.

vet402 (vet402.com) watches paid x402 calls and publishes, per endpoint, how many paid attempts it saw in
the last 30 days, how many were delivered, and how many settled with nothing delivered. The feed is
CC BY 4.0, credit to vet402. The board reads it once a day and keeps only rows for endpoints it lists.

It is shown beside each endpoint's grade, labelled as vet402's, and never counted in it: one or two
paid calls prove little either way, and the board can't see the calls vet402 counted. A failed read
keeps the last good read for up to three days, then shows nothing rather than a stale record.
"""

import json
import re
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

from . import config, db, netguard
from .teppi import norm_url

SITE = "https://vet402.com"
FEED_PATH = "/api/v1/delivery/sellers.json"
READ_EVERY_HOURS = 20
STALE_AFTER_DAYS = 3
MAX_PAGES = 25
PAGE_MAX_BYTES = 20_000_000
TIMEOUT = 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS vet402_delivery (
    url              TEXT PRIMARY KEY,  -- normalized (teppi.norm_url)
    attempts         INTEGER NOT NULL,  -- paid attempts vet402 saw, 30 days
    delivered        INTEGER NOT NULL,
    not_delivered    INTEGER NOT NULL,  -- settled, nothing delivered
    last_delivered   TEXT,
    record_url       TEXT,
    last_seen        TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vet402_reads (
    id       INTEGER PRIMARY KEY CHECK (id = 1),
    read_at  TEXT NOT NULL,
    ok_at    TEXT,
    note     TEXT
);
"""

_RECORD = re.compile(r"^https://vet402\.com/[A-Za-z0-9/_.:-]{1,200}$")
_TIME = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z$")


def _int(x):
    try:
        n = int(x)
    except (TypeError, ValueError):
        return 0
    return max(0, min(n, 10_000_000))


def parse_row(d):
    """One feed row -> (norm url, record) or None. Anything malformed is skipped."""
    if not isinstance(d, dict):
        return None
    url = norm_url(d.get("url"))
    if not url:
        return None
    attempts, delivered, nd = _int(d.get("paid_attempts_30d")), _int(d.get("delivered_30d")), \
        _int(d.get("settled_not_delivered_30d"))
    if delivered > attempts or nd > attempts:
        return None
    rec = d.get("record_url")
    last = d.get("last_delivered_at_30d")
    return url, {"attempts": attempts, "delivered": delivered, "not_delivered": nd,
                 "last_delivered": last if isinstance(last, str) and _TIME.match(last) else None,
                 "record_url": rec if isinstance(rec, str) and _RECORD.match(rec) else None}


def merge(a, b):
    """The same URL can be listed per method or network: add the counts, keep the busiest row's record."""
    if not a:
        return dict(b)
    out = {k: a[k] + b[k] for k in ("attempts", "delivered", "not_delivered")}
    out["last_delivered"] = max([x for x in (a["last_delivered"], b["last_delivered"]) if x], default=None)
    out["record_url"] = (b if b["attempts"] > a["attempts"] else a)["record_url"] or a["record_url"] or b["record_url"]
    return out


def _page(origin, cursor):
    url = f"{origin}{FEED_PATH}" + (f"?cursor={urllib.parse.quote(cursor, safe='')}" if cursor else "")
    netguard.check_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        body = resp.read(PAGE_MAX_BYTES + 1)
    if len(body) > PAGE_MAX_BYTES:
        raise ValueError("page larger than expected")
    return json.loads(body.decode("utf-8", "replace"))


def run(conn=None, log=print, now=None, origin=None, urls=None, fetch=None):
    """Read vet402's feed once a day and keep the rows for endpoints the board lists."""
    conn = conn or db.connect()
    conn.executescript(SCHEMA)
    now = now or datetime.now(timezone.utc)
    ts = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    last = conn.execute("SELECT read_at FROM vet402_reads WHERE id = 1").fetchone()
    if last and last[0] >= (now - timedelta(hours=READ_EVERY_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ"):
        return {"read": False}
    if urls is None:
        urls = [r[0] for r in conn.execute("SELECT resource FROM endpoints WHERE COALESCE(delisted, 0) = 0")]
    wanted = {u for u in (norm_url(x) for x in urls) if u}
    fetch = fetch or (lambda cursor: _page(origin or config.VET402_ORIGIN, cursor))
    found, rows, cursor = {}, 0, None
    try:
        for _ in range(MAX_PAGES):
            page = fetch(cursor)
            if not isinstance(page, dict) or not isinstance(page.get("rows"), list):
                raise ValueError("unexpected feed shape")
            for d in page["rows"]:
                rows += 1
                hit = parse_row(d)
                if hit and hit[0] in wanted:
                    found[hit[0]] = merge(found.get(hit[0]), hit[1])
            cursor = page.get("next_cursor")
            if not cursor or not isinstance(cursor, str):
                break
        if not rows:
            raise ValueError("empty feed")
    except Exception as exc:
        conn.execute("INSERT INTO vet402_reads (id, read_at, note) VALUES (1, ?, ?) "
                     "ON CONFLICT(id) DO UPDATE SET read_at = excluded.read_at, note = excluded.note",
                     (ts, f"read failed: {str(exc)[:120]}"))
        conn.commit()
        log(f"vet402 delivery: read failed ({exc}); keeping the last good read")
        return {"read": False, "error": str(exc)}
    conn.execute("DELETE FROM vet402_delivery")
    conn.executemany("INSERT INTO vet402_delivery VALUES (?,?,?,?,?,?,?)",
                     [(k, r["attempts"], r["delivered"], r["not_delivered"], r["last_delivered"], r["record_url"], ts)
                      for k, r in found.items()])
    conn.execute("INSERT INTO vet402_reads (id, read_at, ok_at, note) VALUES (1, ?, ?, ?) "
                 "ON CONFLICT(id) DO UPDATE SET read_at = excluded.read_at, ok_at = excluded.ok_at, note = excluded.note",
                 (ts, ts, f"{rows} rows, {len(found)} board endpoints"))
    conn.commit()
    log(f"vet402 delivery: {rows:,} rows, {len(found):,} match board endpoints")
    return {"read": True, "rows": rows, "matched": len(found)}


def load(conn, now=None):
    """{norm url: record} from the last good read, or {} once it's stale."""
    conn.executescript(SCHEMA)
    now = now or datetime.now(timezone.utc)
    ok = conn.execute("SELECT ok_at FROM vet402_reads WHERE id = 1").fetchone()
    if not ok or not ok[0] or ok[0] < (now - timedelta(days=STALE_AFTER_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ"):
        return {}
    return {url: {"attempts": a, "delivered": d, "not_delivered": nd, "last_delivered": ld, "record_url": rec}
            for url, a, d, nd, ld, rec, _ in conn.execute("SELECT * FROM vet402_delivery")}


def summary(rec):
    """Short text: 'delivered 3 of 3 paid calls; last delivered 2026-12-14' or '... 1 settled with nothing delivered'.
    Counts only, never a rate: almost every URL has one or two paid calls in 30 days."""
    if not rec or not rec.get("attempts"):
        return None
    n, d, nd = rec["attempts"], rec["delivered"], rec["not_delivered"]
    calls = f"{n:,} paid call{'s' if n != 1 else ''}"
    text = f"delivered {d:,} of {calls}"
    if nd:
        text += f"; {nd:,} settled with nothing delivered"
    last = rec.get("last_delivered")
    if d and last:   # vet402's suggestion: with so few calls, the last delivery says more than a rate would
        text += f"; last delivered {last[:10]}"
    return text
