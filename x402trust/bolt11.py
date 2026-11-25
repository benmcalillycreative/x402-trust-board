"""Read a Lightning invoice (BOLT 11): its network, amount and who gets paid. Standard library only.

An L402 endpoint answers 402 with a fresh invoice every time, so the invoice is where its price and
its payee live. The payee is the receiving node's public key: from the invoice's `n` field when
present, otherwise recovered from the invoice's signature, as wallets do.

Only reading. Nothing here pays or verifies a payment.
"""

import hashlib
import re

CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
GEN = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
NETWORKS = {"bc": "lightning:mainnet", "tb": "lightning:testnet", "tbs": "lightning:signet", "bcrt": "lightning:regtest"}
MULT_MSAT = {"m": 10**8, "u": 10**5, "n": 10**2, "p": None}  # msat per unit of each multiplier; p handled apart

# secp256k1
P = 2**256 - 2**32 - 977
N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
G = (0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
     0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8)


class InvoiceError(ValueError):
    pass


def _polymod(values):
    chk = 1
    for v in values:
        top = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= GEN[i] if (top >> i) & 1 else 0
    return chk


def _hrp_expand(hrp):
    return [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]


def bech32_decode(text):
    """(hrp, 5-bit words without the checksum). No length limit: invoices are long."""
    s = text.strip()
    if s.lower() != s and s.upper() != s:
        raise InvoiceError("mixed case")
    s = s.lower()
    if s.startswith("lightning:"):
        s = s[10:]
    pos = s.rfind("1")
    if pos < 1 or pos + 7 > len(s):
        raise InvoiceError("no separator")
    hrp, data = s[:pos], s[pos + 1:]
    try:
        words = [CHARSET.index(c) for c in data]
    except ValueError:
        raise InvoiceError("bad character") from None
    if _polymod(_hrp_expand(hrp) + words) != 1:
        raise InvoiceError("bad checksum")
    return hrp, words[:-6]


def _to_bytes(words, pad=True):
    acc = bits = 0
    out = bytearray()
    for w in words:
        acc = (acc << 5) | w
        bits += 5
        while bits >= 8:
            bits -= 8
            out.append((acc >> bits) & 0xFF)
    if pad and bits:
        out.append((acc << (8 - bits)) & 0xFF)
    return bytes(out)


def _int(words):
    n = 0
    for w in words:
        n = n * 32 + w
    return n


def parse_hrp(hrp):
    """'lnbc2500u' -> ('lightning:mainnet', 250000000 msat). Amount is None for an open invoice."""
    m = re.fullmatch(r"ln(bcrt|tbs|bc|tb|sb)(\d*)([munp]?)", hrp)
    if not m:
        raise InvoiceError(f"not a Lightning invoice ({hrp[:12]})")
    net, digits, mult = m.groups()
    network = NETWORKS.get(net, f"lightning:{net}")
    if not digits:
        if mult:
            raise InvoiceError("multiplier without amount")
        return network, None
    n = int(digits)
    if not mult:
        return network, n * 10**11
    if mult == "p":
        if n % 10:
            raise InvoiceError("sub-millisatoshi amount")
        return network, n // 10
    return network, n * MULT_MSAT[mult]


# --- secp256k1 public key recovery (pure Python; slow is fine for a few invoices a cycle) ---

def _add(a, b):
    if a is None:
        return b
    if b is None:
        return a
    if a[0] == b[0] and (a[1] + b[1]) % P == 0:
        return None
    if a == b:
        lam = 3 * a[0] * a[0] * pow(2 * a[1], -1, P) % P
    else:
        lam = (b[1] - a[1]) * pow(b[0] - a[0], -1, P) % P
    x = (lam * lam - a[0] - b[0]) % P
    return x, (lam * (a[0] - x) - a[1]) % P


def _mul(k, pt):
    out = None
    while k:
        if k & 1:
            out = _add(out, pt)
        pt = _add(pt, pt)
        k >>= 1
    return out


def recover_pubkey(msg_hash, sig64, recid):
    """Compressed public key (hex) that signed msg_hash, given a 64-byte r||s signature and recovery id."""
    r, s = int.from_bytes(sig64[:32], "big"), int.from_bytes(sig64[32:], "big")
    if not (0 < r < N and 0 < s < N) or recid not in (0, 1, 2, 3):
        raise InvoiceError("bad signature")
    x = r + (recid >> 1) * N
    if x >= P:
        raise InvoiceError("bad signature")
    y = pow((x * x * x + 7) % P, (P + 1) // 4, P)
    if (y * y - (x * x * x + 7)) % P:
        raise InvoiceError("bad signature")
    if y % 2 != recid % 2:
        y = P - y
    e = int.from_bytes(msg_hash, "big")
    rinv = pow(r, -1, N)
    q = _add(_mul(s * rinv % N, (x, y)), _mul((-e * rinv) % N, G))
    if q is None:
        raise InvoiceError("bad signature")
    return ("02" if q[1] % 2 == 0 else "03") + format(q[0], "064x")


def decode(invoice):
    """{'network', 'amount_msat', 'payee', 'timestamp', 'expiry'} for a BOLT 11 invoice."""
    hrp, words = bech32_decode(invoice)
    network, amount = parse_hrp(hrp)
    if len(words) < 7 + 104:
        raise InvoiceError("too short")
    data, sig_words = words[:-104], words[-104:]
    out = {"network": network, "amount_msat": amount, "payee": None, "timestamp": _int(data[:7]), "expiry": 3600}
    i = 7
    while i + 3 <= len(data):
        tag, length = data[i], _int(data[i + 1:i + 3])
        field = data[i + 3:i + 3 + length]
        i += 3 + length
        if tag == CHARSET.index("n") and length == 53:
            out["payee"] = _to_bytes(field, pad=False).hex()
        elif tag == CHARSET.index("x"):
            out["expiry"] = _int(field)
    if out["payee"] is None:
        sig = _to_bytes(sig_words, pad=False)
        msg = hashlib.sha256(hrp.encode() + _to_bytes(data)).digest()
        out["payee"] = recover_pubkey(msg, sig[:64], sig[64])
    return out
