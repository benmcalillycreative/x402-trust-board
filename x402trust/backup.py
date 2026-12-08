"""Daily off-site backup of the board's history to Cloudflare R2.

    python3 -m x402trust backup          # run.sh calls this after each publish; it acts once per UTC day
    python3 -m x402trust backup --force  # run now even if today's is done

Once a day:
  1. A consistent copy of trust.db is taken with SQLite's online backup (safe while the board runs), gzipped,
     and encrypted with the passphrase in settings.env (openssl, AES-256-CBC, PBKDF2 200,000 rounds).
     The encrypted file is decrypted once and compared byte for byte before anything is uploaded.
  2. It goes to R2 as daily/trust-<day>.db.gz.enc, copied to weekly/ on Sundays and monthly/ on the 1st.
     Set lifecycle rules on the bucket to expire daily/ after 14 days and weekly/ after 90; monthly/ stays.
  3. Finished days of raw 402 answers (raw/<day>.jsonl.gz) are encrypted and uploaded once each to raw/.
  4. The newest encrypted copy also stays on the mini (DATA_DIR/backups) so a restore can start without
     downloading. Older local copies are removed.

Nothing is uploaded unencrypted. If any setting is missing, the local encrypted copy is still made and the
log says what's missing.

Restore (on any machine with the passphrase):
    openssl enc -d -aes-256-cbc -pbkdf2 -iter 200000 -pass env:X402T_BACKUP_PASSPHRASE \\
        -in trust-<day>.db.gz.enc | gunzip > trust.db

settings.env (all five; the R2 API token needs Object Read & Write on this bucket only):
    X402T_BACKUP_R2_ACCOUNT    Cloudflare account ID
    X402T_BACKUP_R2_BUCKET     bucket name
    X402T_BACKUP_R2_KEY_ID     R2 access key ID
    X402T_BACKUP_R2_SECRET     R2 secret access key
    X402T_BACKUP_PASSPHRASE    a long random passphrase. Keep a copy somewhere other than the mini:
                               without it the backups can't be opened.
"""

import datetime as dt
import gzip
import hashlib
import hmac
import json
import os
import shutil
import sqlite3
import subprocess
import urllib.parse
import urllib.request
from pathlib import Path

from . import config

ITER = 200000


def openssl():
    """Homebrew's OpenSSL when installed (launchd's PATH doesn't include it), else the system one."""
    for p in ("/opt/homebrew/bin/openssl", "/usr/local/bin/openssl"):
        if Path(p).exists():
            return p
    return shutil.which("openssl") or "openssl"
CIPHER = ["-aes-256-cbc", "-pbkdf2", "-iter", str(ITER), "-salt"]


def _dir():
    d = config.DATA_DIR / "backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _state_path():
    return _dir() / "state.json"


def load_state():
    try:
        return json.loads(_state_path().read_text())
    except (OSError, ValueError):
        return {}


def save_state(state):
    _state_path().write_text(json.dumps(state, indent=1))


def missing_settings():
    names = {"X402T_BACKUP_R2_ACCOUNT": config.BACKUP_R2_ACCOUNT, "X402T_BACKUP_R2_BUCKET": config.BACKUP_R2_BUCKET,
             "X402T_BACKUP_R2_KEY_ID": config.BACKUP_R2_KEY_ID, "X402T_BACKUP_R2_SECRET": config.BACKUP_R2_SECRET,
             "X402T_BACKUP_PASSPHRASE": config.BACKUP_PASSPHRASE}
    return [k for k, v in names.items() if not v]


# ---- snapshot, compress, encrypt ---------------------------------------------------------------------------

def snapshot(db_path, out_path):
    """A consistent copy of a live SQLite database (the online backup API, not a file copy).
    One step (pages=-1): copying in chunks restarts from the beginning whenever a running cycle writes between
    chunks, so with the board busy it may never finish. In WAL mode a single step reads one snapshot and doesn't
    block the board's writes."""
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=60)
    dst = sqlite3.connect(out_path)
    try:
        src.backup(dst, pages=-1)
    finally:
        dst.close()
        src.close()


def gzip_file(src, dst):
    with open(src, "rb") as f, gzip.open(dst, "wb", compresslevel=6) as g:
        shutil.copyfileobj(f, g, 1 << 20)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def encrypt(src, dst, passphrase):
    """Encrypt with openssl, then decrypt once and compare, so a backup that can't be opened is never sent."""
    env = {**os.environ, "SW_BACKUP_PASS": passphrase}
    subprocess.run([openssl(), "enc", *CIPHER, "-pass", "env:SW_BACKUP_PASS", "-in", str(src), "-out", str(dst)],
                   check=True, env=env, capture_output=True)
    proc = subprocess.Popen([openssl(), "enc", "-d", *CIPHER[:-1], "-pass", "env:SW_BACKUP_PASS", "-in", str(dst)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
    h = hashlib.sha256()
    for chunk in iter(lambda: proc.stdout.read(1 << 20), b""):
        h.update(chunk)
    proc.wait()
    if proc.returncode != 0 or h.hexdigest() != _sha256(src):
        raise RuntimeError("the encrypted backup didn't decrypt back to the original; nothing was uploaded")


# ---- R2 (S3 API, Signature Version 4) ------------------------------------------------------------------------

def _hmac(key, msg):
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def sign(method, url, headers, key_id, secret, now, region="auto", service="s3", payload_hash="UNSIGNED-PAYLOAD"):
    """Add AWS Signature Version 4 headers (R2 speaks the S3 API). `headers` is changed in place and returned."""
    u = urllib.parse.urlsplit(url)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    day = amz_date[:8]
    headers = {**headers, "host": u.netloc, "x-amz-date": amz_date, "x-amz-content-sha256": payload_hash}
    names = sorted(k.lower() for k in headers)
    lower = {k.lower(): " ".join(str(v).strip().split()) for k, v in headers.items()}
    canonical_headers = "".join(f"{n}:{lower[n]}\n" for n in names)
    signed = ";".join(names)
    query = "&".join(f"{urllib.parse.quote(k, safe='-_.~')}={urllib.parse.quote(v, safe='-_.~')}"
                     for k, v in sorted(urllib.parse.parse_qsl(u.query, keep_blank_values=True)))
    path = urllib.parse.quote(urllib.parse.unquote(u.path or "/"), safe="/-_.~")
    canonical = "\n".join([method, path, query, canonical_headers, signed, payload_hash])
    scope = f"{day}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    k = _hmac(_hmac(_hmac(_hmac(("AWS4" + secret).encode(), day), region), service), "aws4_request")
    signature = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    headers["Authorization"] = (f"AWS4-HMAC-SHA256 Credential={key_id}/{scope}, SignedHeaders={signed}, "
                                f"Signature={signature}")
    return headers


def _endpoint():
    return f"https://{config.BACKUP_R2_ACCOUNT}.r2.cloudflarestorage.com/{config.BACKUP_R2_BUCKET}"


def _request(method, key, body=None, length=0, extra=None, opener=urllib.request.urlopen):
    url = f"{_endpoint()}/{urllib.parse.quote(key, safe='/-_.~')}"
    headers = sign(method, url, {"content-length": str(length), **(extra or {})}, config.BACKUP_R2_KEY_ID,
                   config.BACKUP_R2_SECRET, dt.datetime.now(dt.timezone.utc))
    headers.pop("host", None)  # urllib sets it
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with opener(req, timeout=3600) as resp:
        return resp.status


def put_file(key, path, opener=urllib.request.urlopen):
    size = Path(path).stat().st_size
    with open(path, "rb") as f:
        return _request("PUT", key, body=f, length=size,
                        extra={"content-type": "application/octet-stream"}, opener=opener)


def copy_object(src_key, dst_key, opener=urllib.request.urlopen):
    return _request("PUT", dst_key, body=b"", length=0,
                    extra={"x-amz-copy-source": f"/{config.BACKUP_R2_BUCKET}/{urllib.parse.quote(src_key, safe='/-_.~')}"},
                    opener=opener)


# ---- the daily run ---------------------------------------------------------------------------------------------

def run(force=False, now=None, log=print, opener=urllib.request.urlopen):
    now = now or dt.datetime.now(dt.timezone.utc)
    day = now.strftime("%Y-%m-%d")
    state = load_state()
    if state.get("day") == day and not force:
        return "already done today"
    if not config.DB_PATH.exists():
        log("backup: no database yet")
        return "no database"
    missing = missing_settings()
    if "X402T_BACKUP_PASSPHRASE" in missing:
        log("backup: X402T_BACKUP_PASSPHRASE isn't set in settings.env, so no backup was made (nothing is stored "
            "or sent unencrypted)")
        return "no passphrase"
    work = _dir()
    raw_db, gz, enc = work / f"trust-{day}.db", work / f"trust-{day}.db.gz", work / f"trust-{day}.db.gz.enc"
    try:
        snapshot(config.DB_PATH, raw_db)
        gzip_file(raw_db, gz)
        raw_db.unlink()
        encrypt(gz, enc, config.BACKUP_PASSPHRASE)
        gz.unlink()
    finally:
        for p in (raw_db, gz):
            if p.exists():
                p.unlink()
    # Keep only the newest local encrypted copy.
    for old in work.glob("trust-*.db.gz.enc"):
        if old != enc:
            old.unlink()
    size_mb = enc.stat().st_size / 1e6
    if missing:
        log(f"backup: local encrypted copy made ({size_mb:.0f} MB); not uploaded, missing {', '.join(missing)}")
        state.update(day=day, uploaded=False)
        save_state(state)
        return "local only"
    key = f"daily/{enc.name}"
    put_file(key, enc, opener=opener)
    extra = []
    if now.weekday() == 6:
        copy_object(key, f"weekly/{enc.name}", opener=opener)
        extra.append("weekly")
    if now.day == 1:
        copy_object(key, f"monthly/{enc.name}", opener=opener)
        extra.append("monthly")
    # Finished days of raw 402 answers, each once.
    sent = set(state.get("raw_sent", []))
    raw_dir = config.DATA_DIR / "raw"
    raw_up = 0
    for f in sorted(raw_dir.glob("*.jsonl.gz")) if raw_dir.exists() else []:
        rday = f.name[:10]
        if rday >= day or rday in sent:
            continue  # today's file is still being written
        renc = work / f"raw-{rday}.jsonl.gz.enc"
        encrypt(f, renc, config.BACKUP_PASSPHRASE)
        put_file(f"raw/{renc.name}", renc, opener=opener)
        renc.unlink()
        sent.add(rday)
        raw_up += 1
    state.update(day=day, uploaded=True, last_key=key, size_mb=round(size_mb, 1), raw_sent=sorted(sent)[-400:])
    save_state(state)
    log(f"backup: uploaded {key} ({size_mb:.0f} MB){' and ' + ', '.join(extra) if extra else ''}"
        f"{f', {raw_up} day(s) of raw answers' if raw_up else ''}")
    return "uploaded"
