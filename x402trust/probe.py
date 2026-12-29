"""Knock on every listed endpoint without paying, and record what answers.

A healthy x402 endpoint answers an unpaid request with HTTP 402 and readable
payment terms. We log that answer, how fast it came, and whether the terms
match what the catalog claims. No wallet is involved; nothing is ever paid.
"""

import json
import random
import re
import ssl
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import urlsplit

from . import config, db, history, netguard
from .parse import norm_addr, parse_402, payee_name, pick_requirement, requirement_fields


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow redirects: a redirect could point at a private address."""

    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(NoRedirect)
_host_locks = defaultdict(lambda: threading.BoundedSemaphore(config.PER_HOST_LIMIT))
_host_locks_guard = threading.Lock()


def _host_sem(host):
    with _host_locks_guard:
        return _host_locks[host]


# Circuit breaker: one dead host can carry thousands of listings. After a few
# connection failures in a row, mark the rest of that host's endpoints down for
# this cycle instead of waiting out a timeout on each one.
HOST_FAILS_TO_TRIP = 5
_host_fails = defaultdict(int)


def _host_tripped(host):
    with _host_locks_guard:
        return _host_fails[host] >= HOST_FAILS_TO_TRIP


def _host_result(host, reachable):
    with _host_locks_guard:
        _host_fails[host] = 0 if reachable else _host_fails[host] + 1


EXAMPLE_BODY_MAX = 16_384
# The listing's own example request (Bazaar extensions.bazaar.info.input.body), pulled out in SQL so the
# probe batch doesn't carry whole catalog entries.
# Only body-carrying methods need it, so GET rows don't drag whole catalog entries through the batch.
EXAMPLE_BODY_SQL = ("CASE WHEN UPPER(e.method) IN ('POST', 'PUT', 'PATCH') "
                    "THEN e.catalog_json END AS listing_json")


def example_body(row):
    """The listing's example request body as JSON bytes, or None.

    Sellers that price by input (per review, per image, per model) list the price of their own example
    request. Probing with an empty body gets a different quote (often a maximum or a default bundle), which
    then reads as an overcharge. Sending the seller's published example keeps the comparison like for like.
    Still unpaid: the seller answers 402 and does no work."""
    listing = row.get("listing_json") if hasattr(row, "get") else None
    if not isinstance(listing, str) or not listing:
        return None
    try:
        body = ((((json.loads(listing).get("extensions") or {}).get("bazaar") or {})
                 .get("info") or {}).get("input") or {}).get("body")
    except (ValueError, AttributeError):
        return None
    if not isinstance(body, (dict, list)) or not body:
        return None
    data = json.dumps(body, separators=(",", ":")).encode()
    return data if len(data) <= EXAMPLE_BODY_MAX else None


# Request fields that set how much work a request asks for. Setting them to 1 asks for the smallest job.
SIZE_FIELD = re.compile(r"^(max_?(new_?|output_?|completion_?)?tokens|max_?(length|results|pages)|num_?(results|images|pages)"
                        r"|limit|count|n|top_?k|pages?|quantity|length|duration|seconds)$", re.I)


def smaller_body(data):
    """The same request asking for the smallest job (size fields set to 1), as JSON bytes, or None.

    A seller can price by request size (an LLM by output tokens) behind one flat listed price. One quote can't
    tell that from a seller raising its price; a second, smaller request can: per-request pricing quotes less
    for less, with the same payee. Still unpaid: the seller answers 402 and does no work."""
    try:
        body = json.loads(data)
    except (TypeError, ValueError):
        return None
    changed = False

    def shrink(v):
        nonlocal changed
        if isinstance(v, dict):
            for k, x in list(v.items()):
                if isinstance(x, int) and not isinstance(x, bool) and x > 1 and SIZE_FIELD.match(str(k)):
                    v[k], changed = 1, True
                else:
                    shrink(x)
        elif isinstance(v, list):
            for x in v:
                shrink(x)
    shrink(body)
    return json.dumps(body, separators=(",", ":")).encode() if changed else None


def _ask(resource, method, data, headers):
    """One unpaid request; (status, headers, body) or None if it didn't get an answer."""
    req = urllib.request.Request(resource, data=data, headers=headers, method=method)
    try:
        resp = _opener.open(req, timeout=config.PROBE_TIMEOUT)
        return resp.status, list(resp.headers.items()), resp.read(65536)
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(65536)
        except Exception:
            body = b""
        return exc.code, list((exc.headers or {}).items()), body
    except Exception:
        return None


def smaller_quote(resource, method, data, headers, network, asset):
    """Ask again with a smaller request; the quote on the same network and asset as (amount, pay_to), or None."""
    small = smaller_body(data)
    if not small:
        return None
    answer = _ask(resource, method, small, headers)
    if not answer or answer[0] != 402:
        return None
    _, terms = parse_402(answer[1], answer[2])
    for a in ((terms or {}).get("accepts") or []):
        if not isinstance(a, dict):
            continue
        f = requirement_fields(a)
        if f.get("network") == network and norm_addr(f.get("asset")) == norm_addr(asset) and f.get("amount"):
            return f.get("amount"), f.get("pay_to")
    return None


def _well_over(quoted, listed):
    try:
        return int(str(quoted)) > 2 * int(str(listed))
    except (TypeError, ValueError):
        return False


def probe_one(row):
    """Probe a single endpoint row. Returns a dict ready for the probes table."""
    resource, method = row["resource"], (row["method"] or "GET").upper()
    result = {"resource": resource, "ts": db.now(), "protocol": "none"}
    try:
        netguard.check_url(resource)
    except netguard.Blocked as exc:
        return {**result, "outcome": "blocked", "error": str(exc)[:300]}
    host = urlsplit(resource).netloc.lower()  # host:port, for politeness and the breaker

    data, headers = None, {"User-Agent": config.USER_AGENT, "Accept": "application/json"}
    if method in ("POST", "PUT", "PATCH"):
        data, headers["Content-Type"] = example_body(row) or b"{}", "application/json"
    req = urllib.request.Request(resource, data=data, headers=headers, method=method)

    with _host_sem(host):
        if _host_tripped(host):
            return {**result, "outcome": "unreachable",
                    "error": "host down this cycle (skipped after repeated failures)"}
        start = time.monotonic()
        try:
            resp = _opener.open(req, timeout=config.PROBE_TIMEOUT)
            status, resp_headers, body = resp.status, list(resp.headers.items()), resp.read(65536)
            _host_result(host, True)
        except urllib.error.HTTPError as exc:
            _host_result(host, True)
            status, resp_headers = exc.code, list((exc.headers or {}).items())
            try:
                body = exc.read(65536)
            except Exception:
                body = b""
        except Exception as exc:
            if _client_tls_problem(exc):
                # Our Python's TLS is too old for this server: not the endpoint's fault.
                return {**result, "outcome": "inconclusive",
                        "error": f"{type(exc).__name__}: {exc}"[:300]}
            _host_result(host, False)
            return {
                **result,
                "outcome": "unreachable",
                "latency_ms": int((time.monotonic() - start) * 1000),
                "error": f"{type(exc).__name__}: {exc}"[:300],
            }
        latency = int((time.monotonic() - start) * 1000)

    result.update(status_code=status, latency_ms=latency)
    if history.keep_raw():
        result["_raw"] = history.raw_record(status, resp_headers, body)
    if status == 402:
        protocol, terms = parse_402(resp_headers, body)
        if not terms:
            if hosting_paused(resp_headers, body):
                # Vercel answers 402 for a paused deployment: the seller's site is offline, not
                # its payment terms broken.
                return {**result, "outcome": "unreachable", "error": "hosting paused (Vercel DEPLOYMENT_PAUSED)"}
            return {**result, "outcome": "broken_402", "error": "402 without readable terms"}
        picked = pick_requirement(terms.get("accepts"))
        if not picked:  # accepts holds no payment objects (e.g. a list of strings)
            return {**result, "outcome": "broken_402",
                    "error": "402 without readable payment options"}
        quoted = requirement_fields(picked)
        result.update(
            outcome="healthy",
            protocol=protocol,
            quoted_amount=quoted.get("amount"),
            quoted_usd=quoted.get("usd"),
            quoted_network=quoted.get("network"),
            quoted_asset=quoted.get("asset"),
            quoted_pay_to=quoted.get("pay_to"),
            quoted_example=1 if quoted.get("example") else None,
            payee_name=payee_name(terms),
        )
        if row["pay_to"] and quoted.get("pay_to"):
            result["payto_matches"] = int(norm_addr(row["pay_to"]) == norm_addr(quoted["pay_to"]))
        if row["listed_amount"] and quoted.get("amount"):
            result["price_matches"] = int(str(row["listed_amount"]) == str(quoted["amount"]))
            # A body-priced seller behind a flat listing: ask once more for the smallest job before anyone
            # reads the higher quote as an overcharge.
            if data and _well_over(quoted["amount"], row["listed_amount"]):
                with _host_sem(host):
                    smaller = smaller_quote(resource, method, data, headers, quoted.get("network"), quoted.get("asset"))
                if smaller:
                    result["smaller_amount"], result["smaller_pay_to"] = smaller
        return result
    if 200 <= status < 300:
        # Listed as paid, but served for free. Not dangerous, but the listing is wrong.
        return {**result, "outcome": "free"}
    return {**result, "outcome": classify_status(status, resource), "error": f"HTTP {status}"}


def hosting_paused(headers, body):
    """True for the 402 a host sends when the whole deployment is switched off (Vercel's
    DEPLOYMENT_PAUSED page), which looks like a payment request but carries no terms."""
    for k, v in headers or ():
        if k.lower() == "x-vercel-error" and "DEPLOYMENT_PAUSED" in (v or "").upper():
            return True
    text = (body or b"")[:4096]
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    return "deployment is temporarily paused" in text.lower() or "DEPLOYMENT_PAUSED" in text


# Endpoints whose 402 declares an ENS payee-name (Identity WG draft); the check API verifies it.
PAYEE_SCHEMA = """
CREATE TABLE IF NOT EXISTS payee_names (
    resource    TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL
);
"""


TEMPLATE = re.compile(r"/:[A-Za-z_]|\{[A-Za-z_]+\}|<[A-Za-z_]+>")


def is_template(url):
    """Listings like /price/:address are route patterns, not callable URLs."""
    return bool(TEMPLATE.search(url or ""))


def classify_status(status, url=""):
    """Non-402, non-2xx answers, judged fairly:
    400/422  the server is up and wants input before quoting a price
    405      the server is up and takes another method. A seller's own manifest often names only a URL, so we
             ask with GET; a POST-only route saying so isn't down, and we don't POST to a route nobody said
             to POST to (it may place an order or delete an account)
    404/410  gone, unless the listing is a route pattern we can't fill in
    401/403  on a route pattern: the server is refusing a made-up id (e.g. /inboxes/:inbox_id),
             which says nothing about whether the real route works
    429      we were rate limited: says nothing about the endpoint
    3xx      the server is up and points somewhere else
    """
    if status in (400, 405, 422):
        return "needs_input"
    if status in (404, 410):
        return "inconclusive" if is_template(url) else "not_found"
    if status in (401, 403) and is_template(url):
        return "inconclusive"
    if status == 429:
        return "inconclusive"
    if 300 <= status < 400:
        return "redirect"
    return "http_error"


TLS_CLIENT_ERRORS = ("PROTOCOL_VERSION", "TLSV1_ALERT_ACCESS_DENIED", "UNSUPPORTED_PROTOCOL",
                     "WRONG_VERSION_NUMBER", "SSLV3_ALERT_HANDSHAKE_FAILURE")


def _client_tls_problem(exc):
    text = str(exc)
    return any(marker in text for marker in TLS_CLIENT_ERRORS)


COLUMNS = (
    "resource", "ts", "outcome", "status_code", "latency_ms", "protocol",
    "quoted_amount", "quoted_usd", "quoted_network", "quoted_asset", "quoted_pay_to",
    "payto_matches", "price_matches", "error", "quoted_example", "smaller_amount", "smaller_pay_to",
)


def run(conn=None, limit=None, log=print):
    """Probe the endpoints that have gone longest without a check (never-checked first),
    taking at most HOST_CAP_PER_CYCLE from any one host."""
    conn = conn or db.connect()
    batch = limit or config.PROBE_BATCH
    try:
        from .crawl_l402 import load_price
        load_price(conn)  # so live Lightning quotes get a dollar value
    except Exception:
        pass
    rows = conn.execute(
        """
        WITH last AS (SELECT resource, MAX(ts) AS last_ts FROM probes GROUP BY resource),
        ranked AS (
            SELECT e.resource, e.method, e.pay_to, e.listed_amount, l.last_ts, {example},
                   ROW_NUMBER() OVER (
                       PARTITION BY e.host
                       ORDER BY l.last_ts IS NOT NULL, l.last_ts, RANDOM()) AS rn
            FROM endpoints e LEFT JOIN last l USING (resource)
            WHERE e.delisted = 0
        )
        SELECT resource, method, pay_to, listed_amount, listing_json FROM ranked
        WHERE rn <= ?
        ORDER BY last_ts IS NOT NULL, last_ts, RANDOM()
        LIMIT ?
        """.replace("{example}", EXAMPLE_BODY_SQL),
        (config.HOST_CAP_PER_CYCLE, batch),
    ).fetchall()
    rows = [dict(r) for r in rows]
    # Endpoints someone asked for alerts on are checked every cycle, on top of the batch.
    from . import alerts
    picked = {r["resource"] for r in rows}
    watched = [w for w in alerts.watched_resources(conn) if w not in picked]
    for res in watched:
        row = conn.execute(f"SELECT e.resource, e.method, e.pay_to, e.listed_amount, {EXAMPLE_BODY_SQL} "
                           "FROM endpoints e WHERE e.resource=? AND e.delisted=0", (res,)).fetchone()
        if row:
            rows.append(dict(row))
    random.shuffle(rows)  # spread load across hosts
    total = conn.execute("SELECT COUNT(*) FROM endpoints WHERE delisted=0").fetchone()[0]
    _host_fails.clear()
    log(f"Probing {len(rows):,} of {total:,} listed endpoints ({len(watched)} watched), oldest-checked first, "
        f"max {config.HOST_CAP_PER_CYCLE} per host ({config.PROBE_WORKERS} at a time, never paying)")
    if not getattr(ssl, "HAS_TLSv1_3", False):
        log(f"  Note: this Python ({ssl.OPENSSL_VERSION}) can't do TLS 1.3, so some endpoints "
            "will show as inconclusive. Python from python.org fixes that.")

    conn.executescript(PAYEE_SCHEMA)
    counts = defaultdict(int)
    done = 0
    raw = history.RawWriter() if history.keep_raw() else None
    with ThreadPoolExecutor(max_workers=config.PROBE_WORKERS) as pool:
        futures = {pool.submit(probe_one, r): r for r in rows}
        for fut in as_completed(futures):
            try:
                res = fut.result()
            except Exception as exc:  # one odd answer must never stop the whole cycle
                res = {"resource": futures[fut]["resource"], "ts": db.now(), "protocol": "none",
                       "outcome": "inconclusive", "error": f"probe error: {type(exc).__name__}: {exc}"[:300]}
            counts[res["outcome"]] += 1
            cur = conn.execute(
                f"INSERT INTO probes ({', '.join(COLUMNS)}) VALUES ({', '.join('?' * len(COLUMNS))})",
                [res.get(c) for c in COLUMNS],
            )
            if raw is not None:
                try:
                    raw.write(cur.lastrowid, res, res.get("_raw"))
                except Exception:  # keeping the raw answer must never stop the probe run
                    pass
            if res.get("payee_name"):
                try:
                    conn.execute(
                        "INSERT INTO payee_names VALUES (?,?,?,?) ON CONFLICT (resource) DO UPDATE SET "
                        "name=excluded.name, last_seen=excluded.last_seen",
                        (res["resource"], res["payee_name"], res["ts"], res["ts"]))
                except Exception:  # a side table must never stop the probe run
                    pass
            done += 1
            if done % 500 == 0:
                conn.commit()
            if done % 2500 == 0:
                log(f"  probed {done:,}/{len(rows):,}")
    conn.commit()
    if raw is not None:
        raw.close()
    summary = ", ".join(f"{k} {v}" for k, v in sorted(counts.items()))
    log(f"Probe done: {summary or 'nothing to probe'}")
    return dict(counts)
