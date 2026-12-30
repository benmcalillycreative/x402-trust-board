"""Fetch a site's proofs, cache them, and check one quote (spec 6 and 6.1). Standard library only."""

import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .core import decide_records, dns_names, host_of, parse_record

DOH = "https://cloudflare-dns.com/dns-query"
MAX_SECONDS, MIN_SECONDS, RECHECK_SECONDS = 86400, 60, 60
MAX_BYTES = 65536
MAX_HOSTS = 2048
_LATER = object()  # the file wasn't needed yet
AGENT = "x402-payout-proof/0.1 (+https://settlewatch.com)"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def http_get(url, headers, timeout):
    """(status, body). Never follows a redirect. Raises when there's no answer."""
    req = urllib.request.Request(url, headers={"User-Agent": AGENT, **headers})
    try:
        with _opener.open(req, timeout=timeout) as r:
            return r.status, r.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        with e:
            return e.code, b""


class ProofChecker:
    """Checks quotes, keeping each site's proofs for min(record TTL, 24 hours).

    A wallet already in the kept set costs nothing. One that isn't gets a fresh lookup before it's called a mismatch, at
    most once a minute per site. Safe to share between threads."""

    def __init__(self, get=http_get, doh=DOH, timeout=5, now=time.monotonic):
        self._get, self._doh, self._timeout, self._now = get, doh, timeout, now
        self._sites, self._lock = {}, threading.Lock()

    def check(self, url, pay_to, network=None):
        """Is pay_to one the site publishes? url is the one the client asked, never one the 402 names.

        Returns a dict with "outcome": verified, mismatch, forwarded, absent, malformed or unchecked."""
        host = host_of(url)
        if not host:
            raise ValueError("url must be the http(s) URL the client asked")
        if not isinstance(pay_to, str) or not pay_to.strip():
            raise ValueError("pay_to is missing")
        pay_to = pay_to.strip()
        try:
            site, fresh = self._site(host)
            result = self._decide(host, site, pay_to, network)
            if result["outcome"] == "mismatch" and not fresh and self._now() - site["at"] >= RECHECK_SECONDS:
                site, _ = self._site(host, again=True)
                result = self._decide(host, site, pay_to, network)
            return result
        except Exception as e:  # DNS or the site couldn't be read: no evidence either way, never "absent"
            return {"outcome": "unchecked", "host": host, "pay_to": pay_to, "network": network,
                    "history": "none", "error": f"{type(e).__name__}: {e}"[:200]}

    def _decide(self, host, site, pay_to, network):
        file = None if site["file"] is _LATER else site["file"]
        result = decide_records(host, site["records"], file, pay_to, network)
        if result["outcome"] == "mismatch" and site["file"] is _LATER:
            try:
                site["file"] = self._file(host)
            except Exception:
                site["file"] = None  # no signed list to be read: the DNS records stand on their own
            result = decide_records(host, site["records"], site["file"], pay_to, network)
        if site["dnssec"]:
            result["dnssec"] = site["dnssec"]
        return result

    def _site(self, host, again=False):
        with self._lock:
            site = self._sites.get(host)
        if site and not again and self._now() < site["until"]:
            return site, False
        site = self._load(host)
        with self._lock:
            if len(self._sites) >= MAX_HOSTS and host not in self._sites:
                self._sites.pop(min(self._sites, key=lambda h: self._sites[h]["until"]))
            self._sites[host] = site
        return site, True

    def _load(self, host):
        records, ttl, ad = [], MAX_SECONDS, []
        for name in dns_names(host):
            texts, t, a = self._txt(name)
            records += [(name, x) for x in texts]
            ttl = min(ttl, t)
            ad.append(a)
        # With a DNS record, broken or not, the file never decides, so it isn't worth a request unless a quote would
        # otherwise be a mismatch (it may hold a relay's signed list). Without one, the file is all there is, and a
        # site that can't be read leaves the check unfinished.
        in_dns = any(parse_record(text, name) for name, text in records)
        file = _LATER if in_dns else self._file(host)
        at = self._now()
        dnssec = ("insecure" if False in ad else "validated" if all(ad) else "unknown") if ad else None
        return {"records": records, "file": file, "dnssec": dnssec, "at": at,
                "until": at + max(MIN_SECONDS, min(ttl, MAX_SECONDS))}

    def _txt(self, name):
        query = urllib.parse.urlencode({"name": f"_x402-payto.{name}", "type": "TXT"})
        status, body = self._get(f"{self._doh}?{query}", {"Accept": "application/dns-json"}, self._timeout)
        if status != 200:
            raise RuntimeError(f"DNS-over-HTTPS returned HTTP {status}")
        data = json.loads(body)
        answers = data.get("Answer") or []
        if data.get("Status") not in (0, 3):
            raise RuntimeError(f"DNS lookup failed (status {data.get('Status')})")
        if data["Status"] == 3 and any(a.get("type") == 5 for a in answers):
            raise RuntimeError("the _x402-payto CNAME points at a name that doesn't exist")
        texts = []
        for a in answers:
            if a.get("type") == 16:
                parts = re.findall(r'"((?:[^"\\]|\\.)*)"', a.get("data", ""))
                texts.append("".join(re.sub(r"\\(.)", r"\1", p) for p in parts) if parts else a.get("data", ""))
        ttls = [a["TTL"] for a in answers + (data.get("Authority") or []) if isinstance(a.get("TTL"), int)]
        return texts, min(ttls, default=MAX_SECONDS), data.get("AD")

    def _file(self, host):
        """The parsed file, None when there isn't one, or {} for one that can't be used (malformed)."""
        if "." not in host or ":" in host or re.fullmatch(r"[0-9.]+", host):
            return None
        status, body = self._get(f"https://{host}/.well-known/x402-payto.json", {"Accept": "application/json"}, self._timeout)
        if status in (402, 429) or status >= 500:  # a 402 on the proof file says nothing about whether there is one
            raise RuntimeError(f"the site answered HTTP {status} for its payout file")
        if status != 200 or body.lstrip()[:1] == b"<":  # many sites answer any path with their home page
            return None
        try:
            if len(body) > MAX_BYTES:
                return {}
            data = json.loads(body)
        except (ValueError, RecursionError):
            return {}
        return data if isinstance(data, dict) else {}
