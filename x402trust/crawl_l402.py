"""Pull L402 (Lightning HTTP 402) services into the endpoints table, from 402 Index's directory.

402 Index (402index.io) lists paid APIs across L402, x402 and MPP; only its L402 entries are read here,
since the board already reads x402 and MPP from their own catalogs. An L402 listing gives a price in
sats and dollars but no payee: who gets paid shows up only in each live 402's invoice, which the prober
decodes (bolt11.py). Amounts are stored in millisatoshis (asset "msat").

The directory's own sats-and-dollars prices also give the bitcoin price the board uses to put live
Lightning quotes in dollars (no other price feed needed).
"""

import json
import statistics
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from . import config, db, parse

PAGE = 200
MAX_PAGES = 25

PRICE_SCHEMA = """
CREATE TABLE IF NOT EXISTS asset_prices (
    asset   TEXT PRIMARY KEY,   -- msat
    usd     REAL NOT NULL,      -- dollars per unit
    at      TEXT NOT NULL
);
"""


def fetch_page(offset):
    url = config.L402_CATALOG_URL
    url += ("&" if "?" in url else "?") + urllib.parse.urlencode({"limit": PAGE, "offset": offset})
    req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read())


def fetch_all():
    services, offset = [], 0
    for _ in range(MAX_PAGES):
        data = fetch_page(offset)
        page = data.get("services") or []
        services += page
        offset += len(page)
        if not page or offset >= (data.get("total") or 0):
            break
    return services


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def listing(svc):
    """One 402 Index service -> a catalog entry shaped like a Bazaar item, or None if it isn't L402."""
    if str(svc.get("protocol") or "").lower() != "l402":
        return None
    url = (svc.get("url") or "").strip()
    if not url.startswith(("https://", "http://")):
        return None
    sats = _num(svc.get("price_sats"))
    amount = str(int(round(sats * 1000))) if sats is not None and sats > 0 else None
    return {
        "resource": url,
        "protocol": "l402",
        "method": str(svc.get("http_method") or svc.get("method") or "GET").upper(),
        "serviceName": svc.get("name") or svc.get("provider"),
        "description": svc.get("description"),
        "tags": [t for t in (svc.get("category"), svc.get("provider")) if t],
        "listedUsd": _num(svc.get("price_usd")),
        "directoryId": svc.get("id"),
        "directoryHealth": svc.get("health_status"),
        "accepts": [{
            "scheme": "exact" if amount else "upto",
            "network": "lightning:mainnet",
            "amount": amount,
            "asset": parse.L402_ASSET,
            "payTo": None,  # only the live invoice names the payee
        }],
    }


def btc_price(services):
    """Dollars per millisatoshi, from the directory's paired prices (median, ignoring odd ones)."""
    ratios = []
    for s in services:
        sats, usd = _num(s.get("price_sats")), _num(s.get("price_usd"))
        if sats and usd and sats > 0 and usd > 0:
            ratios.append(usd / (sats * 1000))
    return statistics.median(ratios) if len(ratios) >= 3 else None


def save_price(conn, msat_usd):
    conn.executescript(PRICE_SCHEMA)
    conn.execute("INSERT OR REPLACE INTO asset_prices VALUES (?,?,?)", (parse.L402_ASSET, msat_usd, db.now()))


def load_price(conn):
    """Set parse.MSAT_USD from the last saved price, so live Lightning quotes get a dollar value."""
    conn.executescript(PRICE_SCHEMA)
    row = conn.execute("SELECT usd FROM asset_prices WHERE asset=?", (parse.L402_ASSET,)).fetchone()
    if row:
        parse.MSAT_USD = row[0]
    return parse.MSAT_USD


def run(conn=None, log=print):
    conn = conn or db.connect()
    ts = db.now()
    services = fetch_all()
    price = btc_price(services)
    if price:
        save_price(conn, price)
        parse.MSAT_USD = price
    seen, new, skipped = set(), 0, 0
    for svc in services:
        item = listing(svc)
        if not item or item["resource"] in seen:
            continue
        seen.add(item["resource"])
        acc = item["accepts"][0]
        row = conn.execute("SELECT protocol FROM endpoints WHERE resource=?", (item["resource"],)).fetchone()
        if row and (row[0] or "x402") != "l402":
            skipped += 1  # already tracked from another catalog
            continue
        values = dict(
            resource=item["resource"], host=urlsplit(item["resource"]).hostname, last_seen=ts,
            description=item["description"], service_name=item["serviceName"],
            tags=db.dumps(item["tags"]), x402_version=None, method=item["method"],
            network=acc["network"], asset=acc["asset"], pay_to=None,
            listed_amount=acc["amount"], listed_usd=item["listedUsd"],
            curated=0, l30_calls=None, l30_payers=None, last_called_at=None,
            catalog_json=db.dumps(item), protocol="l402",
        )
        if row:
            cols = ", ".join(f"{k}=:{k}" for k in values if k != "resource")
            conn.execute(f"UPDATE endpoints SET {cols}, delisted=0 WHERE resource=:resource", values)
        else:
            values["first_seen"] = ts
            cols = ", ".join(values)
            conn.execute(f"INSERT INTO endpoints ({cols}) VALUES ({', '.join(':' + k for k in values)})", values)
            new += 1
    delisted = 0
    if seen:
        grace = (datetime.now(timezone.utc) - timedelta(hours=36)).strftime("%Y-%m-%dT%H:%M:%SZ")
        conn.execute("CREATE TEMP TABLE IF NOT EXISTS l402_seen (resource TEXT PRIMARY KEY)")
        conn.execute("DELETE FROM l402_seen")
        conn.executemany("INSERT OR IGNORE INTO l402_seen VALUES (?)", [(r,) for r in seen])
        delisted = conn.execute(
            "UPDATE endpoints SET delisted=1 WHERE protocol='l402' AND delisted=0 AND last_seen < ? "
            "AND resource NOT IN (SELECT resource FROM l402_seen)", (grace,)).rowcount
    conn.commit()
    log(f"L402 directory (402 Index): {len(seen):,} paid endpoints, {new} new, {delisted} delisted"
        + (f" ({skipped} already tracked from another catalog)" if skipped else "")
        + (f"; BTC ${price * 1e11:,.0f}" if price else ""))
    return {"endpoints": len(seen), "new": new, "delisted": delisted}
