"""Daily public fingerprint of the board's history, so its record of the past can be shown not to have changed.

    python3 -m x402trust fingerprint     # run.sh calls this each cycle, before publishing; it acts once per UTC day

The history itself stays private. What gets published is a short file per finished UTC day holding SHA-256
digests of everything the board recorded that day, plus the previous day's file digest, so the files form a
chain: changing any past day would change every file after it. Each day's file is also sent to OpenTimestamps
calendars, which anchor it in the Bitcoin blockchain, so nobody (including Settle Watch) can backdate one.

What a day's file commits to
  raw-402-answers   each finished day's raw 402 answers (DATA_DIR/raw/<day>.jsonl.gz), digest of the
                    decompressed lines, so recompressing doesn't change it
  probes, listing_history, scores_history, payout_history, payto_code_history
                    the rows dated that day (ts / first_seen), every column in the order named in the file,
                    sorted, one canonical JSON array per line
On-chain counts (chain_daily) are left out: they come from the public chain and can be recounted by anyone.

The first file covers everything before it (from: null); every later file covers exactly one day.

Proving a day later: take any later backup (backup.py), recompute the day's digests with `recompute()` or
`python3 -m x402trust fingerprint --check DAY`, and compare with the published file. `ots verify` (the official
OpenTimestamps client) checks the .ots next to it. Each proof starts pending; once Bitcoin has confirmed the
calendar's commitment (a few hours), run() fetches the completed path and saves it into the file, as `ots upgrade`
would.

Published as /fingerprints/index.txt, /fingerprints/<day>.json and /fingerprints/<day>.json.<calendar>.ots.
"""

import datetime as dt
import gzip
import hashlib
import json
import io
import os
import ssl
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import config

VERSION = 1
TABLES = (("probes", "ts"), ("listing_history", "ts"), ("scores_history", "ts"),
          ("payout_history", "first_seen"), ("payto_code_history", "ts"))
CALENDARS = {"a": "https://a.pool.opentimestamps.org", "b": "https://b.pool.opentimestamps.org"}
# A pool address hands the digest to one server, and the proof names that server (bob.btc.calendar...), which is
# where the finished proof is. These are the operators the official client asks by default.
CALENDAR_DOMAINS = (".calendar.opentimestamps.org", ".calendar.eternitywall.com", ".calendar.catallaxy.com")
GENESIS = "0" * 64
OTS_MAGIC = b"\x00OpenTimestamps\x00\x00Proof\x00\xbf\x89\xe2\xe8\x84\xe8\x92\x94"
STAMP_RETRY_DAYS = 7  # keep trying to stamp a day's file this long if the calendars were unreachable

HEADER = """# Settle Watch history fingerprints
#
# One line per finished UTC day: the day and the SHA-256 of that day's file (fingerprints/<day>.json).
# Each file holds digests of everything the board recorded that day and the previous file's digest, so the
# files form a chain. Each is timestamped in Bitcoin through OpenTimestamps (<day>.json.a.ots / .b.ots):
#   ots verify <day>.json.a.ots      (https://opentimestamps.org)
# The history itself is private; this lets anyone check later that a day's record was not changed.
#
"""


def _dir():
    d = config.DATA_DIR / "fingerprints"
    d.mkdir(parents=True, exist_ok=True)
    return d


def canon_row(row):
    return json.dumps([v.hex() if isinstance(v, (bytes, bytearray)) else v for v in row],
                      separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def table_part(conn, table, col, start, end, columns=None):
    """Digest of the rows whose date column falls in [start, end] (start None = from the beginning)."""
    have = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]
    if not have:
        return None
    cols = list(columns) if columns else have
    sel = ", ".join(f'"{c}"' for c in cols)
    where, args = f'substr("{col}",1,10) <= ?', [end]
    if start:
        where += f' AND substr("{col}",1,10) >= ?'
        args.append(start)
    h = hashlib.sha256()
    for row in conn.execute(f'SELECT {sel} FROM "{table}" WHERE {where} ORDER BY {sel}', args):
        h.update(canon_row(row) + b"\n")
    return {"sha256": h.hexdigest(), "columns": cols}


def raw_digest(path):
    h = hashlib.sha256()
    with gzip.open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def raw_part(raw_dir, start, end):
    """Digest over 'day digest' lines for each raw file in range, so one day and many days work the same way."""
    h = hashlib.sha256()
    for f in sorted(Path(raw_dir).glob("*.jsonl.gz")) if Path(raw_dir).exists() else []:
        day = f.name[:10]
        if day <= end and (not start or day >= start):
            h.update(f"{day} {raw_digest(f)}\n".encode())
    return h.hexdigest()


def build(conn, raw_dir, start, end, previous, columns=None):
    """The canonical file for [start, end]. Its SHA-256 is the chain link the next file names as previous."""
    columns = columns or {}
    parts = {"raw-402-answers": raw_part(raw_dir, start, end)}
    for table, col in TABLES:
        p = table_part(conn, table, col, start, end, columns.get(table))
        if p:
            parts[table] = p
    rec = {"version": VERSION, "board": "settlewatch.com", "from": start, "to": end,
           "previous": previous, "parts": parts}
    return json.dumps(rec, sort_keys=True, separators=(",", ":")).encode() + b"\n"


def recompute(conn, raw_dir, published):
    """Rebuild a published file from a database and raw folder; equal bytes mean the history is unchanged."""
    rec = json.loads(published)
    cols = {t: p["columns"] for t, p in rec["parts"].items() if isinstance(p, dict)}
    return build(conn, raw_dir, rec["from"], rec["to"], rec["previous"], cols)


# ---- OpenTimestamps (a .ots file per calendar, in the official format) ----------------------------------------

def fetch(req, timeout=30):
    """urlopen, or curl when this Python's TLS is too old for the server (macOS's own Python has no TLS 1.3, and a
    calendar that needs it refuses the handshake). A certificate that doesn't verify is never retried."""
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.URLError as exc:
        if not isinstance(exc.reason, ssl.SSLError) or isinstance(exc.reason, ssl.SSLCertVerificationError):
            raise
    cmd = ["curl", "-sS", "--proto", "=https", "--max-time", str(timeout), "--max-filesize", "100000",
           "-X", req.get_method(), "-w", "\n%{http_code}"]
    for k, v in req.header_items():
        cmd += ["-H", f"{k}: {v}"]
    if req.data is not None:
        cmd += ["--data-binary", "@-"]
    r = subprocess.run(cmd + [req.full_url], input=req.data, capture_output=True, timeout=timeout + 10)
    if r.returncode:
        raise OSError(f"curl: {r.stderr.decode('utf-8', 'replace').strip()[:200]}")
    body, _, code = r.stdout.rpartition(b"\n")
    if not code.startswith(b"2"):
        raise urllib.error.HTTPError(req.full_url, int(code), "from the calendar", {}, io.BytesIO(body))
    return io.BytesIO(body)


def is_calendar(url):
    u = urllib.parse.urlsplit(url)
    return u.scheme == "https" and not u.username and u.port in (None, 443) \
        and (url.rstrip("/") in CALENDARS.values() or (u.hostname or "").endswith(CALENDAR_DOMAINS))


def _varuint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def ots_file(file_digest, nonce, calendar_reply):
    """A detached .ots proof: file sha256 -> append(nonce) -> sha256 -> the calendar's timestamp for that."""
    return (OTS_MAGIC + _varuint(1) + b"\x08" + file_digest + b"\xf0" + _varuint(len(nonce)) + nonce + b"\x08"
            + calendar_reply)


PENDING_TAG = bytes.fromhex("83dfe30d2ef90c8e")
BITCOIN_TAG = bytes.fromhex("0588960d73d71901")
UPGRADE_AFTER_HOURS = 3     # Bitcoin needs a few hours to confirm a calendar's commitment
UPGRADE_FOR_DAYS = 30       # stop asking after this long (the calendars keep it; `ots upgrade` still works)


def _read_varuint(b, i):
    n = shift = 0
    while True:
        byte = b[i]
        i += 1
        n |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return n, i
        shift += 7


def pending_commitment(ots):
    """For a proof this module wrote that is still pending: (commitment, attestation start, calendar url).
    Follows the calendar's ops from our commitment to its pending attestation. None if the proof is complete,
    not in the shape stamp() writes, or uses an op this reader doesn't know (it's left for `ots upgrade`)."""
    if BITCOIN_TAG in ots:
        return None
    head = len(OTS_MAGIC) + 2
    if not ots.startswith(OTS_MAGIC + b"\x01\x08") or ots[head + 32:head + 33] != b"\xf0":
        return None
    digest = ots[head:head + 32]
    n, i = _read_varuint(ots, head + 33)
    msg = digest + ots[i:i + n]
    i += n
    if ots[i:i + 1] != b"\x08":
        return None
    msg = hashlib.sha256(msg).digest()
    i += 1
    while i < len(ots):
        op = ots[i]
        if op == 0x08:
            msg = hashlib.sha256(msg).digest()
            i += 1
        elif op in (0xF0, 0xF1):
            n, j = _read_varuint(ots, i + 1)
            arg = ots[j:j + n]
            msg = msg + arg if op == 0xF0 else arg + msg
            i = j + n
        elif op == 0x00 and ots[i + 1:i + 9] == PENDING_TAG:
            plen, j = _read_varuint(ots, i + 9)
            ulen, k = _read_varuint(ots, j)
            if j + plen != len(ots):
                return None
            return msg, i, ots[k:k + ulen].decode("utf-8", "replace")
        else:
            return None  # a fork or another op: not ours to rewrite
    return None


def upgrade(ots, opener=fetch):
    """The same proof with the calendar's Bitcoin path added (as the official client's upgrade writes it),
    or None while the calendar has nothing yet."""
    found = pending_commitment(ots)
    if not found:
        return None
    commitment, at, url = found
    if not is_calendar(url):
        return None  # the reply named it, so only ask known calendar operators
    req = urllib.request.Request(url.rstrip("/") + "/timestamp/" + commitment.hex(),
                                 headers={"Accept": "application/vnd.opentimestamps.v1",
                                          "User-Agent": "settlewatch-fingerprint/1"})
    try:
        with opener(req, timeout=30) as resp:
            reply = resp.read(10001)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None  # not in a block yet
        raise
    if not reply or len(reply) > 10000 or reply[:1] == b"\x00" or reply[:2] == b"\xff\x00" \
            or BITCOIN_TAG not in reply:
        return None
    # The pending attestation stays, now beside the ops that lead to Bitcoin.
    return ots[:at] + b"\xff" + ots[at:] + reply


def stamp(file_digest, url, opener=fetch, nonce=None):
    nonce = nonce or os.urandom(16)
    commit = hashlib.sha256(file_digest + nonce).digest()
    req = urllib.request.Request(url.rstrip("/") + "/digest", data=commit, method="POST",
                                 headers={"Accept": "application/vnd.opentimestamps.v1",
                                          "User-Agent": "settlewatch-fingerprint/1"})
    with opener(req, timeout=30) as resp:
        reply = resp.read(10000)
    if not reply or len(reply) >= 10000:
        raise ValueError("unexpected calendar reply")
    return ots_file(file_digest, nonce, reply)


# ---- the daily run ---------------------------------------------------------------------------------------------

def read_index(d):
    p = d / "index.txt"
    if not p.exists():
        return []
    return [ln.split() for ln in p.read_text().splitlines() if ln and not ln.startswith("#")]


def _days(after, through):
    d = dt.date.fromisoformat(after) + dt.timedelta(days=1)
    end = dt.date.fromisoformat(through)
    while d <= end:
        yield d.isoformat()
        d += dt.timedelta(days=1)


def run(conn, now=None, log=print, opener=fetch, raw_dir=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    yesterday = (now.date() - dt.timedelta(days=1)).isoformat()
    raw_dir = raw_dir or (config.DATA_DIR / "raw")
    d = _dir()
    index = read_index(d)
    made = []
    if not index:
        # The first file covers everything up to yesterday; from then on, one file per day.
        body = build(conn, raw_dir, None, yesterday, GENESIS)
        made.append((yesterday, body))
    elif index[-1][0] < yesterday:
        previous = index[-1][1]
        for day in _days(index[-1][0], yesterday):
            body = build(conn, raw_dir, day, day, previous)
            made.append((day, body))
            previous = hashlib.sha256(body).hexdigest()
    lines = [f"{day} {link}" for day, link in index]
    for day, body in made:
        (d / f"{day}.json").write_bytes(body)
        lines.append(f"{day} {hashlib.sha256(body).hexdigest()}")
    if made:
        (d / "index.txt").write_text(HEADER + "\n".join(lines) + "\n")
        log(f"fingerprint: {len(made)} day(s) through {made[-1][0]}")
    # Timestamp any recent day file that doesn't have its proofs yet (a calendar may have been down).
    stamped = failed = 0
    cutoff = (now.date() - dt.timedelta(days=STAMP_RETRY_DAYS)).isoformat()
    for day, link in (ln.split() for ln in lines):
        if day < cutoff:
            continue
        digest = bytes.fromhex(link)
        for name, url in CALENDARS.items():
            out = d / f"{day}.json.{name}.ots"
            if out.exists():
                continue
            try:
                out.write_bytes(stamp(digest, url, opener=opener))
                stamped += 1
            except Exception as exc:  # retried next cycle; a missing proof never blocks the board
                failed += 1
                log(f"fingerprint: {url} didn't take {day}: {exc}")
    if stamped or failed:
        log(f"fingerprint: {stamped} proof(s) saved" + (f", {failed} to retry" if failed else ""))
    # Once Bitcoin has confirmed a calendar's commitment, save the completed proof in place of the pending one.
    upgraded = 0
    oldest = (now.date() - dt.timedelta(days=UPGRADE_FOR_DAYS)).isoformat()
    for out in sorted(d.glob("*.json.*.ots")):
        if out.name[:10] < oldest or now.timestamp() - out.stat().st_mtime < UPGRADE_AFTER_HOURS * 3600:
            continue
        try:
            done = upgrade(out.read_bytes(), opener=opener)
        except Exception as exc:  # retried next cycle
            log(f"fingerprint: couldn't upgrade {out.name}: {exc}")
            continue
        if done:
            out.write_bytes(done)
            upgraded += 1
    if upgraded:
        log(f"fingerprint: {upgraded} proof(s) now confirmed in Bitcoin")
    return made


def check(conn, day, log=print, raw_dir=None):
    """Recompute a published day from this database; prints whether it still matches."""
    p = _dir() / f"{day}.json"
    if not p.exists():
        log(f"fingerprint: no file for {day}")
        return False
    same = recompute(conn, raw_dir or (config.DATA_DIR / "raw"), p.read_bytes()) == p.read_bytes()
    log(f"fingerprint: {day} {'matches' if same else 'DOES NOT match'} this database")
    return same
