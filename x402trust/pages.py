"""One page per seller (host) plus an embeddable badge.

seller/<host>.html   the host's grade, every listed endpoint, payout proofs, owner notes
badge/<host>.svg     a small badge sellers can put on their own site, linking to that page: "payout verified"
                     (green) once the seller has a signed proof, its grade otherwise, "red flag" while one stands
sellers.html         an index of every seller page

Static files, written next to the board and published with it.
"""

import html
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from . import agentdocs, categories, config, db, lookalike, notes, payout, plans, sanitize, sitesig, teppi, vet402
from .score import FLAG_TEXT, grade_for, severity

BOARD = "https://settlewatch.com/"
GRADE_COLOR = {"A": "#1f7a4d", "B": "#4f8a2b", "C": "#a07a12", "D": "#c05a17", "F": "#b3261e"}
LEVEL_TEXT = {
    "dns_signed": "Verified: domain DNS + wallet signature",
    "site_signed": "Verified: file on the seller's site + wallet signature",
    "dns": "Verified: domain DNS (not signed by the wallet)",
    "site": "Declared on the seller's site (not signed)",
    "manifest": "Listed in the seller's x402 manifest",
}
SAFE = re.compile(r"^[a-z0-9][a-z0-9.\-]{0,252}$")


def esc(v):
    return html.escape(str(v)) if v is not None else ""


def slug(host):
    h = (host or "").lower()
    return h if SAFE.match(h) else None


def note_host(match):
    m = (match or "").lower()
    if "://" in m:
        m = m.split("://", 1)[1]
    return m.split("/", 1)[0]


def host_grade(rows):
    """Average score of the host's graded endpoints, as a letter; None when nothing is graded."""
    scores = [r["score"] for r in rows if r["score"] is not None and r["grade"] not in (None, "—")]
    if not scores:
        return None, None
    avg = sum(scores) / len(scores)
    return grade_for(avg), round(avg)


def best_level(levels):
    order = ["dns_signed", "site_signed", "dns", "site", "manifest"]
    for lv in order:
        if lv in levels:
            return lv
    return None


BADGE_GREEN, BADGE_RED, BADGE_GREY = "#1f6b45", "#b3261e", "#8a8a85"


def badge_state(grade, verified, red=0, dns=False):
    """What a seller's badge says. A red flag always wins, so a badge never vouches for a payout that went wrong."""
    if red:
        return "red flag", BADGE_RED
    if verified:
        return "payout verified \u2713" + (f" \u00b7 {grade}" if grade else ""), BADGE_GREEN
    if dns:  # an unsigned DNS record: says how it's proven, so nobody reads it as signed by the wallet
        return "payout in DNS \u2713" + (f" \u00b7 {grade}" if grade else ""), BADGE_GREEN
    return (f"grade {grade}" if grade else "not graded"), GRADE_COLOR.get(grade, BADGE_GREY)


def _text_w(t):
    # Verdana 11px: about 6.6px a character, a little more for capitals and the check mark.
    return int(sum(7.5 if (c.isupper() or c in "\u2713\u00b7mw") else 6.1 for c in t)) + 1


def badge_svg(grade, verified, red=0, dns=False):
    left = "Settle Watch"
    right, color = badge_state(grade, verified, red, dns)
    lw, rw = _text_w(left) + 14, _text_w(right) + 14
    w = lw + rw
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="20" role="img" '
            f'aria-label="{esc(left)}: {esc(right)}"><title>{esc(left)}: {esc(right)}</title>'
            f'<clipPath id="r"><rect width="{w}" height="20" rx="3"/></clipPath><g clip-path="url(#r)">'
            f'<rect width="{lw}" height="20" fill="#1b1b18"/><rect x="{lw}" width="{rw}" height="20" fill="{color}"/></g>'
            f'<g fill="#fff" font-family="Verdana,DejaVu Sans,sans-serif" font-size="11">'
            f'<text x="7" y="14">{esc(left)}</text><text x="{lw + 7}" y="14">{esc(right)}</text></g></svg>')


PAGE_CSS = """
:root{--bg:#f7f6f2;--panel:#fff;--ink:#1b1b18;--muted:#6b6a63;--line:#e4e2da;--accent:#1f5f4a;
--red:#b3261e;--redbg:#fbe9e7;--warn:#8a5a00;--warnbg:#fbf0d9;--good:#1f6b45;--goodbg:#e3f3ea;--chip:#efede6}
@media (prefers-color-scheme: dark){:root:not([data-theme="light"]){--bg:#141412;--panel:#1c1c19;--ink:#ecebe5;
--muted:#9d9b92;--line:#2e2d29;--accent:#6cc2a1;--red:#ff8a80;--redbg:#3a1c1a;--warn:#f0c46a;--warnbg:#3a2f17;
--good:#7fd6a6;--goodbg:#16301f;--chip:#262622}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.5 ui-sans-serif,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:960px;margin:0 auto;padding:24px 16px 60px}a{color:var(--accent)}
h1{font-size:24px;margin:6px 0 2px;word-break:break-all}.sub{color:var(--muted);margin:0 0 18px}
.top{display:flex;gap:16px;align-items:center;flex-wrap:wrap;margin-bottom:18px}
.grade{font-size:40px;font-weight:700;width:72px;height:72px;border-radius:14px;display:flex;align-items:center;
justify-content:center;color:#fff}
.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin:0 0 14px}
.card h2{font-size:15px;margin:0 0 8px}.wrap{overflow-x:auto}
table{width:100%;border-collapse:collapse;min-width:600px}th,td{padding:8px 10px;border-bottom:1px solid var(--line);
text-align:left;vertical-align:top;font-size:14px}th{font-size:12px;text-transform:uppercase;color:var(--muted)}
.chip{display:inline-block;padding:1px 8px;border-radius:999px;font-size:12px;margin:2px 4px 2px 0;background:var(--chip)}
.chip.red{background:var(--redbg);color:var(--red)}.chip.warn{background:var(--warnbg);color:var(--warn)}
.chip.good{background:var(--goodbg);color:var(--good)}code{font-size:12px;word-break:break-all}
p.chips{display:flex;flex-wrap:wrap;gap:6px}p.chips a{padding:4px 10px;border:1px solid var(--line);border-radius:999px;text-decoration:none;font-size:13px}p.chips a.on{border-color:var(--ink);font-weight:600}
.g{font-weight:700}.muted{color:var(--muted)}textarea{width:100%;font:12px ui-monospace,monospace;padding:8px;
border-radius:8px;border:1px solid var(--line);background:var(--bg);color:var(--ink)}
form.alert{display:flex;gap:8px;flex-wrap:wrap}form.alert input[type=email],form.alert input[type=text],form.alert textarea,form.alert select{flex:1 1 220px;padding:8px 10px;
border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit}
form.alert button{padding:8px 14px;border:0;border-radius:8px;background:var(--accent);color:#fff;font:inherit;cursor:pointer}
form.alert.stack{flex-direction:column;align-items:stretch}form.alert.stack input,form.alert.stack textarea,form.alert.stack select,form.alert.stack button{flex:0 0 auto}
details{margin-top:12px}details summary{cursor:pointer}details form.alert{margin-top:8px}
.hp{position:absolute;left:-9999px;width:1px;height:1px;opacity:0}
"""


# House style (site/brand.css): the seal mark, and the tags that load it after each page's own styles.
SEAL_SVG = '<svg viewBox="0 0 100 100" aria-hidden="true" fill="none" stroke="currentColor"><circle cx="50" cy="50" r="45" stroke-width="5"/><circle cx="50" cy="50" r="33" stroke-width="2"/><path d="M34 51 L45 62 L67 38" stroke-width="8" stroke-linecap="square" stroke-linejoin="miter"/></svg>'
BRAND_HEAD = '<link rel="icon" href="/seal.svg" type="image/svg+xml"><link rel="stylesheet" href="/brand.css">'
BRAND_LINK = f'<a class="brand small" href="/">{SEAL_SVG}<span>Settle Watch</span></a>'


# Bump ?v= whenever og.png changes: X and LinkedIn keep the old picture for as long as its address stays the same.
SHARE_IMAGE = "https://settlewatch.com/og.png?v=3"
TAGLINE = "The record of who's really getting paid online, and what changed."


def share_tags(title, description, image=SHARE_IMAGE):
    """Open Graph and Twitter tags, so a link to the page shows a card on LinkedIn, Facebook, X and Slack."""
    t, d = esc(title), esc(description)
    return (f'<meta property="og:site_name" content="Settle Watch"><meta property="og:type" content="website">'
            f'<meta property="og:title" content="{t}"><meta property="og:description" content="{d}">'
            f'<meta property="og:image" content="{image}"><meta property="og:image:width" content="1200">'
            f'<meta property="og:image:height" content="630"><meta name="twitter:card" content="summary_large_image">'
            f'<meta name="twitter:title" content="{t}"><meta name="twitter:description" content="{d}">'
            f'<meta name="twitter:image" content="{image}">')


def page(title, body, description="", alternate=None):
    alt = f'<link rel="alternate" type="text/markdown" href="{esc(alternate)}">' if alternate else ""
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8">{alt}'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{esc(title)}</title><meta name="description" content="{esc(description)}">'
            f'{share_tags(title, description or TAGLINE)}'
            f'<style>{PAGE_CSS}</style>{BRAND_HEAD}</head><body><main>{BRAND_LINK}{body}{run_by()}</main></body></html>')


def run_by():
    return (f'<footer class="muted" style="margin-top:2em;font-size:13px">Settle Watch is run by '
            f'<a href="{esc(config.RUN_BY_URL)}" rel="author">{esc(config.RUN_BY_NAME)}</a>. '
            f'<a href="{BOARD}privacy.html">Privacy</a>.</footer>')


def pct(x):
    """0.9934 -> '99.3%'; 1.0 -> '100%'."""
    if x is None:
        return "—"
    v = round(100 * x, 1)
    return f"{v:g}%"


def availability_30d(rows):
    """Host-level 30-day availability: the endpoint average, how many fall short of Coinbase's 99% bar for featured
    listings, and how many days of history it rests on. None when nothing has been checked in the window."""
    measured = [r for r in rows if r.get("uptime_30d") is not None and (r.get("probes_30d") or 0) > 0]
    if not measured:
        return None
    avg = sum(r["uptime_30d"] for r in measured) / len(measured)
    return {
        "average": round(avg, 4),
        "endpoints_measured": len(measured),
        "endpoints_below_bar": sum(1 for r in measured if r["uptime_30d"] < config.CURATION_BAR),
        "history_days": max((r.get("history_days") or 0) for r in measured) or None,
        "bar": config.CURATION_BAR,
    }


def listing_link(resource, prefix=""):
    from urllib.parse import quote
    return f'{prefix}listing.html?url={quote(resource, safe="")}'


def chips(flags):
    out = []
    for f in flags:
        if f in ("delisted",):
            continue
        sev = severity(f)
        cls = {"red": "red", "warn": "warn", "good": "good"}.get(sev, "")
        out.append(f'<span class="chip {cls}">{esc(FLAG_TEXT.get(f, f))}</span>')
    return "".join(out)


TEPPI_PAGE_CAP = 10


def teppi_pages(rows):
    """Base payout addresses these endpoints ask to be paid, each with a page on Teppi."""
    seen = []
    for r in rows:
        a = r.get("pay_to")
        if teppi.is_base(a, r.get("network")) and a.lower() not in (x.lower() for x in seen):
            seen.append(a)
    return sorted(seen, key=str.lower)[:TEPPI_PAGE_CAP]


def teppi_cell(rec):
    text = teppi.summary(rec)
    if not text:
        return '<span class="muted">—</span>'
    link = rec.get("scorecard")
    return (f'<a href="{esc(link)}" rel="nofollow noopener">{esc(text)}</a>' if link else esc(text))


def vet402_cell(rec):
    text = vet402.summary(rec)
    if not text:
        return '<span class="muted">—</span>'
    style = ' style="color:var(--warn)"' if rec.get("not_delivered") else ""
    link = rec.get("record_url")
    inner = f'<a href="{esc(link)}" rel="nofollow noopener">{esc(text)}</a>' if link else esc(text)
    return f'<span{style}>{inner}</span>'


def site_signature_card(host, rows, signature):
    """"Signed on its website": the payout wallet signed for this site in its openapi.json (sitesig.py). Its own card
    in its own words, because it is weaker than a payout proof and must not read like one."""
    if not signature:
        return ""
    many = len(signature["addresses"]) > 1
    items = "".join(f"<li><code>{esc(a)}</code></li>" for a in signature["addresses"])
    names = payout.dns_names(host.split(":")[0])
    if names:
        nets = {r.get("pay_to"): payout.network_id(r.get("network")) for r in rows if r.get("network")}
        records = "\n".join(f"{payout.DNS_LABEL}{names[0]}  TXT  \"v=x402payto1; a={a}"
                            + (f"; c={nets[a]}" if nets.get(a) else "") + "\"" for a in signature["addresses"])
        step = ('Run this service? One DNS record per wallet turns this into a payout proof, which a hacked website '
                f'can\'t change. Check {"each wallet" if many else "the wallet"} against your own records first:</p>'
                f'<textarea rows="{2 * len(signature["addresses"]) + 1}" readonly onclick="this.select()">{esc(records)}</textarea>'
                '<p class="muted">Take payments at any other wallet? Add a record for it too. '
                '<a href="../verify.html">How it works</a>.')
    else:
        step = ('Run this service? <a href="../verify.html">Publish a payout proof</a> too: agents can check it before '
                'they pay.')
    return (f'<div class="card"><h2>Signed on its website</h2><p>{"These payout wallets" if many else "This payout wallet"} '
            f'signed for this site, in the site\'s own openapi.json:</p><ul>{items}</ul>'
            f'<p class="muted">So whoever holds the wallet also vouched for this site. It is weaker than a payout proof: the '
            f'signature sits on the same web server as the payment request, so someone who took over the server could '
            f'replace both. It doesn\'t count as a payout proof and doesn\'t change the grade. This is the ownership '
            f'signature x402scan reads, checked here by the board.</p><p class="muted">{step}</p></div>')


def seller_page(host, rows, levels, proofs, host_notes, site, onchain, teppi_kept=None, looks=None, signature=None,
                gone=None):
    grade, avg = host_grade(rows)
    level = best_level(levels)
    verified = level in ("dns_signed", "site_signed")
    dns = level == "dns"
    color = GRADE_COLOR.get(grade, "#8a8a85")
    names = Counter(r["service_name"] for r in rows if r.get("service_name"))
    name = (sanitize.seller_text(names.most_common(1)[0][0]) if names else None) or host
    grades = Counter(r["grade"] for r in rows)
    red = sum(1 for r in rows if any(severity(f) == "red" for f in r["flags"]))
    body = [f'<p class="muted"><a href="../index.html">Settle Watch</a> / <a href="../sellers.html">Sellers</a></p>',
            f'<div class="top"><div class="grade" style="background:{color};color:{color}">{esc(grade or "—")}</div>'
            f'<div><h1>{esc(name)}</h1><p class="sub"><code>{esc(host)}</code>'
            + (f' · <a href="https://{esc(site)}" rel="nofollow noopener">{esc(site)} ↗</a>' if site else "")
            + "</p></div></div>"]
    summary = [f"{len(rows)} listed endpoint{'s' if len(rows) != 1 else ''}"]
    if avg is not None:
        summary.append(f"average score {avg}/100")
    summary.append(", ".join(f"{n}×{g}" for g, n in sorted(grades.items(), key=lambda kv: "ABCDF—".find(kv[0] or "—"))))
    if red:
        summary.append(f"{red} with a red flag")
    from .report import listed_on
    cats = {c for r in rows for c in listed_on(r)}
    names_ = [n for k, n in (("bazaar", "Coinbase x402 Bazaar"), ("circle", "Circle Agent Marketplace"),
                             ("mpp", "MPP directory"), ("l402", "402 Index (L402)"),
                             ("self", "the seller's own manifest")) if k in cats]
    if names_:
        summary.append("listed on " + " and ".join(names_))
    body.append(f'<div class="card"><h2>Summary</h2><p>{esc(" · ".join(summary))}</p>'
                f'<p class="muted">What a grade covers: each endpoint is checked about once a day without paying. Does it '
                f'answer, how fast, do the price and payout address it asks for match its listing, and does it have paying '
                f'customers. The board never pays, so it can\'t tell whether the service delivers what it sells: an A '
                f'means nothing wrong was found, not that the service is good. '
                f'<a href="../method.html">Method and limits</a>. Grades aren\'t paid for: sellers can\'t buy '
                f'a better grade or a badge.</p></div>')
    av = availability_30d(rows)
    if av:
        span = (f"the last {av['history_days']} days" if av["history_days"] and av["history_days"] < config.AVAILABILITY_DAYS
                else f"the last {config.AVAILABILITY_DAYS} days")
        below = av["endpoints_below_bar"]
        verdict = ("Every endpoint is at or above 99%." if not below else
                   f"{below} of {av['endpoints_measured']} endpoint{'s' if av['endpoints_measured'] != 1 else ''} "
                   f"below 99%.")
        body.append(f'<div class="card"><h2>Availability</h2><p><b>{esc(pct(av["average"]))}</b> of checks answered over '
                    f'{esc(span)}. {esc(verdict)}</p><p class="muted">Coinbase features Bazaar listings that are available '
                    f'at least 99% of the time over 30 days (above 99.5% gets priority), measured by its own probe. These '
                    f'are the board\'s unpaid checks: a second opinion, not Coinbase\'s number. Not showing up in the '
                    f'Bazaar? <a href="../listing.html">Run the free listing check</a>.</p></div>')
    if gone:
        body.append(f'<div class="card"><h2>DNS record gone</h2><p>This seller had a payout proof in its DNS until '
                    f'{esc(gone["last_seen"][:10])}. The board finds no working one there now. The seller may have taken it down on '
                    f'purpose. If the endpoints ask for a different wallet than before, check with the seller first.</p></div>')
    if proofs:
        items = "".join(
            f'<li><code>{esc(p["address"])}</code>: {esc(LEVEL_TEXT.get(p["level"], p["level"]))}</li>' for p in proofs)
        body.append(f'<div class="card"><h2>Payout address</h2><ul>{items}</ul>'
                    f'<p class="muted">Proofs are published by the seller and re-checked daily. '
                    f'<a href="../verify.html">How payout verification works</a>.</p></div>')
    else:
        body.append('<div class="card"><h2>Payout address</h2><p>Not verified. '
                    + ("This seller hasn't published a payout proof." if signature else
                       'Nothing yet proves that the wallet these endpoints ask to be paid belongs to this seller.')
                    + '</p><p class="muted">Run this service? '
                    '<a href="../verify.html">Verify your payout address</a>: free, about five minutes, no transaction.</p></div>')
    if level not in ("dns_signed", "site_signed", "dns"):  # a real proof already says more
        body.append(site_signature_card(host, rows, signature))
    if looks:
        body.append(f'<div class="card"><h2>Possible impostor</h2><p>This seller first appeared '
                    f'{esc((looks.get("first_seen") or "")[:10])}, and {esc(looks["reason"])}, listed since '
                    f'{esc((looks.get("other_since") or "")[:10])}. Make sure this is the seller you meant: '
                    f'<a href="{esc(slug(looks["resembles"]))}.html">compare with {esc(looks["resembles"])}</a>.</p>'
                    f'<p class="muted">A copy of an established seller, often cheaper, is a known way to take an '
                    f'agent\'s payment. Some matches are coincidences; this is a warning, not a verdict.</p></div>')
    if teppi_kept:
        items = "".join(f'<li><code>{esc(a)}</code>: <a href="{esc(teppi.link(a))}" rel="nofollow noopener">evidence on '
                        f'Teppi ↗</a></li>' for a in teppi_kept)
        body.append(f'<div class="card"><h2>Delivery record from Teppi</h2><p>Teppi paid for calls to '
                    f'{"this address" if len(teppi_kept) == 1 else "these addresses"} and got nothing usable back:</p>'
                    f'<ul>{items}</ul><p class="muted">This is Teppi\'s finding from calls it paid for, shown next to '
                    f'this page\'s grade and not counted in it. The grade covers what the board measures without paying. '
                    f'<a href="https://teppi.xyz" rel="nofollow noopener">About Teppi ↗</a></p></div>')
    tp = teppi_pages(rows)
    if tp:
        items = "".join(f'<li><code>{esc(a)}</code>: <a href="{esc(teppi.link(a))}" rel="nofollow noopener">'
                        f'its record on Teppi ↗</a></li>' for a in tp)
        body.append(f'<div class="card"><h2>Paid-call record on Teppi</h2><p>Teppi pays for calls and records what '
                    f'comes back. Its page for {"this payout address" if len(tp) == 1 else "each payout address"}:</p>'
                    f'<ul>{items}</ul><p class="muted">The board checks where the money goes without paying; Teppi '
                    f'checks what a paid call returns. Teppi\'s results are its own and aren\'t counted in this '
                    f'page\'s grade. Where Teppi hasn\'t paid an address, its page says nothing was measured.</p></div>')
    if host_notes:
        items = "".join(f'<li>{esc(n.get("note") or "")} <span class="muted">({esc(n.get("added") or "")})</span></li>'
                        for n in host_notes)
        body.append(f'<div class="card"><h2>Confirmed by the seller</h2><ul>{items}</ul></div>')
    if onchain:
        body.append(f'<div class="card"><h2>Real payments on Base and Solana (30 days)</h2><p>{onchain["payments"]:,} payments from '
                    f'{onchain["payers"]:,} wallets, ${onchain["usd"]:,.2f} in USDC'
                    + (f', {round(100 * onchain["own_share"])}% from the seller\'s own wallets' if onchain["own_share"] else "")
                    + '.</p><p class="muted">All USDC received by the addresses these endpoints ask to be paid to.</p></div>')
    trs = []
    any_teppi = any(r.get("teppi") for r in rows)
    any_vet = any(r.get("vet402") for r in rows)
    for r in sorted(rows, key=lambda r: (-(r["score"] or -1), r["resource"])):
        path = r["resource"].split(host, 1)[-1] or "/"
        g = r["grade"] or "—"
        u30 = r.get("uptime_30d")
        low = ' style="color:var(--warn)"' if u30 is not None and u30 < config.CURATION_BAR else ""
        check = (f' <a class="muted" href="{esc(listing_link(r["resource"], "../"))}">listing check</a>'
                 if (r.get("protocol") or "x402") == "x402" else "")
        trs.append(f'<tr><td><code>{esc(path)}</code>{check}<br>{chips(r["flags"])}</td>'
                   f'<td class="g" style="color:{GRADE_COLOR.get(g, "inherit")}">{esc(g)}</td>'
                   f'<td>{esc("—" if r["uptime"] is None else str(round(100 * r["uptime"])) + "%")}</td>'
                   f'<td{low}>{esc(pct(u30))}</td>'
                   f'<td>{esc("—" if r["listed_usd"] is None else "$" + format(r["listed_usd"], ".4f").rstrip("0").rstrip("."))}</td>'
                   f'<td>{esc((r.get("protocol") or "x402").upper())}</td>'
                   + (f'<td>{teppi_cell(r.get("teppi"))}</td>' if any_teppi else "")
                   + (f'<td>{vet402_cell(r.get("vet402"))}</td>' if any_vet else "") + '</tr>')
    body.append('<div class="card"><h2>Endpoints</h2><div class="wrap"><table><thead><tr><th>Endpoint</th><th>Grade</th>'
                '<th>Answered (7 days)</th><th>30 days</th><th>Listed price</th><th>Protocol</th>'
                + ('<th>Teppi (paid calls)</th>' if any_teppi else "")
                + ('<th>Delivered (vet402, 30 days)</th>' if any_vet else "") + '</tr></thead><tbody>'
                + "".join(trs) + "</tbody></table></div>"
                + ('<p class="muted">The Teppi column is Teppi\'s result from calls it paid for, read from its daily '
                   'index; it isn\'t part of the grade. Each links to Teppi\'s signed scorecard.</p>' if any_teppi else "")
                + ('<p class="muted">The Delivered column is <a href="https://vet402.com" rel="nofollow noopener">vet402</a>\'s '
                   'record of paid calls it watched in the last 30 days (CC BY 4.0). It isn\'t part of the grade, and a '
                   'call or two proves little either way, and a seller that recognizes vet402\'s wallets could treat it '
                   'differently (<a href="https://vet402.com/observatory/methodology" rel="nofollow noopener">their '
                   'methodology</a>). Each links to vet402\'s evidence.</p>' if any_vet else "")
                + "</div>")
    if config.PUBLIC_API:
        body.append(
            f'<div class="card"><h2>Get alerts</h2><p>An email after the next check when an endpoint here stops '
            f'answering or comes back, asks to be paid at a different wallet, lists a new wallet in its payout proof, loses that proof, or drops out of the Bazaar. Price changes, '
            f'new listings and the 99% availability bar come together in one email a day at most. Nothing otherwise.</p>'
            f'<form class="alert" method="post" action="{esc(config.PUBLIC_API)}/v1/alerts/subscribe">'
            f'<input type="hidden" name="host" value="{esc(host)}">'
            f'<input class="hp" type="text" name="website" tabindex="-1" autocomplete="off" aria-hidden="true">'
            f'<input type="email" name="email" required placeholder="you@example.com" aria-label="Email">'
            f'<button type="submit">Watch {esc(host)}</button></form>'
            f'<p class="muted">You\'ll get a confirmation link first. Unsubscribe in one click from any alert.</p></div>')
    url = f"{BOARD}seller/{host}.html"
    label, _ = badge_state(grade, verified, red, dns)
    snippet = (f'<a href="{url}"><img src="{BOARD}badge/{host}.svg" alt="Settle Watch: {label}"></a>')
    md_snippet = f'[![Settle Watch: {label}]({BOARD}badge/{host}.svg)]({url})'
    body.append('<p class="muted">Run this service? <a href="../pro.html">See what sellers get</a>, '
                'including checks on every endpoint.</p>')
    if verified and not red:
        intro = ('Your payout address is proven. Show buyers and their agents: the badge links here, where anyone can '
                 'see the proof, and it updates every time the board refreshes.')
    elif red:
        intro = 'The badge shows the red flag above until it is fixed. It updates every time the board refreshes.'
    elif dns:
        intro = ('Your DNS record confirms your payout address, and the badge says so. Add a '
                 '<a href="../verify.html">wallet signature</a> to the record and it will say '
                 '<b>payout verified</b>. It updates every time the board refreshes.')
    else:
        intro = ('Publish a <a href="../verify.html">payout proof</a> (free, about five minutes) and this badge turns '
                 'green and says <b>payout verified</b>. It updates every time the board refreshes.')
    body.append(f'<div class="card"><h2>Badge for your site</h2><p><img src="../badge/{esc(host)}.svg" '
                f'alt="Settle Watch: {esc(label)}"></p><p>{intro}</p>'
                f'<p class="muted">HTML, for your site:</p>'
                f'<textarea rows="3" readonly onclick="this.select()">{esc(snippet)}</textarea>'
                f'<p class="muted">Markdown, for a README or docs:</p>'
                f'<textarea rows="2" readonly onclick="this.select()">{esc(md_snippet)}</textarea></div>')
    body.append(f'<p class="muted">Updated {esc(db.now())}. Data: <a href="../scores.json">scores.json</a> · '
                f'<a href="../payouts.json">payouts.json</a> · <a href="../method.html">Method and limits</a>. '
                f'Questions or corrections: reply to any board email.</p>')
    desc = f"{name} ({host}) on Settle Watch: grade {grade or 'not graded'}, {len(rows)} endpoints" + \
           (", payout address verified" if verified else ", payout address verified in DNS" if dns else "")
    return (page(f"{name}: Settle Watch", "".join(body), desc, alternate=f"{slug(host)}.md"),
            badge_svg(grade, verified, red, dns), grade, "signed" if verified else "DNS" if dns else "", name)


JSON_ENDPOINT_CAP = 1000  # per host; listing farms have tens of thousands


def seller_json(host, rows, proofs, name, onchain=None, checked_at=None, held=None, teppi_kept=None, looks=None,
                forwarded=None, signature=None, gone=None):
    """Machine-readable seller record: what the check-before-you-pay API reads."""
    from .report import listed_on
    grade, avg = host_grade(rows)
    ranked = sorted(rows, key=lambda r: (r["grade"] in (None, "—"), -(r["probes"] or 0)))
    eps = []
    for r in ranked[:JSON_ENDPOINT_CAP]:
        eps.append({
            "resource": r["resource"],
            "grade": r["grade"] if r["grade"] not in (None, "—") else None,
            "score": r["score"] if r["grade"] not in (None, "—") else None,
            "uptime": r["uptime"],
            "uptime_30d": r.get("uptime_30d"),
            "probes_30d": r.get("probes_30d"),
            "history_days": r.get("history_days"),
            "p50_latency_ms": r["p50_latency_ms"],
            "probes": r["probes"],
            "listed_usd": r["listed_usd"],
            "network": r.get("network"),
            "listed_pay_to": r.get("pay_to"),
            "protocol": r.get("protocol") or "x402",
            "listed_on": listed_on(r),
            "payee_name": r.get("payee_name"),  # ENS name its 402 declares (payee-name draft), unverified here
            "category": r.get("category"),
            "teppi_kept_payments": bool(r.get("teppi_kept")),  # on Teppi's list; Teppi's finding, not in the grade
            # Teppi's line in its daily index (calls Teppi paid for). Beside the grade, never in it.
            "teppi": ({k: r["teppi"].get(k) for k in ("tier", "band", "sample_count", "defects", "scorecard")}
                      if r.get("teppi") else None),
            # vet402's record of paid calls it watched (30 days, CC BY 4.0). Beside the grade, never in it.
            "vet402": ({k: r["vet402"].get(k) for k in ("attempts", "delivered", "not_delivered", "last_delivered",
                                                         "record_url")} if r.get("vet402") else None),
            "flags": [{"code": f, "severity": severity(f), "text": FLAG_TEXT.get(f, f)} for f in r["flags"]],
        })
    level = best_level({p["level"] for p in proofs})
    return {
        "host": host,
        "name": name,  # written by the seller; cleaned of links and instruction-like text (sanitize.py)
        "generated_at": db.now(),
        # A new seller that closely resembles an established one (lookalike.py). A warning, not red.
        "lookalike": ({k: looks.get(k) for k in ("resembles", "reason", "first_seen", "other_since")}
                      if looks else None),
        "grade": grade,
        "average_score": avg,
        "endpoints_total": len(rows),
        "endpoints_graded": sum(1 for r in rows if r["grade"] not in (None, "—")),
        "red_flag_endpoints": sum(1 for r in rows if any(severity(f) == "red" for f in r["flags"])),
        "availability_30d": availability_30d(rows),
        "payout": {
            "verified": level in ("dns_signed", "site_signed"),
            "best_level": level,
            # family: the proof's chain family (spec 3.1 n=), null for an untagged non-EVM proof. Only proofs in a
            # quote's family can contradict it (spec 6.2).
            # network: set when the proof is scoped to one network (spec 3.1 c=): it counts only for quotes there.
            # An address scoped to several networks appears once per network.
            "proofs": [{"address": p["address"], "level": p["level"],
                        **({"family": p["family"]} if p.get("family") else {}),
                        **({"network": n} if n else {})}
                       for p in proofs for n in (sorted(p["networks"]) if p.get("networks") else [None])],
            # When the board last read this seller's DNS record and payout file (at most daily). Clients that
            # want fresher than that read DNS themselves, as x402-trust-guard does by default.
            "checked_at": checked_at,
            # New addresses waiting out the hold (spec section 7): not counted yet.
            "held": held or [],
            # A relay's validly signed forwarded list (spec 3.2): publishers' addresses it pays on their behalf.
            # They read "forwarded", never verified, and never as a contradiction.
            "forwarded": sorted(forwarded or []),
            # A DNS record that was there and isn't now (payout.gone): when it was last read, and what it listed.
            **({"gone": {"last_seen": gone["last_seen"], "addresses": gone["addresses"]}} if gone else {}),
        },
        # The wallet signed for this site in its openapi.json (sitesig.py). Outside "payout" on purpose: it is not a
        # payout proof, and nothing that decides a verdict or a grade reads it.
        "site_signature": ({"addresses": signature["addresses"], "checked_at": signature["checked_at"],
                            "is_payout_proof": False} if signature else None),
        "onchain": ({k: onchain.get(k) for k in ("usd", "payments", "payers", "own_share") if k in onchain}
                    if onchain else None),
        # Teppi's record (teppi.xyz): payout addresses whose paid calls returned nothing usable. Beside the grade.
        "teppi": {"kept_payments": [{"address": a, "evidence": teppi.link(a)} for a in (teppi_kept or [])],
                  # Teppi's page for each Base payout address: what its paid calls got back, or that it has none.
                  "seller_pages": [{"address": a, "url": teppi.link(a)} for a in teppi_pages(rows)]},
        "page": f"{BOARD}seller/{slug(host)}.html",
        "endpoints": eps,
    }


def method_page():
    """What the verdicts mean, what each flag is based on, and what none of it can promise."""
    order = {"red": 0, "warn": 1, "info": 2, "good": 3}
    label = {"red": "Red flag", "warn": "Warning", "info": "Information", "good": "Good"}
    rows = sorted(FLAG_TEXT.items(), key=lambda kv: (order.get(severity(kv[0]), 9), kv[0]))
    flags = "".join(f'<tr><td><code>{esc(code)}</code></td><td>{esc(text)}</td><td>{label.get(severity(code), "")}</td></tr>'
                    for code, text in rows)
    independence = ("Grades and findings are never for sale. The seller plan pays for reports and a listing review. "
                    "It doesn't change how a service is checked or graded, and any seller can get every-cycle checks "
                    "free by signing up for alerts." if config.SELLER_PLAN else
                    "Grades and findings are never for sale, and sellers can't pay Settle Watch for anything. "
                    "Any seller can get every-cycle checks free by signing up for alerts.")
    body = f"""<p class="muted"><a href="index.html">Settle Watch</a> / Method and limits</p>
<h1>Method and limits</h1>
<p class="sub">What the board checks, what its answers mean, and what they can't promise.</p>
<div class="card"><h2>What is checked</h2>
<p>Every endpoint listed in Coinbase's x402 Bazaar, Circle's Agent Marketplace, the MPP directory and 402 Index (L402) is asked for its
price about once a day <b>without paying</b> (every cycle for endpoints someone watches). The answer (network, amount, the address to pay) is compared with the
listing and with earlier answers. USDC payments to each service's payout addresses are counted on Base and Solana.
Sellers can publish a signed <a href="verify.html">payout proof</a>.</p></div>
<div class="card"><h2>Verdicts (check API, MCP tool and x402-trust-guard)</h2><ul>
<li><b>avoid</b>: money would go somewhere it shouldn't. The endpoint switched to a wallet nothing it listed names, asks
to be paid at a burn address or a non-public address, or asks for an address that contradicts the payout proof the
seller published. Each is a direct observation of the endpoint's own 402 answer.</li>
<li><b>caution</b>: it works, but something needs a look: a price well above its listing (often a stale listing), a
wallet its listing doesn't name, flaky or slow answers, a C/D/F grade, too few checks to grade, or data more than a day old.</li>
<li><b>ok</b>: graded A or B on recent data, with payment terms that match its listing and nothing contradicting its
payout address.</li>
<li><b>unknown</b>: the seller isn't in any catalog the board reads.</li></ul>
<p>Grades (A–F) rank reliability and listing accuracy; they are not a safety verdict on their own.</p></div>
<div class="card"><h2>What it can't tell you</h2><ul>
<li><b>Whether you'll get what you pay for.</b> Checks never pay, so delivery after payment isn't tested.</li>
<li><b>Whether a seller is honest or solvent.</b> An unsigned payout proof shows that the domain or site
lists the wallet. A signed one also shows that the wallet's holder agreed. Nothing more.</li>
<li><b>Whether "Signed on its website" still holds after a break-in.</b> That label means the payout wallet signed for the
site in its openapi.json. Someone who takes over the web server can replace the signature and the wallet together, so it
isn't a payout proof and doesn't change a grade or a verdict.</li>
<li><b>What happened since the last check.</b> Data refreshes about every six hours; answers say how old they are, and
anything over a day old is never "ok".</li>
<li><b>Payments elsewhere.</b> Only USDC on Base and Solana is counted. Services that hand out a new address for every
payment, or whose addresses aren't all counted yet, show no payment numbers rather than partial ones.</li></ul></div>
<div class="card"><h2>If the check can't be reached</h2>
<p>x402-trust-guard lets the payer choose: <code>onError: "allow"</code> (default, the payment goes ahead) or
<code>"block"</code>. Unknown sellers and caution verdicts are allowed by default and can be blocked the same way.</p></div>
<div class="card"><h2>How the numbers are counted</h2><ul>
<li>Headline counts cover endpoints listed now. Delisted ones stay in <a href="scores.json">scores.json</a>.</li>
<li>A service is a distinct host. Hosts paid at exactly the same addresses are shown as one service in payment tables,
and every payment total counts each address once.</li>
<li>Paid-call counts come from Coinbase's catalog; payment counts come from the chain. They differ, and both are shown.</li></ul></div>
<div class="card"><h2>Independence and corrections</h2>
<p>{independence} A seller who thinks a finding is wrong can reply to any board email; confirmed intended terms
(an example offer, a price that depends on the request) are recorded as owner notes and shown as such. The code is
<a href="https://github.com/benmcalillycreative/x402-trust-board">public</a>.</p></div>
<div class="card wrap"><h2>Every flag</h2><table><thead><tr><th>Code</th><th>Meaning</th><th>Level</th></tr></thead>
<tbody>{flags}</tbody></table></div>"""
    return page("Method and limits: Settle Watch", body,
                "How Settle Watch checks agent-payable APIs, what its verdicts mean, and what they can't promise.")


PRIVACY_CONTACT = "ben@settlewatch.com"


def privacy_page():
    """What the check API, the MCP connector and the alert sign-ups receive and keep, and for how long."""
    mail = esc(PRIVACY_CONTACT)
    plan_privacy = (" Seller-plan payments are recorded with the paying wallet and the period paid for."
                    if config.SELLER_PLAN else "")
    body = f"""<p class="muted"><a href="index.html">Settle Watch</a> / Privacy</p>
<h1>Privacy</h1>
<p class="sub">What Settle Watch receives when you use it, what it keeps, and for how long.</p>
<div class="card"><h2>The board</h2>
<p>The board's pages are static files. Settle Watch adds no cookies, analytics or trackers to them. The data on them
comes from public sources: marketplace listings, sellers' own unpaid 402 answers, public blockchains and the payout
proofs sellers publish.</p></div>
<div class="card" id="data"><h2>Using the data</h2>
<p>The bulk files (<code>scores.json</code>, <code>onchain.json</code>, <code>payouts.json</code>) are free to use,
including commercially, with credit to Settle Watch (settlewatch.com). Please don't republish, mirror or resell them as
a dataset, in whole or in substantial part, without asking first: write to {mail}. They come as is, with no warranty.
Payout proofs themselves are the sellers' own public DNS records and files, and anyone can read them directly.</p></div>
<div class="card"><h2>Checks (MCP connector and check API)</h2>
<p>A check sends Settle Watch the URL you are about to pay and, if you pass it, the payment address from its 402 answer.
A listing check sends an endpoint URL and its HTTP method. Nothing is needed to identify you: there are no accounts and
no keys for the free checks.</p><ul>
<li><b>Per seller, not per person.</b> Settle Watch keeps a daily count of checks for each seller domain, without the
path, the payment address or anything about who asked. These counts are kept for 120 days.</li>
<li><b>Usage totals.</b> Daily totals of free and paid checks are kept for 400 days. For paid checks they include the
paying wallet address, which is already public on the blockchain the payment settles on.</li>
<li><b>Free limit.</b> To enforce the free daily limit, calls are counted per network address and per MCP session.
Those counters expire after one day.</li>
<li><b>Listing checks.</b> To answer, Settle Watch passes the endpoint URL and method to Coinbase's public x402
validator, and looks its payout address up in Coinbase's merchant list. A REST listing result is cached for ten minutes.</li>
<li><b>Payout proofs.</b> Settle Watch may read a seller's <code>_x402-payto</code> DNS record through a public
DNS-over-HTTPS resolver (Cloudflare).</li></ul>
<p>The service runs on Cloudflare, which processes requests (including network addresses) to deliver them, under
<a href="https://www.cloudflare.com/privacypolicy/">its own privacy policy</a>.</p></div>
<div class="card"><h2>Email alerts</h2>
<p>If you sign up for alerts, Settle Watch keeps your email address and the seller you want to hear about. Unconfirmed
sign-ups are deleted after 7 to 30 days. Confirmed ones are kept until you unsubscribe, which every alert email
lets you do in one click.{plan_privacy}</p></div>
<div class="card"><h2>What isn't done</h2>
<p>Settle Watch doesn't sell or share what it receives, doesn't use it for advertising, and doesn't build profiles of
the people or agents that use it. What it publishes is aggregate: daily counts of checks, and for paid checks the
paying wallets in shortened form (the full addresses are already public on-chain).</p></div>
<div class="card"><h2>Contact</h2>
<p>Questions, or a request to delete something: <a href="mailto:{mail}">{mail}</a>.</p></div>"""
    return page("Privacy: Settle Watch", body,
                "What Settle Watch receives when you use its checks, MCP connector and alerts, what it keeps, and for how long.")


def pro_page():
    """What sellers get. The paid plan and its x402 USDC form (worker/src/plan.js) show only with config.SELLER_PLAN."""
    api = esc(config.PUBLIC_API)
    opts = "".join(f'<option value="{m}"{" selected" if m == 1 else ""}>{m} month{"s" if m > 1 else ""}: '
                   f'{plans.price(m)}</option>' for m in plans.MONTHS)
    form = (
        f'<form class="alert stack" method="post" action="{api}/v1/plan/start">'
        f'<input class="hp" type="text" name="website" tabindex="-1" autocomplete="off" aria-hidden="true">'
        f'<input type="text" name="host" required placeholder="Your domain, e.g. api.example.com" aria-label="Your domain" '
        f'inputmode="url" pattern="[A-Za-z0-9.:/-]+">'
        f'<input type="email" name="email" required placeholder="you@example.com" aria-label="Email for receipts and alerts">'
        f'<select name="months" aria-label="How long">{opts}</select>'
        f'<button type="submit">Pay with USDC</button></form>'
        f'<p class="muted">You\'ll get a wallet page for USDC on Base: Coinbase Wallet, MetaMask, Rabby or any wallet that '
        f'connects in the browser. Paying from code works too (it\'s an x402 endpoint; raise your client\'s $1 default '
        f'cap). Nothing renews or charges by itself: {plans.REMIND_DAYS} days before the end date we email one link to '
        f'pay for more time, and paying early adds on top. Don\'t pay it and the plan simply ends; free alerts carry on.</p>'
    ) if config.PUBLIC_API else ''
    ask = (
        f'<details><summary>Questions first?</summary>'
        f'<form class="alert stack" method="post" action="{api}/v1/alerts/pro">'
        f'<input class="hp" type="text" name="website" tabindex="-1" autocomplete="off" aria-hidden="true">'
        f'<input type="email" name="email" required placeholder="you@example.com" aria-label="Email">'
        f'<input type="text" name="host" placeholder="Your service, e.g. api.example.com" aria-label="Your service" '
        f'inputmode="url" pattern="[A-Za-z0-9.:/-]+">'
        f'<textarea name="note" rows="3" placeholder="Your question" aria-label="Question"></textarea>'
        f'<button type="submit">Ask</button></form></details>'
    ) if config.PUBLIC_API else '<p>Reply to any board email, or open an issue on the board\'s GitHub, and say which service you run.</p>'
    body = (
        '<p class="muted"><a href="index.html">Settle Watch</a> / For sellers</p>'
        '<h1>For sellers</h1>'
        '<p class="sub">Get listed, stay listed, and know the moment something breaks. Agents check the board before '
        'they pay, and Coinbase features only listings that stay up.</p>'
        '<div class="card"><h2>Free, for everyone</h2><ul>'
        '<li><a href="listing.html">Listing check</a>: is your endpoint in the Bazaar, and if not, exactly why. It runs '
        'Coinbase\'s own validator, looks up your payout address in Coinbase\'s merchant list, and gives a fix for '
        'each problem</li>'
        '<li>Your grade, endpoints, 30-day availability and payout proofs on your own <a href="sellers.html">seller '
        'page</a>, with a badge for your site</li>'
        '<li><a href="verify.html">Payout verification</a>: a DNS record and one signature, and agents can tell your '
        'wallet from a hijacker\'s</li>'
        '<li>Alerts when an endpoint stops answering, drops out of the Bazaar, falls below 99% over 30 days, or '
        'changes price or wallet</li>'
        '<li>Every one of your endpoints checked every cycle, once you sign up for alerts on your seller page</li>'
        '</ul><p><b>All of this is free, and grades are never for sale.</b> Sellers can\'t pay Settle Watch for '
        'anything: not a grade, a badge or a place on the board.</p></div>'
    )
    if config.SELLER_PLAN:
        body += (
            '<div class="card"><h2>Seller plan: $11.99 a month</h2>'
            '<p><b>Grades are never for sale.</b> The plan changes how much you\'re told, not how you\'re graded. '
            'Your grade, badge and payout verification are the same whether you pay or not.</p>'
            '<p>Settle Watch is uptime monitoring for the part of your API that takes payment, and it keeps the same '
            'record buyers\' agents check before they pay you. That record is free on your seller page, and signing up for '
            'free alerts moves every one of your endpoints onto every-cycle checks. The seller plan adds what the free tier '
            'doesn\'t: a monthly report for each endpoint against Coinbase\'s 99% availability bar for featured listings, '
            'with every failed check and what it returned, and a listing review that runs Coinbase\'s own validator across '
            'all your routes and tells you what to fix and what to send Coinbase for your Agentic.Market card.</p>'
            '<p>Per seller: one domain and all of its endpoints. Paid in USDC on Base, a month at a time or up to a year '
            'ahead. No invoices, no card, no subscription to cancel.</p>'
            '<p class="muted">The availability numbers are the board\'s unpaid checks, a second opinion next to '
            'Coinbase\'s own probe.</p>'
            f'{form}{ask}</div>'
        )
    else:
        body += ('<div class="card"><h2>Questions?</h2><p>About your listing, a finding, or a payout proof: ask here '
                 'or reply to any board email.</p>'
                 f'{ask.replace("<details><summary>Questions first?</summary>", "<details open><summary>Ask</summary>")}</div>')
    return page("For sellers: Settle Watch", body,
                "What sellers of agent-payable APIs get from Settle Watch, free.")


LISTING_JS = """
(function(){
var API=document.getElementById('lc').dataset.api;
var f=document.getElementById('lc'),out=document.getElementById('out'),btn=f.querySelector('button');
function el(t,c,txt){var e=document.createElement(t);if(c)e.className=c;if(txt!=null)e.textContent=txt;return e;}
var LABEL={pass:'OK',fail:'Fix',warn:'Check',info:'Note'};
var CLS={pass:'good',fail:'red',warn:'warn',info:''};
function show(d){
  out.textContent='';
  var card=el('div','card');
  card.appendChild(el('h2',null,d.listed?'Listed in the Bazaar':'Not listed in the Bazaar'));
  card.appendChild(el('p',null,d.summary));
  var meta=el('p','muted','Checked '+d.checked_at+(d.cached?' (cached for 10 minutes)':'')+'. '+(d.note||''));
  card.appendChild(meta);out.appendChild(card);
  var order={fail:0,warn:1,info:2,pass:3};
  (d.findings||[]).slice().sort(function(a,b){return order[a.status]-order[b.status];}).forEach(function(x){
    var c=el('div','card');var h=el('h2');
    h.appendChild(el('span','chip '+CLS[x.status],LABEL[x.status]));h.appendChild(document.createTextNode(' '+x.title));
    c.appendChild(h);if(x.detail)c.appendChild(el('p',null,x.detail));
    if(x.fix){var p=el('p');p.appendChild(el('b',null,'How to fix: '));p.appendChild(document.createTextNode(x.fix));c.appendChild(p);}
    out.appendChild(c);
  });
  if(d.board&&d.board.page){var p=el('p','muted');p.appendChild(document.createTextNode('Full history on your '));
    var a=el('a',null,'seller page');a.href=d.board.page;p.appendChild(a);p.appendChild(document.createTextNode('.'));out.appendChild(p);}
}
function run(url,method){
  out.textContent='';out.appendChild(el('p','muted','Checking with Coinbase\\u2019s validator\\u2026 this takes a few seconds.'));
  btn.disabled=true;
  fetch(API+'/v1/listing?url='+encodeURIComponent(url)+'&method='+method)
   .then(function(r){return r.json().then(function(j){return [r.status,j];});})
   .then(function(rj){btn.disabled=false;if(rj[0]!==200){out.textContent='';out.appendChild(el('p',null,rj[1].error||('Error '+rj[0])));return;}show(rj[1]);})
   .catch(function(){btn.disabled=false;out.textContent='';out.appendChild(el('p',null,'Couldn\\u2019t reach the check service. Try again in a minute.'));});
}
f.addEventListener('submit',function(e){e.preventDefault();var u=f.url.value.trim();var m=f.method.value;
  try{history.replaceState(null,'','?url='+encodeURIComponent(u)+(m==='POST'?'&method=POST':''));}catch(_){}
  run(u,m);});
var q=new URLSearchParams(location.search);
if(q.get('url')){f.url.value=q.get('url');if(q.get('method')==='POST')f.method.value='POST';run(f.url.value,f.method.value);}
})();
"""


PROOF_ORDER = ["dns_signed", "site_signed", "dns", "site"]
SHORT_LEVEL = {"dns_signed": "DNS + signature", "site_signed": "Site file + signature", "dns": "DNS", "site": "Site file"}


def proof_counts(levels, hosts):
    """(sellers with a payout proof, how many are signed) among the listed hosts: the totals proofs.html shows."""
    listed = {slug(h) for h in hosts} - {None}
    best = [best_level(set(m.values())) for h, m in levels.items() if slug(h) in listed]
    return (sum(1 for lv in best if lv in PROOF_ORDER), sum(1 for lv in best if (lv or "").endswith("_signed")))


def proofs_page(entries, total, manifest_only=0, held=None, outside=None):
    """proofs.html: every seller that proves its payout wallet, strongest first.

    entries: [(host, slug, name, level, n_addresses)]; total: sellers on the board."""
    held = held or {}
    entries = sorted(entries, key=lambda e: (PROOF_ORDER.index(e[3]), e[1]))
    n = len(entries)
    n_dns = sum(1 for e in entries if e[3].startswith("dns"))
    n_signed = sum(1 for e in entries if e[3].endswith("_signed"))
    share = f"{n / total * 100:.1f}" if total else "0"
    rows = "".join(
        f'<tr><td><a href="seller/{esc(s)}.html">{esc(s)}</a>'
        f'{f"<br><span class=muted>{esc(nm)}</span>" if nm and nm != s else ""}</td>'
        f'<td>{esc(SHORT_LEVEL[lv])}</td><td>{k}</td>'
        f'<td>{"new address on hold" if held.get(h) else ""}</td></tr>'
        for h, s, nm, lv, k in entries)
    table = (f'<div class="card wrap"><table><thead><tr><th>Seller</th><th>Proof</th><th>Addresses</th><th></th></tr>'
             f'</thead><tbody>{rows}</tbody></table></div>') if entries else \
        '<div class="card"><p>No seller publishes one yet. <a href="verify.html">Be the first</a>.</p></div>'
    outside = sorted(outside or [], key=lambda e: (PROOF_ORDER.index(e[1]), e[0]))
    out_rows = "".join(
        f'<tr><td><a href="https://{esc(h)}" rel="nofollow">{esc(h)}</a></td><td>{esc(SHORT_LEVEL[lv])}</td>'
        f'<td>{k}</td><td>{"new address on hold" if held.get(h) else ""}</td></tr>' for h, lv, k in outside)
    outside_html = (
        '<h2>Outside the catalogs</h2><p class="muted">These publish a proof but aren\'t listed in a catalog the board '
        'reads, so they have no seller page. Listed from '
        '<a href="https://github.com/benmcalillycreative/x402-trust-board/blob/main/proof-hosts.txt">proof-hosts.txt</a>.</p>'
        f'<div class="card wrap"><table><thead><tr><th>Domain</th><th>Proof</th><th>Addresses</th><th></th></tr>'
        f'</thead><tbody>{out_rows}</tbody></table></div>') if outside else ""
    extra = (f'<p class="muted">{manifest_only:,} more only list a wallet in their own x402 manifest. That is served by the '
             f'same server as the 402, so it can\'t catch a swap and doesn\'t count here.</p>') if manifest_only else ""
    body = (
        '<p class="muted"><a href="index.html">Settle Watch</a> / Payout proofs</p>'
        '<h1>Who proves their payout wallet</h1>'
        f'<p class="sub"><b>{n:,} of {total:,}</b> sellers ({share}%) publish a payout proof: {n_dns:,} in DNS, '
        f'{n_signed:,} signed by the payout wallet. An agent can check it before it pays, so a hijacked server '
        'can\'t quietly swap in its own wallet. How much of the money that covers: '
        '<a href="proven-share.html">the Settle Watch Index</a>.</p>'
        '<div class="card"><p><b>Run an x402 service?</b> <a href="verify.html">Publish your proof</a>: one DNS record, '
        'signed by your payout wallet, about ten minutes and free. You\'ll show up here on the next board run. '
        'DNS is the strongest kind: a server takeover can\'t change it. '
        '<a href="https://github.com/benmcalillycreative/x402-trust-board/blob/main/docs/payout-proof-spec.md">'
        'Read the spec</a>.</p></div>'
        f'{table}{extra}{outside_html}'
        '<p class="muted">Updated with every board run. New addresses wait out a 72-hour hold before they count '
        '(spec section 7). <a href="payouts.json">payouts.json</a> has the raw data.</p>')
    return page("Payout proofs: Settle Watch", body,
                f"{n:,} of {total:,} x402 sellers prove their payout wallet. See who, and publish yours.")


GRADE_RANK = {g: i for i, g in enumerate(["A", "B", "C", "D", "F"])}


CATEGORY_MIN_DAYS = 14
PROVEN_RANK = {"signed": 0, "DNS": 1}  # signed first, as before; an unsigned DNS record ahead of none


def categories_page(index, top=8, exclude=()):
    """categories.html: the best-graded sellers in each category. Ranked on what the board measures
    (grade, then endpoints watched), never on how good the content is. Sellers in `exclude` (listed
    under CATEGORY_MIN_DAYS, or flagged as look-alikes) aren't ranked."""
    by_cat = defaultdict(list)
    for name, s, grade, verified, n, cat in index:
        if grade in GRADE_RANK and s not in exclude:
            by_cat[cat].append((GRADE_RANK[grade], PROVEN_RANK.get(verified, 2), -n, s, name, grade, verified, n))
    sections = []
    for cat in categories.ORDER:
        sellers = sorted(by_cat.get(cat, []))[:top]
        if not sellers:
            continue
        rows = "".join(
            f'<tr><td><a href="seller/{esc(s)}.html">{esc(s)}</a>'
            f'{f"<br><span class=muted>{esc(nm)}</span>" if nm and nm != s else ""}</td>'
            f'<td class="g" style="color:{GRADE_COLOR.get(g, "inherit")}">{esc(g)}</td><td>{n}</td>'
            f'<td>{f"✓ {v}" if v else ""}</td></tr>' for *_, s, nm, g, v, n in sellers)
        total = len(by_cat[cat])
        sections.append(
            f'<h2 id="{esc(cat)}">{esc(categories.LABELS[cat])}</h2>'
            f'<p class="muted">Top {len(sellers)} of {total:,} graded sellers · '
            f'<a href="sellers.html#{esc(cat)}">see all</a></p>'
            f'<div class="card wrap"><table><thead><tr><th>Seller</th><th>Grade</th><th>Endpoints</th>'
            f'<th>Payout verified</th></tr></thead><tbody>{rows}</tbody></table></div>')
    body = (
        '<p class="muted"><a href="index.html">Settle Watch</a> / Categories</p>'
        '<h1>Best sellers by category</h1>'
        '<p class="sub">Sellers grouped by what their catalog listings describe, ranked by the board\'s grade: uptime, '
        'honest pricing and payout safety, then a verified payout address. The board doesn\'t judge how good the '
        'content is, only whether paying for it is safe. <a href="method.html">How grades work</a>.</p>'
        f'<p class="muted">Ranked here only after {CATEGORY_MIN_DAYS} days listed, and never while a seller closely '
        'resembles an established one.</p>'
        + "".join(sections))
    return page("Categories: Settle Watch", body,
                "The best-graded x402 and MPP sellers in each category, from market data to AI models.")


def listing_page():
    """'Why isn't my endpoint in the Bazaar?' A free check for sellers, run by the check API."""
    body = (
        '<p class="muted"><a href="index.html">Settle Watch</a> / Listing check</p>'
        '<h1>Why isn\'t my endpoint in the Bazaar?</h1>'
        '<p class="sub">Paste your paid endpoint. This runs Coinbase\'s own validator (the checks the Bazaar indexer '
        'runs), looks your payout address up in Coinbase\'s merchant list, and adds the board\'s 30-day availability '
        'against Coinbase\'s 99% bar for featured listings. Every problem comes with a fix. Free, nothing is paid.</p>'
        f'<div class="card"><form class="alert" id="lc" data-api="{esc(config.PUBLIC_API)}">'
        '<input type="text" name="url" required placeholder="https://api.example.com/v1/your-route" aria-label="Endpoint URL" '
        'inputmode="url" style="flex:3 1 320px;padding:8px 10px;border:1px solid var(--line);border-radius:8px;'
        'background:var(--bg);color:var(--ink);font:inherit">'
        '<select name="method" aria-label="HTTP method" style="padding:8px;border:1px solid var(--line);border-radius:8px;'
        'background:var(--bg);color:var(--ink);font:inherit"><option>GET</option><option>POST</option></select>'
        '<button type="submit">Check listing</button></form>'
        '<p class="muted">Same check from an agent: the <code>check_listing</code> tool on the MCP server '
        f'<code>{esc(config.PUBLIC_API)}/mcp</code>, or <code>GET {esc(config.PUBLIC_API)}/v1/listing?url=…</code>. '
        '30 checks a day per address.</p></div>'
        '<div id="out" aria-live="polite"></div>'
        '<div class="card"><h2>How a route gets into the Bazaar</h2><ol>'
        '<li>It answers an unpaid request with <b>402</b>, with the terms in the <code>PAYMENT-REQUIRED</code> header '
        '(x402 v2). Input validation that returns 400 before the payment middleware stops the indexer.</li>'
        '<li>It advertises an <code>extensions.bazaar</code> block: an example input that still gets a 402, and the '
        'schema that example validates against.</li>'
        '<li>A paid call settles through the CDP facilitator with <code>paymentPayload.resource</code> and '
        '<code>paymentPayload.extensions.bazaar</code> set. Indexing can take up to 15 minutes; '
        '<code>processing</code> isn\'t an error, and a resource with no settled payment for 30 days drops out.</li>'
        '<li>The Agentic.Market card (name, category, description) is curated by Coinbase: ask for it with an issue on '
        '<a href="https://github.com/coinbase/cdp-sdk/issues" rel="noopener">coinbase/cdp-sdk</a>.</li>'
        '<li>Featured placement needs 99% availability over 30 days on Coinbase\'s probe, complete metadata and live '
        'mainnet payments.</li></ol>'
        '<p class="muted">Source: Coinbase\'s <a href="https://docs.cdp.coinbase.com/x402/seller/get-discovered" '
        'rel="noopener">Get discovered</a> docs. Want this watched for you? Sign up for free alerts on your <a href="sellers.html">seller page</a>.</p></div>'
        f'<script>{LISTING_JS}</script>'
    )
    return page("Listing check: Settle Watch", body,
                "Why isn't my x402 endpoint in Coinbase's Bazaar? A free check with a fix for each problem.")


def build(conn, rows, outdir, onchain_hosts=None, log=print):
    """Write seller/, badge/ and sellers.html under outdir. Returns the number of pages."""
    from .report import website
    try:
        month_ago = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        payee_names = dict(conn.execute("SELECT resource, name FROM payee_names WHERE last_seen >= ?", (month_ago,)))
    except Exception:  # no table yet, or anything else: publish without it
        payee_names = {}
    try:
        kept = teppi.load(conn)
    except Exception:  # an outside list never stops a publish
        kept = {}
    try:
        tindex = teppi.load_index(conn)
    except Exception:
        tindex = {}
    try:
        vindex = vet402.load(conn)
    except Exception:
        vindex = {}
    try:
        looks_all = lookalike.load(conn)
    except Exception:
        looks_all = {}
    by_host = defaultdict(list)
    for r in rows:
        if r.get("delisted") or "delisted" in r["flags"]:
            continue
        r["payee_name"] = payee_names.get(r["resource"])
        r["teppi_kept"] = kept.get((r.get("pay_to") or "").lower())
        r["teppi"] = tindex.get(teppi.norm_url(r["resource"])) if tindex else None
        r["vet402"] = vindex.get(teppi.norm_url(r["resource"])) if vindex else None
        try:
            r["category"] = categories.categorize(r)
        except Exception:  # grouping is a nicety; never let it stop a publish
            r["category"] = "other"
        by_host[r["host"]].append(r)
    levels = payout.load(conn)
    conn.executescript(payout.SCHEMA)
    checked = dict(conn.execute("SELECT host, checked_at FROM payout_checks").fetchall())
    holding = payout.held(conn)
    fams = payout.families(conn)
    nets = payout.scopes(conn)
    fwd = payout.forwarded(conn)
    went = payout.gone(conn)
    proofs = defaultdict(list)
    for host, address, lv in ((h, a, l) for h, m in levels.items() for a, l in m.items()):
        proofs[host].append({"address": address, "level": lv, "family": fams.get(host, {}).get(address),
                             "networks": nets.get(host, {}).get(address)})
    try:
        site_signed = sitesig.load(conn)
    except Exception:  # a side note never stops a publish
        site_signed = {}
    all_notes = notes.load()
    chain = {h["host"]: h for h in (onchain_hosts or [])}
    (outdir / "seller").mkdir(parents=True, exist_ok=True)
    (outdir / "badge").mkdir(parents=True, exist_ok=True)
    index = []
    written = set()
    # Best-in-category ranks only sellers listed for CATEGORY_MIN_DAYS and not flagged as look-alikes.
    young_cut = (datetime.now(timezone.utc) - timedelta(days=CATEGORY_MIN_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    not_ranked = set()
    for host, hrows in by_host.items():
        s = slug(host)
        if not s:
            continue
        hn = [n for n in all_notes if note_host(n["match"]) == host.lower()]
        tk = sorted({r["teppi_kept"] for r in hrows if r.get("teppi_kept")})
        looks = looks_all.get(host.lower())
        html_text, svg, grade, verified, name = seller_page(
            host, hrows, set(levels.get(host, {}).values()), proofs.get(host, []), hn, website(host), chain.get(host), tk, looks,
            site_signed.get(host), went.get(host.split(":")[0]))
        (outdir / "seller" / f"{s}.html").write_text(html_text)
        (outdir / "badge" / f"{s}.svg").write_text(svg)
        sj = seller_json(host, hrows, proofs.get(host, []), name, chain.get(host),
                         checked.get(host.split(":")[0]), holding.get(host.split(":")[0]), tk, looks,
                         fwd.get(host.split(":")[0]), site_signed.get(host), went.get(host.split(":")[0]))
        (outdir / "seller" / f"{s}.json").write_text(json.dumps(sj, separators=(",", ":")))
        (outdir / "seller" / f"{s}.md").write_text(agentdocs.seller_md(sj))
        index.append((name, s, grade, verified, len(hrows), categories.seller_category(hrows)))
        written.add(s)
        first = min((r.get("first_seen") or "9999" for r in hrows), default="9999")
        if looks or first > young_cut:
            not_ranked.add(s)
    index.sort(key=lambda t: (t[1]))
    # Files for sellers that are no longer listed would otherwise pile up here forever (and count
    # against the host's file limit): keep only this run's.
    for sub, exts in (("seller", (".html", ".json", ".md")), ("badge", (".svg",))):
        for f in (outdir / sub).iterdir():
            if f.is_file() and f.suffix in exts and f.name[: -len(f.suffix)] not in written:
                f.unlink()
    lis = "".join(
        f'<tr data-cat="{esc(cat)}"><td><a href="seller/{esc(s)}.html">{esc(s)}</a><br><span class="muted">{esc(n if n != s else "")}</span></td>'
        f'<td>{esc(categories.LABELS[cat])}</td>'
        f'<td class="g" style="color:{GRADE_COLOR.get(g, "inherit")}">{esc(g or "—")}</td><td>{c}</td>'
        f'<td>{f"✓ {v}" if v else ""}</td></tr>' for n, s, g, v, c, cat in index)
    cat_counts = Counter(t[5] for t in index)
    cat_chips = '<p class="chips" id="cats"><a href="#" data-cat="" class="on">All</a> ' + " ".join(
        f'<a href="#{esc(c)}" data-cat="{esc(c)}">{esc(categories.LABELS[c])} <span class="muted">{cat_counts[c]:,}</span></a>'
        for c in categories.ORDER if cat_counts.get(c)) + "</p>"
    chip_js = ("<script>(function(){var cs=document.querySelectorAll('#cats a'),rs=document.querySelectorAll('tr[data-cat]');"
               "function pick(c){cs.forEach(function(a){a.classList.toggle('on',a.dataset.cat===c)});"
               "rs.forEach(function(r){r.style.display=!c||r.dataset.cat===c?'':'none'})}"
               "cs.forEach(function(a){a.addEventListener('click',function(e){e.preventDefault();pick(a.dataset.cat);"
               "history.replaceState(null,'',a.dataset.cat?'#'+a.dataset.cat:location.pathname)})});"
               "if(location.hash)pick(location.hash.slice(1))})();</script>")
    body = (f'<p class="muted"><a href="index.html">Settle Watch</a></p><h1>Sellers</h1>'
            f'<p class="sub">Run one of these? <a href="listing.html">Check why a route isn\'t in the Bazaar</a> · <a href="pro.html">What sellers get</a>. {len(index):,} sellers with endpoints listed in the x402 Bazaar, Circle\'s Agent Marketplace, the MPP directory or 402 Index (L402).</p>'
            f'<p class="muted">Grouped by what their catalog listings describe. <a href="categories.html">Top sellers in each category</a>.</p>{cat_chips}'
            f'<div class="card wrap"><table><thead><tr><th>Seller</th><th>Category</th><th>Grade</th><th>Endpoints</th>'
            f'<th>Payout verified</th></tr></thead><tbody>{lis}</tbody></table></div>{chip_js}')
    (outdir / "categories.html").write_text(categories_page(index, exclude=not_ranked))
    (outdir / "pro.html").write_text(pro_page())
    (outdir / "method.html").write_text(method_page())
    (outdir / "privacy.html").write_text(privacy_page())
    (outdir / "listing.html").write_text(listing_page())
    names = {s: n for n, s, *_ in index}
    proven, manifest_only, outside = [], 0, []
    try:
        extras = set(payout.extra_hosts())
    except Exception:
        extras = set()
    for host, m in levels.items():
        lv = best_level(set(m.values()))
        s = slug(host)
        if lv and lv != "manifest" and s not in names and host in extras:
            outside.append((host, lv, sum(1 for v in m.values() if v != "manifest")))
            continue
        if not lv or s not in names:
            continue
        if lv == "manifest":
            manifest_only += 1
            continue
        proven.append((host, s, names[s], lv, sum(1 for v in m.values() if v != "manifest")))
    (outdir / "proofs.html").write_text(proofs_page(proven, len(index), manifest_only, holding, outside))
    (outdir / "sellers.html").write_text(page("Sellers: Settle Watch", body,
                                              "Every seller on Settle Watch, with grades and payout verification.",
                                              alternate="sellers.md"))
    (outdir / "sellers.md").write_text(agentdocs.sellers_md(index, db.now()))
    (outdir / "llms.txt").write_text(agentdocs.llms_txt(len(index), db.now()))
    (outdir / "sitemap.xml").write_text(agentdocs.sitemap_xml([t[1] for t in index], db.now()))
    (outdir / "robots.txt").write_text(agentdocs.robots_txt())
    log(f"  Seller pages: {len(index):,}")
    return len(index)
