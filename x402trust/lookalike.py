"""Look-alike sellers: a new seller whose name or domain closely copies an established one.

This is the "malicious discovery" attack from Ishween Kaur's talk: an impostor lists a copy of a real
seller (weather-apl.com next to weatherapi.com, or the same distinctive name on a new domain), often
cheaper, and an agent that picks by description pays the wrong one. A payout proof can't catch it: the
impostor can publish a valid proof for its own domain. What gives it away is that it's new and
resembles something that isn't.

    new          first listed under NEW_DAYS ago
    established  first listed at least ESTABLISHED_DAYS ago
    resembles    a different registrable domain, no payout wallet in common, and
                 - the domain labels match once look-alike characters are folded (0/o, 1/l, rn/m ...), or
                 - the labels are one or two edits apart (two only for longer names), or
                 - the same service name, when that name is distinctive (used by at most two
                   established sellers)

A match is a warning (caution), never red: some are honest coincidences. The established seller is
named so a reader can compare.
"""

import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from . import db, psl

NEW_DAYS = 14
ESTABLISHED_DAYS = 30

SCHEMA = """
CREATE TABLE IF NOT EXISTS lookalikes (
    host        TEXT PRIMARY KEY,
    resembles   TEXT NOT NULL,
    reason      TEXT NOT NULL,
    first_seen  TEXT,
    other_since TEXT,
    found_at    TEXT NOT NULL
);
"""

SHARED = ("workers.dev", "onrender.com", "run.app", "railway.app", "vercel.app", "netlify.app", "fly.dev",
          "amazonaws.com", "code.run", "herokuapp.com", "pages.dev", "github.io", "replit.app", "duckdns.org")
FOLD = [("rn", "m"), ("vv", "w"), ("cl", "d"), ("0", "o"), ("1", "l"), ("i", "l"), ("3", "e"), ("5", "s"),
        ("4", "a"), ("7", "t"), ("8", "b"), ("-", ""), ("_", "")]
GENERIC_LABELS = {"api", "app", "www", "mcp", "x402", "pay", "agent", "agents", "data", "test", "demo", "dev"}


def registrable(host):
    """The registrable domain by the Public Suffix List (psl.py). On a platform the list doesn't cover, the whole
    host, so two customers of one platform never count as the same domain."""
    host = (host or "").lower().split(":")[0]
    if host.endswith(SHARED):
        suffix, private = psl.public_suffix(host)
        return (psl.registrable(host) or host) if private else host
    return psl.registrable(host) or host


def label(host):
    """The part of the name people recognise: weatherapi from api.weatherapi.com, myapp from myapp.vercel.app."""
    reg = registrable(host)
    return reg.split(".")[0] if reg else ""


def skeleton(s):
    s = s.lower()
    for a, b in FOLD:
        s = s.replace(a, b)
    return s


def edits(a, b, cap=3):
    """Levenshtein distance, stopping early once it passes cap."""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        if min(cur) > cap:
            return cap + 1
        prev = cur
    return prev[-1]


def norm_name(name):
    return re.sub(r"[^a-z0-9]+", " ", (name or "").lower()).strip()


def sellers(conn):
    """{host: {first_seen, name, wallets}} for listed sellers."""
    out = defaultdict(lambda: {"first_seen": None, "names": Counter(), "wallets": set()})
    for r in conn.execute("SELECT host, first_seen, service_name, pay_to, catalog_json FROM endpoints WHERE delisted = 0"):
        h = (r["host"] or "").lower()
        if not h:
            continue
        s = out[h]
        if r["first_seen"] and (s["first_seen"] is None or r["first_seen"] < s["first_seen"]):
            s["first_seen"] = r["first_seen"]
        if r["service_name"]:
            s["names"][r["service_name"]] += 1
        if r["pay_to"]:
            s["wallets"].add(r["pay_to"].lower())
        try:
            for a in json.loads(r["catalog_json"] or "{}").get("accepts") or []:
                if isinstance(a, dict) and a.get("payTo"):
                    s["wallets"].add(str(a["payTo"]).lower())
        except (ValueError, AttributeError):
            pass
    for s in out.values():
        s["name"] = s["names"].most_common(1)[0][0] if s["names"] else ""
    return out


def reason_for(new_host, new, est_host, est, name_count):
    if registrable(new_host) == registrable(est_host) or new["wallets"] & est["wallets"]:
        return None  # same owner, or the same wallet: not an impostor
    a, b = label(new_host), label(est_host)
    if a and b and a != b and a not in GENERIC_LABELS and b not in GENERIC_LABELS and len(b) >= 5:
        if skeleton(a) == skeleton(b):
            return f"its domain reads almost exactly like {est_host}'s"
        limit = 1 if len(b) < 9 else 2
        if edits(a, b, limit) <= limit:
            return f"its domain is {edits(a, b, limit)} character(s) away from {est_host}"
    n1, n2 = norm_name(new["name"]), norm_name(est["name"])
    if n1 and n1 == n2 and len(n1) >= 5 and name_count[n2] <= 2:
        return f"it uses the same name as {est_host} (\"{est['name'][:40]}\")"
    return None


def find(conn, now=None):
    now = now or datetime.now(timezone.utc)
    new_cut = (now - timedelta(days=NEW_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    est_cut = (now - timedelta(days=ESTABLISHED_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    all_sellers = sellers(conn)
    new = {h: s for h, s in all_sellers.items() if s["first_seen"] and s["first_seen"] >= new_cut}
    est = {h: s for h, s in all_sellers.items() if s["first_seen"] and s["first_seen"] < est_cut}
    name_count = Counter(norm_name(s["name"]) for s in est.values() if s["name"])
    by_len = defaultdict(list)
    for h in est:
        by_len[len(label(h))].append(h)
    by_name = defaultdict(list)
    for h, s in est.items():
        if s["name"]:
            by_name[norm_name(s["name"])].append(h)
    found = {}
    for h, s in new.items():
        n = len(label(h))
        candidates = set(by_name.get(norm_name(s["name"]), []))
        for k in range(n - 2, n + 3):
            candidates.update(by_len.get(k, []))
        best = None
        for e in sorted(candidates, key=lambda x: est[x]["first_seen"]):
            why = reason_for(h, s, e, est[e], name_count)
            if why:
                best = (e, why)
                break
        if best:
            found[h] = {"resembles": best[0], "reason": best[1], "first_seen": s["first_seen"],
                        "other_since": est[best[0]]["first_seen"]}
    return found


def run(conn=None, log=print, now=None):
    conn = conn or db.connect()
    conn.executescript(SCHEMA)
    found = find(conn, now)
    ts = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute("DELETE FROM lookalikes")
    for h, f in found.items():
        conn.execute("INSERT INTO lookalikes VALUES (?,?,?,?,?,?)",
                     (h, f["resembles"], f["reason"], f["first_seen"], f["other_since"], ts))
    conn.commit()
    log(f"Look-alikes: {len(found)} new sellers resemble an established one")
    return found


def load(conn):
    conn.executescript(SCHEMA)
    return {r["host"]: dict(r) for r in conn.execute("SELECT * FROM lookalikes")}
