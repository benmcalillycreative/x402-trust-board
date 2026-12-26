"""Ownership signatures sellers already publish for x402scan and AgentCash.

A seller can put signatures in its openapi.json, under x-agentcash-provenance.ownershipProofs (older files use
x-discovery.ownershipProofs). Each one is the payout wallet's signature over the site's origin: the bare
"https://host", no slash and no path. x402scan compares the signer with the wallets the site asks to be paid at.

What it shows: whoever holds the wallet signed for this site. What it doesn't: the file sits on the same web
server as the 402, so whoever takes over that server can replace the wallet and the signature together. That's why
it is kept apart from payout proofs here. It never counts as one, and never changes a grade or a verdict.

Any text can be put in the field, so a value counts only when the signature checks out against a wallet the
site's own listings ask to be paid at.
"""

import hashlib
import json
import re
import urllib.error
import urllib.request

from . import config, netguard, payout
from .ethsig import hexbytes, personal_hash, recover_address

PATH = "/openapi.json"
MAX_BYTES = 8 * 1024 * 1024   # these files run to megabytes; a cut-off file can't be parsed at all
MAX_PROOFS = 50
MAX_WALLETS = 50
EVM = re.compile(r"0x[0-9a-fA-F]{40}")
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"

# ---------- Ed25519 (RFC 8032), for Solana wallets: checking only ----------

_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _decompress(b):
    if len(b) != 32:
        return None
    y = int.from_bytes(b, "little")
    sign, y = y >> 255, y & ((1 << 255) - 1)
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    if x2 == 0:
        return None if sign else (0, y, 1, 0)
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * _I % _P
    if (x * x - x2) % _P:
        return None
    if x & 1 != sign:
        x = _P - x
    return (x, y, 1, x * y % _P)


def _add(p, q):
    a = (p[1] - p[0]) * (q[1] - q[0]) % _P
    b = (p[1] + p[0]) * (q[1] + q[0]) % _P
    c = 2 * p[3] * q[3] * _D % _P
    d = 2 * p[2] * q[2] % _P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _mul(k, p):
    out = (0, 1, 1, 0)
    while k:
        if k & 1:
            out = _add(out, p)
        p, k = _add(p, p), k >> 1
    return out


def _same(p, q):
    return (p[0] * q[2] - q[0] * p[2]) % _P == 0 and (p[1] * q[2] - q[1] * p[2]) % _P == 0


_G = _decompress((4 * pow(5, _P - 2, _P) % _P).to_bytes(32, "little"))
_SMALL = 8  # a key of small order signs anything


def ed25519_valid(public, message, signature):
    if len(signature) != 64:
        return False
    a, r = _decompress(public), _decompress(signature[:32])
    s = int.from_bytes(signature[32:], "little")
    if a is None or r is None or s >= _L or _same(_mul(_SMALL, a), (0, 1, 1, 0)):
        return False
    k = int.from_bytes(hashlib.sha512(signature[:32] + public + message).digest(), "little") % _L
    return _same(_mul(s, _G), _add(r, _mul(k, a)))


def b58decode(text):
    n = 0
    for ch in text:
        i = B58.find(ch)
        if i < 0:
            return None
        n = n * 58 + i
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return b"\x00" * (len(text) - len(text.lstrip("1"))) + raw


# ---------- reading ----------

def fetch(host):
    """(openapi.json as a dict or None, what went wrong)."""
    url = f"https://{host}{PATH}"
    try:
        netguard.check_url(url)
    except netguard.Blocked as exc:
        return None, str(exc)
    req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT, "Accept": "application/json"})
    try:
        with payout._opener.open(req, timeout=config.PROBE_TIMEOUT) as resp:
            raw = resp.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        return None, f"HTTP {exc.code}"
    except Exception as exc:
        return None, str(exc)[:120] or type(exc).__name__
    if len(raw) > MAX_BYTES:
        return None, "file too large"
    try:
        doc = json.loads(raw.decode("utf-8", "replace"))
    except (ValueError, RecursionError):
        return None, "not JSON"
    return (doc, "") if isinstance(doc, dict) else (None, "not a JSON object")


def proofs_in(doc):
    """The strings in the field, from the current name first and the older one only if that's empty, as x402scan
    and AgentCash read them."""
    for key in ("x-agentcash-provenance", "x-discovery"):
        box = doc.get(key)
        found = box.get("ownershipProofs") if isinstance(box, dict) else None
        if isinstance(found, list):
            strings = [p.strip() for p in found if isinstance(p, str) and p.strip()]
            if strings:
                return strings[:MAX_PROOFS]
    return []


# ---------- checking ----------

def _solana_sig(text):
    raw = b58decode(text) if len(text) <= 100 else None
    if raw is not None and len(raw) == 64:
        return raw
    raw = hexbytes(text if text.startswith("0x") else "0x" + text)
    return raw if raw and len(raw) == 64 else None


def _evm_sig(text):
    raw = hexbytes(text if text.startswith("0x") else "0x" + text)
    return raw if raw and len(raw) >= 64 else None


def looks_signed(text):
    """Is this a signature at all, rather than a note or a link?"""
    return bool(_evm_sig(text) or _solana_sig(text))


def matches(origin, proof, wallets, ask_contracts=True):
    """The wallet that made this signature over origin, as (address, kind), or None. wallets: [(address, network)]
    from the site's own listings. A smart wallet is asked only on the network its listing names (as in payout.py)."""
    evm = _evm_sig(proof)
    msg_hash = personal_hash(origin) if evm else None
    signer = recover_address(msg_hash, evm) if evm and len(evm) == 65 else None
    for address, _ in wallets:
        if signer and EVM.fullmatch(address) and signer == address.lower():
            return address, "wallet"
    sol = _solana_sig(proof)
    if sol:
        for address, _ in wallets:
            key = None if address.startswith("0x") else b58decode(address)
            if key and len(key) == 32 and ed25519_valid(key, origin.encode(), sol):
                return address, "wallet"
    if evm and ask_contracts and not evm.endswith(payout.ERC6492_SUFFIX):
        rpcs = payout.SIGNATURE_RPCS()
        for address, network in wallets:
            url = rpcs.get(payout.network_id(network)) if network else None
            if not url or not EVM.fullmatch(address):
                continue
            try:
                if payout._erc1271_valid(address, msg_hash, evm, url):
                    return address, "contract"
            except Exception:  # RPC trouble is no evidence either way
                continue
    return None


def check(host, proofs, wallets, ask_contracts=True):
    """What the field on this host amounts to:

      signed        a wallet the site asks to be paid at signed for this site
      slash         the same, but over "https://host/": x402scan rejects that, so the seller likely thinks it works
      other         a signature, but not from any wallet the site's listings name
      not_signed    something is in the field, and none of it is a signature
      none          nothing in the field

    Returns (status, [(address, kind)])."""
    if not proofs:
        return "none", []
    real = [p for p in proofs if looks_signed(p)]
    if not real:
        return "not_signed", []
    seen = []
    for w in wallets:
        if w[0] and w not in seen:
            seen.append(w)
    seen = seen[:MAX_WALLETS]
    for status, origin in (("signed", f"https://{host}"), ("slash", f"https://{host}/")):
        found = []
        for p in real:
            m = matches(origin, p, seen, ask_contracts and status == "signed")
            if m and m not in found:
                found.append(m)
        if found:
            return status, found
    return "other", []
