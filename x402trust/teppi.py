"""Teppi's record of payout addresses that kept payments for nothing usable.

Teppi (teppi.xyz) pays for calls and checks what comes back. Its list at /v1/policy/payouts names the
payout addresses where paid calls settled with nothing usable returned, with the evidence on Teppi's
side. The board reads the plain form once a day and shows a match on the seller's page and in its JSON,
next to the board's own grade and never inside it. The grade stays what the board measures; Teppi keeps
its grades to calls it paid for in the same way. If the two disagree, both stay visible.

A failed read keeps the last good list for up to three days, then shows nothing rather than a stale list.

Teppi's market index (/v1/trust/index, Teppi's own suggestion instead of calling /v1/check per endpoint)
is read the same way, once a day: one ndjson line per listed endpoint with Teppi's tier, how many paid
calls it rests on, its defects and the path of its signed scorecard. Only lines for endpoints the board
lists are kept. They are shown beside each endpoint's grade, labelled as Teppi's, and never counted in it.
The index lines aren't signed; the linked scorecard is (teppi-client's verifyScorecard checks it).

Every seller page also links each Base payout address to Teppi's page for it. Teppi opens a page for any
Base address and says plainly when it has measured nothing there, so a link is never a verdict.
"""

import json

import re
import urllib.request
from datetime import datetime, timedelta, timezone

from . import config, db, netguard

SITE = "https://teppi.xyz"
API = "https://api.teppi.xyz"
READ_EVERY_HOURS = 20
STALE_AFTER_DAYS = 3
MAX_ADDRESSES = 20000
INDEX_MAX_BYTES = 400_000_000   # about 134k lines today; a runaway file stops here
INDEX_TIMEOUT = 120
BASE_NETWORKS = {"eip155:8453", "base"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS teppi_kept (
    address     TEXT PRIMARY KEY,   -- as Teppi wrote it (Solana addresses are case-sensitive)
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS teppi_index (
    url           TEXT PRIMARY KEY, -- normalized (see norm_url)
    tier          TEXT,
    band          TEXT,
    sample_count  INTEGER,
    defects       TEXT,             -- JSON list of short codes, as Teppi names them
    card          TEXT,             -- path of Teppi's signed scorecard, /v1/trust/<cap_id>
    last_seen     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS teppi_index_reads (
    id       INTEGER PRIMARY KEY CHECK (id = 1),
    read_at  TEXT NOT NULL,
    ok_at    TEXT,
    note     TEXT
);
CREATE TABLE IF NOT EXISTS teppi_reads (
    id       INTEGER PRIMARY KEY CHECK (id = 1),
    read_at  TEXT NOT NULL,        -- last attempt
    ok_at    TEXT,                 -- last successful read
    note     TEXT
);
"""

_WORD = re.compile(r"[^A-Za-z0-9 _.+:-]")
_CARD = re.compile(r"^/v1/trust/[A-Za-z0-9_.:-]{1,128}$")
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


def is_base(address, network):
    """Teppi has a page for every Base address."""
    return bool(address) and bool(re.fullmatch(r"0x[0-9a-fA-F]{40}", address)) and \
        str(network or "").lower() in BASE_NETWORKS


# --- Teppi's market index -------------------------------------------------------------------------

def norm_url(url):
    """Same endpoint, same key: lower-case scheme and host, no trailing slash, query kept."""
    try:
        from urllib.parse import urlsplit, urlunsplit
        u = urlsplit(str(url).strip())
        if u.scheme not in ("http", "https") or not u.netloc:
            return None
        path = u.path.rstrip("/") or "/"
        return urlunsplit((u.scheme.lower(), u.netloc.lower(), path, u.query, ""))
    except Exception:
        return None


def _word(x, n=32):
    """Outside text, shortened to something safe to show: letters, digits and a little punctuation."""
    if x is None or isinstance(x, (dict, list)):
        return None
    t = _WORD.sub("", str(x)).strip()[:n]
    return t or None


def _defects(x):
    out = []
    for d in (x if isinstance(x, list) else [x] if x else []):
        if isinstance(d, dict):
            d = d.get("code") or d.get("id") or d.get("name") or d.get("type")
        w = _word(d, 40)
        if w and w not in out:
            out.append(w)
        if len(out) >= 8:
            break
    return out


def parse_index_line(line):
    """One index line -> (norm url, record) or None. Anything malformed is skipped."""
    try:
        d = json.loads(line)
    except Exception:
        return None
    if not isinstance(d, dict):
        return None
    url = norm_url(d.get("url"))
    if not url:
        return None
    try:
        n = int(d.get("sample_count") or 0)
    except (TypeError, ValueError):
        n = 0
    card = d.get("card") if isinstance(d.get("card"), str) and _CARD.match(d.get("card")) else None
    return url, {"tier": _word(d.get("tier")), "band": _word(d.get("band")), "sample_count": max(0, n),
                 "defects": _defects(d.get("defects")), "card": card}


def run_index(conn=None, log=print, now=None, origin=None, urls=None):
    """Read Teppi's index once a day and keep the lines for endpoints the board lists."""
    conn = conn or db.connect()
    conn.executescript(SCHEMA)
    now = now or datetime.now(timezone.utc)
    ts = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    last = conn.execute("SELECT read_at FROM teppi_index_reads WHERE id = 1").fetchone()
    if last and last[0] >= (now - timedelta(hours=READ_EVERY_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ"):
        return {"read": False}
    if urls is None:
        urls = [r[0] for r in conn.execute("SELECT resource FROM endpoints WHERE COALESCE(delisted, 0) = 0")]
    wanted = {u for u in (norm_url(x) for x in urls) if u}
    url = f"{origin or config.TEPPI_ORIGIN}/v1/trust/index"
    found, lines = {}, 0
    try:
        netguard.check_url(url)
        req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT, "Accept": "application/x-ndjson"})
        with urllib.request.urlopen(req, timeout=INDEX_TIMEOUT) as resp:
            got = 0
            for raw in resp:
                got += len(raw)
                if got > INDEX_MAX_BYTES:
                    raise ValueError("index larger than expected")
                lines += 1
                hit = parse_index_line(raw.decode("utf-8", "replace"))
                if not hit or hit[0] not in wanted:
                    continue
                key, rec = hit
                # The same URL can be listed for more than one method: keep the best-measured line.
                if key not in found or rec["sample_count"] > found[key]["sample_count"]:
                    found[key] = rec
        if not lines:
            raise ValueError("empty index")
    except Exception as exc:
        conn.execute("INSERT INTO teppi_index_reads (id, read_at, note) VALUES (1, ?, ?) "
                     "ON CONFLICT(id) DO UPDATE SET read_at = excluded.read_at, note = excluded.note",
                     (ts, f"read failed: {str(exc)[:120]}"))
        conn.commit()
        log(f"Teppi index: read failed ({exc}); keeping the last good read")
        return {"read": False, "error": str(exc)}
    conn.execute("DELETE FROM teppi_index")
    conn.executemany("INSERT INTO teppi_index VALUES (?,?,?,?,?,?,?)",
                     [(k, r["tier"], r["band"], r["sample_count"], json.dumps(r["defects"]), r["card"], ts)
                      for k, r in found.items()])
    conn.execute("INSERT INTO teppi_index_reads (id, read_at, ok_at, note) VALUES (1, ?, ?, ?) "
                 "ON CONFLICT(id) DO UPDATE SET read_at = excluded.read_at, ok_at = excluded.ok_at, note = excluded.note",
                 (ts, ts, f"{lines} lines, {len(found)} board endpoints"))
    conn.commit()
    log(f"Teppi index: {lines:,} lines, {len(found):,} match board endpoints")
    return {"read": True, "lines": lines, "matched": len(found)}


def load_index(conn, now=None):
    """{norm url: record} from the last good read, or {} once it's stale."""
    conn.executescript(SCHEMA)
    now = now or datetime.now(timezone.utc)
    ok = conn.execute("SELECT ok_at FROM teppi_index_reads WHERE id = 1").fetchone()
    if not ok or not ok[0] or ok[0] < (now - timedelta(days=STALE_AFTER_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ"):
        return {}
    out = {}
    for url, tier, band, n, defects, card, _ in conn.execute("SELECT * FROM teppi_index"):
        try:
            d = json.loads(defects or "[]")
        except Exception:
            d = []
        out[url] = {"tier": tier, "band": band, "sample_count": n or 0, "defects": d, "card": card,
                    "scorecard": card_url(card)}
    return out


def card_url(card):
    return f"{API}{card}" if card and _CARD.match(card) else None


def summary(rec):
    """Short text for one endpoint: 'tier A, 12 paid calls, 1 defect'."""
    if not rec:
        return None
    n = rec.get("sample_count") or 0
    if not n:
        return "listed, no paid calls yet"
    parts = [f"tier {rec['tier']}"] if rec.get("tier") else []
    parts.append(f"{n:,} paid call{'s' if n != 1 else ''}")
    d = rec.get("defects") or []
    if d:
        parts.append(", ".join(d[:3]) + (f" +{len(d) - 3}" if len(d) > 3 else ""))
    return ", ".join(parts)
