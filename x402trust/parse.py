"""Reading payment terms from a 402 response.

x402: v1 puts terms in the JSON body, v2 in a base64 PAYMENT-REQUIRED header.
MPP (Machine Payments Protocol): one or more `WWW-Authenticate: Payment ...`
challenges, each with a base64url JSON `request` (amount, currency, recipient).
L402 (Lightning): `WWW-Authenticate: L402 macaroon="…", invoice="lnbc…"` (LSAT in older servers);
the price and the payee (the receiving node's key) are read from the invoice.
MPP and L402 terms are translated into the same shape as x402's `accepts` list, so the
rest of the board treats every protocol alike.
"""

import base64
import json
import re

from . import bolt11

# Legacy v1 network names -> CAIP-2 ids used by v2.
NETWORK_ALIASES = {
    "base": "eip155:8453",
    "base-sepolia": "eip155:84532",
    "ethereum": "eip155:1",
    "polygon": "eip155:137",
    "avalanche": "eip155:43114",
    "arbitrum": "eip155:42161",
    "optimism": "eip155:10",
    "solana": "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp",
    "solana-devnet": "solana:EtWTRABZaYq6iMfeYKouRu166VLGtfcB",
}

# Known USDC contracts (6 decimals). Lower-cased for EVM addresses.
USDC_ASSETS = {
    "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",  # Base
    "0x036cbd53842c5426634e7929541ec2318f3dcf7e",  # Base Sepolia
    "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",  # Ethereum
    "0x3c499c542cef5e3811e1192ce70d8cc03d5c3359",  # Polygon
    "0xb97ef9ef8734c71904d8002f8b6bc66dd9c48a6e",  # Avalanche
    "0xaf88d065e77c8cc2239327c5edb3a432268e5831",  # Arbitrum
    "0x0b2c639c533813f4aa9d7837caf62653d097ff85",  # Optimism
    "epjfwdd5aufqssqem2qn1xzybapc8g4wegggkzwytdt1v",  # Solana mainnet
    "4zmmc9srt5ri5x14gagxhahii3gnpaeerypjgzjdncdu",  # Solana devnet
}

# Tempo, the chain most MPP services settle on. Its USD stablecoins are TIP-20 tokens.
TEMPO_CHAIN_ID = 4217
USD_STABLES_6DP = {
    "0x20c000000000000000000000b9537d11c60e8b50",  # USDC on Tempo (the MPP default)
    "0x20c0000000000000000000000000000000000000",  # pathUSD (Tempo)
}

TESTNETS = {"eip155:84532", "eip155:11155111", "solana:EtWTRABZaYq6iMfeYKouRu166VU2xqa1",
            "solana:EtWTRABZaYq6iMfeYKouRu166VLGtfcB", "lightning:testnet", "lightning:signet", "lightning:regtest",
            "xrpl:1", "xrpl:2"}

# XRPL (CAIP-2 xrpl:0 is mainnet). XRP amounts are drops (asset "XRP"); issued tokens name a 40-hex currency
# code plus the issuer in extra.issuer, with the amount as a decimal string. RLUSD is Ripple's dollar
# stablecoin; its issuer is published at docs.ripple.com (token addresses). A token with the RLUSD code
# from any other issuer is not RLUSD.
XRPL_MAINNET = "xrpl:0"
RLUSD_CODE = "524c555344000000000000000000000000000000"
RLUSD_ISSUER = "rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De"


def is_rlusd(req):
    if not isinstance(req, dict) or norm_network(req.get("network")) != XRPL_MAINNET:
        return False
    asset = norm_addr(req.get("asset"))
    extra = req.get("extra") if isinstance(req.get("extra"), dict) else {}
    return asset in (RLUSD_CODE, "rlusd") and extra.get("issuer") == RLUSD_ISSUER


def rlusd_usd(amount):
    try:
        value = float(str(amount))
    except ValueError:
        return None
    return round(value, 6) if value >= 0 and value == value and value != float("inf") else None

# Lightning amounts are kept in millisatoshis (asset "msat"). Their dollar value needs a bitcoin price,
# which the L402 crawl sets from its directory's own sats-and-dollars prices (crawl_l402.btc_price).
L402_ASSET = "msat"
MSAT_USD = None


def norm_network(network):
    if not network:
        return None
    return NETWORK_ALIASES.get(network, network)


def norm_addr(addr):
    return addr.lower() if isinstance(addr, str) else None


def to_usd(amount, asset):
    """Convert atomic units to dollars when the asset is a known USDC contract."""
    if amount is None or not asset:
        return None
    a = norm_addr(asset)
    try:
        if a in USDC_ASSETS or a in USD_STABLES_6DP:
            return int(str(amount)) / 1_000_000
        if a == "usd":  # MPP card payments through Stripe: amounts in cents
            return int(str(amount)) / 100
        if a == L402_ASSET and MSAT_USD:
            return round(int(str(amount)) * MSAT_USD, 6)
    except ValueError:
        return None
    return None


def pick_requirement(accepts):
    """Choose the payment option we compare against: prefer mainnet USDC 'exact'.

    Sellers' JSON can be malformed (accepts as a single object, or a list of strings), so only
    objects count as options. None when there is no usable one."""
    if isinstance(accepts, dict):
        accepts = [accepts]
    if not isinstance(accepts, list):
        return None
    accepts = [a for a in accepts if isinstance(a, dict)]
    if not accepts:
        return None
    def rank(req):
        net = norm_network(req.get("network"))
        return (
            net in TESTNETS,
            not req.get("payTo"),  # MPP card options have no address to check; prefer one that does
            norm_addr(req.get("asset")) not in USDC_ASSETS | USD_STABLES_6DP and not is_rlusd(req),
            req.get("scheme") != "exact",
        )
    return sorted(accepts, key=rank)[0]


def requirement_fields(req):
    """Flatten one accepts[] entry from either protocol version."""
    if not req:
        return {}
    amount = req.get("amount", req.get("maxAmountRequired"))
    asset = req.get("asset")
    return {
        "amount": str(amount) if amount is not None else None,
        "usd": rlusd_usd(amount) if is_rlusd(req) and amount is not None else to_usd(amount, asset),
        "network": norm_network(req.get("network")),
        "asset": asset,
        "pay_to": req.get("payTo"),
        "scheme": req.get("scheme"),
        "example": is_example(req),
    }


def is_example(req):
    """True when the seller marks an offer as an illustration rather than a payable quote,
    e.g. a bare URL that can't price anything until it gets order details. Sellers do this
    with extra.example (or isExample) set to true."""
    extra = req.get("extra") if isinstance(req.get("extra"), dict) else {}
    for v in (extra.get("example"), extra.get("isExample"), req.get("example")):
        if v is True or (isinstance(v, str) and v.lower() == "true"):
            return True
    return False


def decode_header(value):
    """PAYMENT-REQUIRED is base64 JSON. Tolerate missing padding and url-safe alphabet."""
    raw = value.strip()
    raw += "=" * (-len(raw) % 4)
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            return json.loads(decoder(raw))
        except Exception:
            continue
    return None


_PARAM = re.compile(r'([A-Za-z][\w-]*)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^\s,]+))')


def _b64url_json(value):
    raw = (value or "").strip()
    raw += "=" * (-len(raw) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(raw))
    except Exception:
        return None


def mpp_network(method, details):
    """CAIP-2-style id for an MPP payment method."""
    chain = (details or {}).get("chainId")
    if method in ("tempo", "evm") or chain:
        return f"eip155:{chain or TEMPO_CHAIN_ID}"
    return method or None


def parse_mpp(values):
    """`WWW-Authenticate: Payment ...` header values -> x402-style accepts list."""
    accepts = []
    for value in values:
        # Several challenges can share one header line: split before each "Payment ".
        for chunk in re.split(r",\s*(?=Payment\s)", value):
            chunk = chunk.strip()
            if not chunk.lower().startswith("payment "):
                continue
            params = {m.group(1).lower(): m.group(2) if m.group(2) is not None else m.group(3)
                      for m in _PARAM.finditer(chunk[8:])}
            req = _b64url_json(params.get("request"))
            if not isinstance(req, dict):
                continue
            method = params.get("method")
            accepts.append({
                "scheme": "exact" if params.get("intent", "charge") == "charge" else "upto",
                "network": mpp_network(method, req.get("methodDetails")),
                "amount": req.get("amount"),
                "asset": req.get("currency"),
                "payTo": req.get("recipient"),
                "mppMethod": method,
                "mppIntent": params.get("intent"),
            })
    return accepts


def parse_l402(values):
    """`WWW-Authenticate: L402 macaroon="…", invoice="…"` (or LSAT) -> x402-style accepts list."""
    accepts = []
    for value in values:
        for chunk in re.split(r",\s*(?=(?:L402|LSAT)\s)", value, flags=re.I):
            chunk = chunk.strip()
            scheme = chunk[:5].upper()
            if scheme not in ("L402 ", "LSAT "):
                continue
            params = {m.group(1).lower(): m.group(2) if m.group(2) is not None else m.group(3)
                      for m in _PARAM.finditer(chunk[5:])}
            invoice = params.get("invoice")
            if not invoice or not (params.get("macaroon") or params.get("token")):
                continue
            try:
                inv = bolt11.decode(invoice)
            except bolt11.InvoiceError:
                continue
            accepts.append({
                "scheme": "exact" if inv["amount_msat"] else "upto",  # an open invoice names no price
                "network": inv["network"],
                "amount": str(inv["amount_msat"]) if inv["amount_msat"] is not None else None,
                "asset": L402_ASSET,
                "payTo": inv["payee"],
                "l402Scheme": scheme.strip(),
            })
    return accepts


def parse_402(headers, body_bytes):
    """Return (protocol, terms) where terms has an x402-style "accepts" list, or ('none', None).

    `headers` may be a dict or a list of (name, value) pairs; use pairs so that
    repeated WWW-Authenticate headers (one per MPP payment method) all survive.
    """
    pairs = list(headers.items()) if hasattr(headers, "items") else list(headers or [])
    header = None
    challenges, lightning = [], []
    for key, value in pairs:
        k = key.lower()
        # x-payment-required: an older spelling some sellers still send
        if k in ("payment-required", "x-payment-required") and (header is None or k == "payment-required"):
            header = value
        elif k == "www-authenticate" and "payment" in (value or "").lower():
            challenges.append(value)
        elif k == "www-authenticate" and (value or "").strip()[:5].upper() in ("L402 ", "LSAT "):
            lightning.append(value)
    if header:
        decoded = decode_header(header)
        if isinstance(decoded, dict) and decoded.get("accepts"):
            return "v2", decoded

    try:
        body = json.loads(body_bytes.decode("utf-8", errors="replace"))
    except Exception:
        body = None
    if isinstance(body, dict) and body.get("accepts"):
        version = body.get("x402Version", 1)
        return ("v2" if version == 2 else "v1"), body
    if challenges:
        accepts = parse_mpp(challenges)
        if accepts:
            return "mpp", {"accepts": accepts}
    if lightning:
        accepts = parse_l402(lightning)
        if accepts:
            return "l402", {"accepts": accepts}
    return "none", None


def payee_name(terms):
    """The ENS name a 402 declares under extensions["payee-name"] (the Identity WG's payee-name draft),
    or None. Only a plausible lowercase name is kept; verifying it is the check API's job."""
    ext = (terms or {}).get("extensions") if isinstance(terms, dict) else None
    pn = ext.get("payee-name") if isinstance(ext, dict) else None
    info = pn.get("info") if isinstance(pn, dict) else None
    name = info.get("name") if isinstance(info, dict) else None
    if isinstance(name, str) and re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)*\.[a-z]{2,}", name.strip()) and len(name) <= 253:
        return name.strip()
    return None
