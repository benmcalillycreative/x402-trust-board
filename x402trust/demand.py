"""Which sellers agents are checking, read from the check API (hosts only, with ALERTS_TOKEN).

Two uses:
    - Hosts agents ask about that the board has never seen are read for their own /.well-known/x402
      manifest (crawl_self), so a seller found by an agent can join the board without any catalog.
    - DATA_DIR/private/demand.json lists the most-checked sellers for the owner. It isn't published.
"""

import json
import urllib.request
from urllib.parse import urlsplit

from . import config, db

SCHEMA = """
CREATE TABLE IF NOT EXISTS demand (
    day      TEXT NOT NULL,
    host     TEXT NOT NULL,
    known    INTEGER NOT NULL,   -- 1 if the board had the seller when the agent asked
    checks   INTEGER NOT NULL,
    PRIMARY KEY (day, host)
);
"""


def enabled():
    return bool(config.API_URL and config.ALERTS_TOKEN)


def fetch():
    req = urllib.request.Request(f"{config.API_URL}/v1/demand", headers={
        "Authorization": f"Bearer {config.ALERTS_TOKEN}", "User-Agent": config.USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read() or b"{}")


def store(conn, data):
    conn.executescript(SCHEMA)
    rows = 0
    for d in data.get("days") or []:
        day = str(d.get("day", ""))[:10]
        for known, field in ((1, "checked"), (0, "unknown")):
            for host, n in (d.get(field) or {}).items():
                conn.execute("INSERT OR REPLACE INTO demand VALUES (?,?,?,?)", (day, str(host).lower()[:260], known, int(n)))
                rows += 1
    conn.commit()
    return rows


def unknown_origins(conn):
    """https:// origins of hosts agents asked about that the board doesn't track yet."""
    conn.executescript(SCHEMA)
    tracked = {urlsplit(r).netloc.lower() for (r,) in conn.execute("SELECT resource FROM endpoints")}
    hosts = {h for (h,) in conn.execute("SELECT DISTINCT host FROM demand WHERE known = 0")}
    return sorted(f"https://{h}" for h in hosts if h and h not in tracked)


def write_private(conn, path=None):
    path = path or config.DATA_DIR / "private" / "demand.json"
    conn.executescript(SCHEMA)
    top = [{"host": h, "checks": n} for h, n in conn.execute(
        "SELECT host, SUM(checks) FROM demand WHERE day >= date('now','-30 day') GROUP BY host ORDER BY 2 DESC LIMIT 200")]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"generated_at": db.now(), "last_30_days": top,
                                "note": "Private. Checks agents ran before paying, per seller host. Not published."}, indent=2))
    return top


def run(conn=None, log=print):
    if not enabled():
        return {"read": False}
    conn = conn or db.connect()
    rows = store(conn, fetch())
    top = write_private(conn)
    new = unknown_origins(conn)
    log(f"Demand: {rows} host-days from the API; {len(top)} sellers checked in 30 days; {len(new)} unknown hosts to read")
    return {"read": True, "rows": rows, "unknown": len(new)}
