"""The payout-proof rules (docs/payout-proof-spec.md) with no network access: what a set of records means for one quote.

Same rules as x402-trust-guard's proofs.js decide() and the board's payout.decide(). All three run the shared cases in
docs/payout-proof-vectors.json."""

import re
from urllib.parse import urlsplit

from . import psl
from .ethsig import hexbytes, personal_hash, recover_address

EVM = re.compile(r"0x[0-9a-fA-F]{40}")
LEGACY = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")    # untagged non-EVM records predate n= and were Solana
TAGGED = re.compile(r"[-.%a-zA-Z0-9]{1,128}")          # CAIP-10 account address, when n= names the family
NAMESPACE = re.compile(r"[-a-z0-9]{3,8}")              # CAIP-2 namespace
CAIP2 = re.compile(r"([-a-z0-9]{3,8}):([-_a-zA-Z0-9]{1,32})")
MAX_FORWARDED = 256
MAX_ENTRIES = 20

# Platforms where many unrelated people share a parent domain, on top of the Public Suffix List's private section.
# The same list as proofs.js and payout.py (a test compares them).
SHARED_SUFFIXES = {
    "workers.dev", "pages.dev", "onrender.com", "vercel.app", "netlify.app", "fly.dev",
    "up.railway.app", "railway.app", "herokuapp.com", "github.io", "hf.space", "sslip.io",
    "nip.io", "run.app", "appspot.com", "amazonaws.com", "cloudfront.net", "azurewebsites.net",
    "duckdns.org", "ngrok.app", "ngrok-free.app", "replit.app", "repl.co", "deno.dev",
    "supabase.co", "firebaseapp.com", "web.app", "elestio.app", "base44.app",
}

_SOLANA = {"mainnet": "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp", "devnet": "EtWTRABZaYq6iMfeYKouRu166VU2xqa1",
           "testnet": "4uhcVJyU9pJkvQyS88uRDiswHXSCkY3z"}
# Network names some 402s use, by their CAIP-2 id.
NETWORKS = {
    "base": "eip155:8453", "base-sepolia": "eip155:84532", "ethereum": "eip155:1", "sepolia": "eip155:11155111",
    "polygon": "eip155:137", "polygon-amoy": "eip155:80002", "avalanche": "eip155:43114",
    "avalanche-fuji": "eip155:43113", "arbitrum": "eip155:42161", "optimism": "eip155:10",
    "solana": "solana:" + _SOLANA["mainnet"], **{"solana-" + k: "solana:" + v for k, v in _SOLANA.items()},
}


def host_of(url):
    """The host of the URL the client asked, lower-cased, or None when it can't be read without guessing.

    Anything two URL parsers could read differently (a backslash, a space, a control character) is None: the check
    must be about the same site the request went to."""
    if not isinstance(url, str) or re.search(r"[\x00-\x20\x7f\\]", url):
        return None
    try:
        parts = urlsplit(url)
        host, _ = parts.hostname, parts.port  # .port raises on a bad one
    except ValueError:
        return None
    if parts.scheme.lower() not in ("http", "https") or not host:
        return None
    host = host.rstrip(".").lower()
    if not host.isascii():
        try:
            import idna  # what httpx uses; Python's own codec reads some names differently
            host = idna.encode(host).decode("ascii")
        except Exception:
            return None
    return host or None


def dns_names(host):
    """The host and its parents a DNS proof could sit on (spec 3.1). Empty for IPs, bare names and shared hosting."""
    h = (host or "").lower().rstrip(".")
    if "." not in h or ":" in h or re.fullmatch(r"[0-9.]+", h):
        return []
    if any(h == s or h.endswith("." + s) for s in SHARED_SUFFIXES):
        return []
    suffix, shared = psl.public_suffix(h)
    if shared or h == suffix:
        return []
    labels, names = h.split("."), []
    for i in range(len(labels)):
        name = ".".join(labels[i:])
        if name == suffix:
            break
        names.append(name)
    return names


def network_id(network):
    """A quote's network as a CAIP-2 id, or None when it has none.

    Capitals are folded, because some payers (AgentCore is one) accept a network in any case: comparing "EIP155:8453"
    exactly would put a swapped wallet in a family the seller has no proof for, and let it through."""
    n = str(network or "").strip()
    low = n.lower()
    if low in NETWORKS:
        return NETWORKS[low]
    space, colon, ref = low.partition(":")
    if not colon:
        return n or None
    if space == "solana":  # some 402s give the whole genesis hash; CAIP-2 keeps its first 32 characters
        for known in _SOLANA.values():
            if ref.startswith(known.lower()):
                return "solana:" + known
    if space == "eip155":  # payers read an EVM chain as a number, so "eip155:08453" is paid on 8453
        return "eip155:" + ((ref.lstrip("0") or "0") if re.fullmatch(r"[0-9]+", ref) else ref)
    return space + ":" + n.split(":", 1)[1]


def applies_to(proof, network):
    """Does a proof count for a quote on this network (spec 3.1)? A scoped one counts only on its own.

    When the quote's EVM chain isn't plain digits, some payers still find a chain in it ("eip155:8453abc" as 8453), so
    it can't be ruled out and the seller's EVM proofs all count."""
    if not proof["network"]:
        return True
    own, quoted = network_id(proof["network"]), network_id(network)
    return own == quoted or (own.startswith("eip155:") and bool(re.match(r"eip155:(?![0-9]+\Z)", quoted or "")))


def refusal(result):
    """Why a check says not to pay, in a sentence, or None. Two results do: a mismatch, and a network the proof leaves
    out. Everything else is up to your own rules."""
    if result["outcome"] == "mismatch":
        return f"{result['host']} doesn't list {result['pay_to']} in its payout proof"
    if result.get("uncovered") == "network":
        return (f"{result['host']} has a payout proof, but not for {result['network'] or 'a network this 402 names'}. "
                "A hijacked server can switch networks to get around a proof")
    return None


def family_of(address, tag=None):
    return tag or ("eip155" if EVM.fullmatch(address or "") else None)


def quote_family(pay_to, network):
    n = network_id(network) or ""
    return n.split(":", 1)[0] if ":" in n else family_of(pay_to)


def same_address(a, b):
    """Capitals don't matter in a 0x address, and do in every other kind (spec 6, step 3)."""
    if EVM.fullmatch(a or "") and EVM.fullmatch(b or ""):
        return a.lower() == b.lower()
    return a == b


def _usable(address, tag):
    if not isinstance(address, str) or not address:
        return False
    if tag is not None and (not isinstance(tag, str) or not NAMESPACE.fullmatch(tag)):
        return False
    if EVM.fullmatch(address):
        return True
    return tag != "eip155" and bool((TAGGED if tag else LEGACY).fullmatch(address))


def message(domain, address, issued, network=None):
    """The text a wallet signs (spec 4)."""
    return (f"x402 payout verification\n\nDomain: {domain.lower()}\n"
            f"Pay-to: {address.lower() if EVM.fullmatch(address) else address}\n"
            + (f"Network: {network}\n" if network else "") + f"Issued: {issued}")


def forwarded_message(domain, issued, addresses):
    """The text that signs a relay's forwarded list (spec 4.4)."""
    norm = sorted({a.lower() if EVM.fullmatch(a) else a for a in addresses}, key=lambda a: a.encode("utf-8"))
    return f"x402 payout forwarding\n\nDomain: {domain.lower()}\nIssued: {issued}\nForwarded:" + "".join("\n" + a for a in norm)


def _signed_by(address, text, signature):
    raw = hexbytes(signature)
    return bool(raw) and len(raw) == 65 and recover_address(personal_hash(text), raw) == address.lower()


def _signature(domain, address, issued, signature, network):
    """valid | unverifiable | none. Never "invalid": without a chain call, a contract wallet's signature and a wrong
    one look the same (spec 6.2)."""
    if not signature:
        return "none"
    if issued and EVM.fullmatch(address) and _signed_by(address, message(domain, address, issued, network), signature):
        return "valid"
    return "unverifiable"


def _proof(source, domain, address, issued, signature, family, network):
    status = _signature(domain, address, issued, signature, network)
    return {"address": address, "family": family, "network": network, "issued": issued, "signature": status,
            "level": source + "_signed" if status == "valid" else source}


def parse_record(text, domain):
    """One TXT record: a proof, "malformed" for an x402payto1 record that can't be used, or None for anything else."""
    fields, ours, repeated = {}, False, False
    for part in text.split(";"):
        k, eq, v = part.partition("=")
        k, v = k.strip().lower(), v.strip()
        if not eq or not k:
            continue
        repeated = repeated or k in fields
        fields[k] = v
        ours = ours or (k == "v" and v == "x402payto1")
    if not ours:
        return None
    if repeated:
        return "malformed"  # the same key twice: checkers could keep different values (spec 3.1)
    tag, network = fields["n"].lower() if "n" in fields else None, None
    if "c" in fields:
        m = CAIP2.fullmatch(fields["c"])
        if not m or (tag is not None and tag != m.group(1)):
            return "malformed"
        network, tag = fields["c"], m.group(1)
    address = fields.get("a")
    if not _usable(address, tag):
        return "malformed"
    return _proof("dns", domain, address, fields.get("d") or None, fields.get("s") or None, family_of(address, tag), network)


def parse_file(data, host):
    """(proofs, malformed) from a parsed /.well-known/x402-payto.json."""
    if not isinstance(data, dict) or str(data.get("domain") or "").strip().lower() != host:
        return [], True
    proofs, bad = [], False
    entries = data.get("payTo") if isinstance(data.get("payTo"), list) else []
    for e in entries[:MAX_ENTRIES]:
        e = {"address": e} if isinstance(e, str) else e if isinstance(e, dict) else {}
        address, tag, net, scope = e.get("address"), e.get("namespace"), e.get("network"), None
        if isinstance(net, str) and ":" in net:  # a CAIP-2 network scopes the entry like c= (spec 3.2)
            m = CAIP2.fullmatch(net)
            if not m or (tag is not None and tag != m.group(1)):
                bad = True
                continue
            scope, tag = net, m.group(1)
        if not _usable(address, tag):
            bad = True
            continue
        proofs.append(_proof("site", host, address, e.get("issued"), e.get("signature"), family_of(address, tag), scope))
    return proofs, bad


def check_forwarded(host, fw, own):
    """(status, addresses) for a relay's list. It counts only when signed by a wallet the host itself proves (spec 4.4)."""
    if fw is None:
        return "none", []
    if not isinstance(fw, dict):
        return "invalid", []
    addrs = [a for a in fw["addresses"] if isinstance(a, str)] if isinstance(fw.get("addresses"), list) else []
    signer, issued, sig = str(fw.get("signer") or ""), fw.get("issued"), fw.get("signature")
    if len(addrs) > MAX_FORWARDED or not issued or not sig or not EVM.fullmatch(signer):
        return "invalid", []
    if not any(same_address(a, signer) for a in own):
        return "unproven-signer", []
    if not _signed_by(signer, forwarded_message(host, issued, addrs), sig):
        return "invalid", []
    return "valid", addrs


def decide_records(host, records, file, pay_to, network=None):
    """One quote against proofs in hand. records: (name, TXT text) pairs; file: the parsed file, or None."""
    host, network = host.lower(), network_id(network)
    parsed = [p for p in (parse_record(text, name) for name, text in records) if p]
    dns = [p for p in parsed if p != "malformed"]
    dns_broken = len(dns) < len(parsed)
    site, file_broken = parse_file(file, host) if file is not None else ([], False)
    # DNS decides when it exists, broken or not: whoever takes over the web server can write the file (spec 6, step 1).
    own = dns if dns else [] if dns_broken else site
    named = isinstance(file, dict) and str(file.get("domain") or "").strip().lower() == host
    fw_status, forwarded = check_forwarded(host, file.get("forwarded") if named else None, [p["address"] for p in own])
    base = {"host": host, "pay_to": pay_to, "network": network, "forwarded_list": fw_status, "history": "none"}
    counts = [p for p in own if applies_to(p, network)]
    mine = sorted((p for p in counts if same_address(p["address"], pay_to)), key=lambda p: not p["level"].endswith("_signed"))
    if mine:
        return {"outcome": "verified", "level": mine[0]["level"], "signature": mine[0]["signature"],
                "issued": mine[0]["issued"], **base}
    if any(same_address(a, pay_to) for a in forwarded):
        return {"outcome": "forwarded", **base}
    fam = quote_family(pay_to, network)
    same_family = [p for p in own if fam is None or p["family"] is None or p["family"] == fam]
    if any(p in counts for p in same_family):
        return {"outcome": "mismatch", **base}
    if own:  # it publishes proofs, and none counts for this quote (spec 6.2, uncovered)
        return {"outcome": "absent", "uncovered": "network" if same_family else "family", **base}
    return {"outcome": "malformed" if dns_broken or file_broken else "absent", **base}


def decide(host, dns=(), file=None, pay_to=None, network=None):
    """decide_records() with every record at the host itself: the shape of the shared test cases."""
    return decide_records(host, [(host.lower(), t) for t in dns], file, pay_to, network)
