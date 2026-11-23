"""Paywall gaps an outsider can see without paying: the "free shopping" attacks from Ishween Kaur's
"6 Attacks on x402" talk that show from outside.

    - Twin route: the paid route answers 402, but a near-identical URL serves the content for free.
      The classic cause is a payment middleware that matches routes exactly while the web framework
      doesn't (Express, for one, ignores a trailing slash and letter case by default), so
      /v1/weather is paywalled and /v1/weather/ or /v1/Weather is not.
    - Cached copy: a CDN serves a stored copy of the paid response to an unpaid request.
    - Publicly cacheable 402: the route tells shared caches they may store its responses. Not a leak
      by itself, but a paid response sent with the same policy would be one.

Only GET routes that answered 402 on their last probe are checked, at most two per host per run and
each route once a week. Nothing is paid and nothing is sent beyond a normal unpaid GET.

Findings are private. They go to DATA_DIR/private/paywall-gaps.json for the owner to pass on to the
seller, never onto the public board: a published bypass URL is a recipe for free data.
"""

import json
import re
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit, urlunsplit

from . import config, db, netguard
from .probe import _host_sem, _opener

CHECK_EVERY_DAYS = 7
MAX_PER_RUN = 200
PER_HOST = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS paywall_checks (
    resource    TEXT PRIMARY KEY,
    checked_at  TEXT NOT NULL,
    status      INTEGER,          -- what the route itself answered this time
    findings    TEXT NOT NULL     -- JSON list, empty when nothing was found
);
"""

# A 200 whose JSON is only an error message isn't free content.
_ERROR_KEYS = {"error", "errors", "message", "detail", "status", "code", "statusCode", "success", "ok"}
_CACHE_HIT = re.compile(r"\bhit\b", re.I)


def variants(url):
    """Near-identical URLs a router might send to the same handler: trailing slash toggled, and the
    first letter of the last path segment in the other case."""
    p = urlsplit(url)
    path = p.path or "/"
    out = []
    if path != "/":
        out.append(path[:-1] if path.endswith("/") else path + "/")
        head, _, last = path.rstrip("/").rpartition("/")
        i = next((n for n, ch in enumerate(last) if ch.isalpha()), None)
        if i is not None:
            swapped = last[:i] + last[i].swapcase() + last[i + 1:]
            out.append(f"{head}/{swapped}" + ("/" if path.endswith("/") else ""))
    return [urlunsplit(p._replace(path=v)) for v in out if v != path]


def _get(url):
    """(status, headers dict with lower-case names, body bytes) for one unpaid GET, never following
    redirects. Raises on network errors."""
    netguard.check_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT, "Accept": "application/json"})
    try:
        with _opener.open(req, timeout=config.PROBE_TIMEOUT) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read(65536)
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(4096)
        except Exception:
            body = b""
        return exc.code, {k.lower(): v for k, v in (exc.headers or {}).items()}, body


def serves_content(status, headers, body):
    """True when an unpaid answer looks like the paid content: a 2xx with a non-empty body that
    isn't a web page or a bare error message."""
    if not 200 <= status < 300 or not body or not body.strip():
        return False
    ctype = headers.get("content-type", "").lower()
    if "text/html" in ctype:
        return False  # a docs or landing page, not the data
    if "json" in ctype or body.lstrip()[:1] in (b"{", b"["):
        try:
            data = json.loads(body)
        except ValueError:
            return True  # cut off at 64 KB, or not JSON after all: still content
        if isinstance(data, dict) and (not data or set(data) <= _ERROR_KEYS):
            return False
        if data in ([], None, ""):
            return False
    return True


def cache_hit(headers):
    for name in ("x-cache", "cf-cache-status", "x-vercel-cache", "x-served-by-cache", "cdn-cache"):
        if _CACHE_HIT.search(headers.get(name, "")):
            return True
    try:
        return int(headers.get("age", "0")) > 0
    except ValueError:
        return False


def publicly_cacheable(headers):
    cc = headers.get("cache-control", "").lower()
    if not cc or any(d in cc for d in ("private", "no-store", "no-cache")):
        return False
    if "public" in cc or "s-maxage" in cc:
        return True
    m = re.search(r"max-age=(\d+)", cc)
    return bool(m and int(m.group(1)) > 0)


def check(resource):
    """(status of the route itself, list of findings) for one paid GET route."""
    host = urlsplit(resource).netloc.lower()
    findings = []
    with _host_sem(host):
        status, headers, body = _get(resource)
        if serves_content(status, headers, body) and cache_hit(headers):
            findings.append({"kind": "cached_copy", "url": resource, "status": status,
                             "bytes": len(body), "note": "a cache answered an unpaid request with content"})
        if status != 402:
            return status, findings  # not paywalled right now: nothing to compare variants against
        if publicly_cacheable(headers):
            findings.append({"kind": "public_cache_policy", "url": resource, "status": status,
                             "note": f"402 sent with Cache-Control: {headers.get('cache-control')}"})
        for url in variants(resource):
            try:
                v_status, v_headers, v_body = _get(url)
            except Exception:
                continue  # an unreachable twin is no gap
            if serves_content(v_status, v_headers, v_body):
                findings.append({"kind": "twin_route", "url": url, "status": v_status, "bytes": len(v_body),
                                 "content_type": v_headers.get("content-type", ""),
                                 "note": "near-identical URL served content without payment"})
            time.sleep(0.2)
    return status, findings


def due(conn, now):
    cutoff = (now - timedelta(days=CHECK_EVERY_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = conn.execute(
        """
        WITH last AS (
            SELECT p.resource, p.outcome FROM probes p
            JOIN (SELECT resource, MAX(ts) AS ts FROM probes GROUP BY resource) m
              ON m.resource = p.resource AND m.ts = p.ts),
        ranked AS (
            SELECT e.resource, ROW_NUMBER() OVER (PARTITION BY e.host ORDER BY c.checked_at IS NOT NULL,
                   c.checked_at, RANDOM()) AS rn
            FROM endpoints e JOIN last l USING (resource)
            LEFT JOIN paywall_checks c USING (resource)
            WHERE e.delisted = 0 AND COALESCE(UPPER(e.method), 'GET') = 'GET' AND l.outcome = 'healthy'
              AND (c.checked_at IS NULL OR c.checked_at < ?))
        SELECT resource FROM ranked WHERE rn <= ? ORDER BY RANDOM() LIMIT ?
        """, (cutoff, PER_HOST, MAX_PER_RUN)).fetchall()
    return [r[0] for r in rows]


def write_private(conn, path=None):
    """Every route whose latest check found something, for the owner to pass to the seller."""
    path = path or config.DATA_DIR / "private" / "paywall-gaps.json"
    out = []
    for res, at, findings in conn.execute(
            "SELECT resource, checked_at, findings FROM paywall_checks WHERE findings != '[]' ORDER BY resource"):
        for f in json.loads(findings):
            out.append({"host": urlsplit(res).hostname, "resource": res, "checked_at": at, **f})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "generated_at": db.now(),
        "note": "Private. Possible paywall gaps found without paying. Tell the seller; don't publish the URLs.",
        "findings": out,
    }, indent=2))
    return out


def run(conn=None, log=print, now=None):
    conn = conn or db.connect()
    conn.executescript(SCHEMA)
    now = now or datetime.now(timezone.utc)
    todo = due(conn, now)
    if not todo:
        return {"checked": 0, "findings": 0}
    log(f"Checking {len(todo)} paid routes for paywall gaps (unpaid GETs only)")

    def one(res):
        try:
            return res, *check(res)
        except Exception:
            return res, None, None

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(one, todo))
    ts = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    found = 0
    for res, status, findings in results:
        if findings is None:
            continue  # unreachable this time: try again next run
        found += len(findings)
        conn.execute("INSERT OR REPLACE INTO paywall_checks VALUES (?,?,?,?)",
                     (res, ts, status, json.dumps(findings)))
    conn.commit()
    total = len(write_private(conn))
    log(f"Paywall check: {found} new findings; {total} open in private/paywall-gaps.json")
    return {"checked": len(todo), "findings": found, "open": total}
