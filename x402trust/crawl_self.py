"""Endpoints that sellers list in their own manifest (/.well-known/x402), not only in a catalog.

Discovery is moving away from one central catalog: many sellers already publish a manifest on their
own domain, and some list more paid endpoints there than any catalog does, or stay up after a catalog
drops them. For every origin the board already knows, this reads the manifest and keeps the listed
resources on that same host (or a subdomain of it).

    - a resource no catalog lists is added with source='self'
    - a resource a catalog dropped, but the seller still lists, comes back as source='self'
    - a resource that's already tracked is left alone (its catalog data wins)
    - a 'self' row the seller stops listing is delisted after the same 36-hour grace the catalogs get

A manifest only names URLs. Price and pay-to come from each endpoint's live 402, as with MPP.
"""

import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from . import config, crawl, db, netguard

PATH = "/.well-known/x402"
MAX_PER_HOST = 100
CHECK_EVERY_HOURS = 20
MAX_ORIGINS_PER_RUN = 400   # spread the reading over cycles so one cycle never runs long

OPEN_ROUTE = re.compile(r"…|\.\.\.|\*|/:[A-Za-z_]|\{[A-Za-z_]+\}|<[A-Za-z_]+>")  # a route with a part left to fill in

SCHEMA = """
CREATE TABLE IF NOT EXISTS self_listed (
    resource   TEXT PRIMARY KEY,
    origin     TEXT NOT NULL,
    last_seen  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS self_checks (
    origin      TEXT PRIMARY KEY,
    checked_at  TEXT NOT NULL,
    listed      INTEGER NOT NULL,
    ok          INTEGER NOT NULL,   -- 1 if the host answered (a 404 counts: it lists nothing)
    note        TEXT
);
"""


def origins(conn):
    """Each distinct scheme://host[:port] the board tracks x402 endpoints on."""
    out = set()
    for (res,) in conn.execute(
            "SELECT resource FROM endpoints WHERE COALESCE(protocol,'x402')='x402'"):
        p = urlsplit(res or "")
        if p.scheme == "https" or (p.scheme == "http" and config.ALLOW_PRIVATE):
            out.add(f"{p.scheme}://{p.netloc.lower()}")
    # Sellers agents asked about that no catalog lists: their own manifest is the only way in.
    try:
        from .demand import unknown_origins
        out.update(unknown_origins(conn))
    except Exception:
        pass
    return sorted(out)


def due(conn, all_origins, now=None):
    now = now or datetime.now(timezone.utc)
    cutoff = (now - timedelta(hours=CHECK_EVERY_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    recent = {r[0] for r in conn.execute("SELECT origin FROM self_checks WHERE checked_at >= ?", (cutoff,))}
    return [o for o in all_origins if o not in recent]


def _same_site(url_host, origin_host):
    return url_host == origin_host or url_host.endswith("." + origin_host)


def parse(text, origin):
    """Resource URLs a manifest lists for this origin. Accepts a list of URLs, or of objects with
    'resource' or 'url', under 'resources' (also 'endpoints' or 'items')."""
    try:
        data = json.loads(text)
    except ValueError:
        return []
    if not isinstance(data, dict):
        return []
    items = None
    for key in ("resources", "endpoints", "items"):
        if isinstance(data.get(key), list):
            items = data[key]
            break
    if not items:
        return []
    o = urlsplit(origin)
    found = []
    for it in items[:1000]:
        url = it if isinstance(it, str) else (it.get("resource") or it.get("url")) if isinstance(it, dict) else None
        if not isinstance(url, str):
            continue
        if isinstance(it, dict) and isinstance(it.get("route"), str) and OPEN_ROUTE.search(it["route"]):
            continue  # "url": "/api/products", "route": "/api/products/…": the bare URL isn't a page to check
        p = urlsplit(url.strip())
        if p.scheme != o.scheme or not p.hostname or not _same_site(p.hostname.lower(), o.hostname):
            continue
        if p.port != o.port and p.hostname.lower() == o.hostname:
            continue
        clean = p._replace(fragment="").geturl()
        if clean not in found:
            found.append(clean)
        if len(found) >= MAX_PER_HOST:
            break
    return found


def fetch(origin):
    """(resources, note, ok) for one origin. ok is False when the host couldn't be reached, so a
    network blip never delists anything."""
    from .payout import _opener  # no redirects: the manifest must come from the host itself
    import urllib.error
    import urllib.request
    url = origin + PATH
    try:
        netguard.check_url(url)
    except netguard.Blocked as exc:
        return [], f"blocked: {exc}", False
    req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT, "Accept": "application/json"})
    try:
        with _opener.open(req, timeout=config.PROBE_TIMEOUT) as resp:
            text = resp.read(262144).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        return [], f"HTTP {exc.code}", exc.code in (404, 410)
    except Exception as exc:
        return [], str(exc)[:120], False
    found = parse(text, origin)
    return found, f"{len(found)} listed" if found else "manifest lists no resources", True


def run(conn=None, log=print, now=None):
    conn = conn or db.connect()
    conn.executescript(SCHEMA)
    now = now or datetime.now(timezone.utc)
    ts = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    todo = due(conn, origins(conn), now)[:MAX_ORIGINS_PER_RUN]
    added = relisted = seen_total = 0
    if todo:
        log(f"Reading sellers' own manifests on {len(todo):,} hosts")
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(zip(todo, pool.map(fetch, todo)))
        for origin, (found, note, ok) in results:
            conn.execute("INSERT OR REPLACE INTO self_checks VALUES (?,?,?,?,?)",
                         (origin, ts, len(found), int(ok), note))
            for res in found:
                seen_total += 1
                conn.execute("INSERT OR REPLACE INTO self_listed VALUES (?,?,?)", (res, origin, ts))
                row = conn.execute("SELECT delisted FROM endpoints WHERE resource=?", (res,)).fetchone()
                if row and not row["delisted"]:
                    continue  # a catalog already lists it; its data wins
                if row:  # dropped by its catalog, still listed by the seller: keep what we knew
                    conn.execute("UPDATE endpoints SET delisted=0, source='self', last_seen=? WHERE resource=?",
                                 (ts, res))
                    relisted += 1
                    continue
                item = {"resource": res, "type": "http", "accepts": [],
                        "selfListed": {"manifest": origin + PATH}}
                crawl.upsert(conn, item, ts)
                conn.execute("UPDATE endpoints SET source='self' WHERE resource=?", (res,))
                added += 1

    grace = (now - timedelta(hours=36)).strftime("%Y-%m-%dT%H:%M:%SZ")
    checked = (now - timedelta(hours=CHECK_EVERY_HOURS * 2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    # Only delist when the origin was read recently and the resource wasn't in it for a while.
    delisted = conn.execute(
        """UPDATE endpoints SET delisted=1 WHERE delisted=0 AND source='self' AND resource NOT IN
             (SELECT resource FROM self_listed WHERE last_seen >= ?)
           AND resource IN (SELECT s.resource FROM self_listed s JOIN self_checks c USING (origin)
                            WHERE c.checked_at >= ? AND c.ok = 1)""", (grace, checked)).rowcount
    conn.commit()
    if todo:
        log(f"Own manifests: {seen_total:,} resources listed, {added:,} new, {relisted:,} back after a "
            f"catalog dropped them, {delisted:,} delisted")
    return {"checked": len(todo), "listed": seen_total, "new": added, "relisted": relisted, "delisted": delisted}
