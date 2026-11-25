"""The exact checks a seller failed, for lining up with their own logs.

    python3 -m x402trust failures www.kognai.ai            last 30 days
    python3 -m x402trust failures www.kognai.ai --days 7

Prints one line per failed check (UTC time, route, what happened) plus a per-route tally, ready to
paste into a reply. Failed means the check counted against uptime: anything but an answer
(healthy, free, needs_input, redirect) or an inconclusive result on our side.
"""

from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from .score import NOT_COUNTED, UP, outcome_of

WHAT = {
    "unreachable": "no answer (connection failed or timed out)",
    "http_error": "error response",
    "server_error": "server error",
    "not_found": "not found",
    "broken_402": "402 without valid payment terms",
    "blocked": "address not reachable from the public internet",
}


def find(conn, host, days=30, now=None):
    host = host.lower().replace("https://", "").replace("http://", "").split("/")[0]
    since = ((now or datetime.now(timezone.utc)) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = conn.execute(
        "SELECT p.resource, p.ts, p.outcome, p.status_code, p.error FROM probes p "
        "WHERE p.ts >= ? AND (p.resource LIKE ? OR p.resource LIKE ?) ORDER BY p.ts",
        (since, f"https://{host}/%", f"http://{host}/%")).fetchall()
    checks, failed = {}, []
    for r in rows:
        if (urlsplit(r["resource"]).hostname or "").lower() != host:
            continue
        o = outcome_of(r)
        if o in NOT_COUNTED:
            continue
        path = urlsplit(r["resource"]).path or "/"
        n = checks.setdefault(path, [0, 0])
        n[0] += 1
        if o not in UP:
            n[1] += 1
            failed.append((r["ts"], path, o, r["status_code"], (r["error"] or "")[:80]))
    return checks, failed


def text(conn, host, days=30, now=None):
    checks, failed = find(conn, host, days, now)
    if not checks:
        return f"No checks of {host} in the last {days} days."
    out = [f"Failed checks for {host}, last {days} days (times UTC):", ""]
    for ts, path, o, code, err in failed:
        what = WHAT.get(o, o.replace("_", " "))
        detail = f"HTTP {code}" if code else err
        out.append(f"{ts.replace('T', ' ').rstrip('Z')}  {path}  {what}" + (f" ({detail})" if detail else ""))
    if not failed:
        out.append("None.")
    out += ["", "Per route (failed / checks):"]
    for path, (n, bad) in sorted(checks.items()):
        out.append(f"  {path}: {bad} / {n}")
    return "\n".join(out)
