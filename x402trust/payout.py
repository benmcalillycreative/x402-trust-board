"""Verified payout addresses: proof that a seller's pay-to address is really theirs.

A listing can name any address. Nothing in x402 or the Bazaar proves that the
wallet getting paid belongs to whoever runs the endpoint. This module checks two
proofs a seller can publish, both optional and free:

1. Their own site lists the address, in a small file at
       https://<host>/.well-known/x402-payto.json
   or their DNS does, in a TXT record at
       _x402-payto.<domain>
   That shows whoever controls the site (or the domain) chose that address.

2. The wallet itself signs a short message naming the domain:

       x402 payout verification

       Domain: example.com
       Pay-to: 0xabc…   (lowercase)
       Issued: 2026-11-04

   That shows whoever holds the wallet agrees. Ordinary wallets are checked by
   recovering the signer from the signature; smart-contract wallets (for example
   Coinbase Smart Wallet) through an ERC-1271 call on Base.

Both together mean the site and the wallet belong to the same party. DNS is the
stronger of the two, because someone who breaks into a web server usually can't
change the domain's DNS.

File format (one file per host):
    {"version": 1, "domain": "api.example.com",
     "payTo": [{"address": "0x…", "issued": "2026-11-04", "signature": "0x…"}]}

DNS format (one TXT record per address; covers the domain and its subdomains):
    _x402-payto.example.com  TXT  "v=x402payto1; a=0x…; d=2026-11-04; s=0x…"

The signature is optional. Without it the address counts as "declared by the
site" but not verified. Each host is checked at most once a day.
"""

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config, db, netguard, psl
from .ethsig import hexbytes, keccak256, personal_hash, recover_address
from .parse import norm_addr
from .probe import NoRedirect

WELL_KNOWN = "/.well-known/x402-payto.json"
DNS_LABEL = "_x402-payto."
MESSAGE = "x402 payout verification\n\nDomain: {domain}\nPay-to: {address}\nIssued: {issued}"
ERC6492_SUFFIX = bytes.fromhex("64926492" * 8)

# Hosting platforms where many unrelated people share one parent domain. A DNS
# record on a parent like onrender.com proves nothing about a customer's subdomain.
# The Public Suffix List's private section is the main source (psl.py); this list
# stays on top for platforms it covers only in part or not at all.
SHARED_SUFFIXES = {
    "workers.dev", "pages.dev", "onrender.com", "vercel.app", "netlify.app", "fly.dev",
    "up.railway.app", "railway.app", "herokuapp.com", "github.io", "hf.space", "sslip.io",
    "nip.io", "run.app", "appspot.com", "amazonaws.com", "cloudfront.net", "azurewebsites.net",
    "duckdns.org", "ngrok.app", "ngrok-free.app", "replit.app", "repl.co", "deno.dev",
    "supabase.co", "firebaseapp.com", "web.app", "elestio.app", "base44.app",
}

LEVELS = {"dns_signed": 4, "site_signed": 3, "dns": 2, "site": 1, "manifest": 0}
MANIFEST = "/.well-known/x402"  # the service manifest many x402 sellers already publish

SCHEMA = """
CREATE TABLE IF NOT EXISTS payout_checks (
    host        TEXT PRIMARY KEY,
    checked_at  TEXT NOT NULL,
    summary     TEXT                -- what was found, for `payout HOST` and debugging
);
CREATE TABLE IF NOT EXISTS payout_proofs (
    host        TEXT NOT NULL,      -- the endpoint host this proof applies to
    source      TEXT NOT NULL,      -- site | dns
    domain      TEXT NOT NULL,      -- the domain named in the proof
    address     TEXT NOT NULL,      -- normalized (EVM lowercase)
    issued      TEXT,
    signer      TEXT NOT NULL,      -- wallet | contract | unsigned | invalid | unverifiable
    detail      TEXT,
    PRIMARY KEY (host, source, address)
);
CREATE TABLE IF NOT EXISTS payout_forwarded (
    host        TEXT NOT NULL,      -- a relay's validly signed forwarded list (spec 3.2, 4.4)
    address     TEXT NOT NULL,      -- normalized (EVM lowercase)
    signer      TEXT NOT NULL,
    issued      TEXT,
    PRIMARY KEY (host, address)
);
-- Every distinct proof record ever read (payout_proofs is rewritten on each read). Kept for good.
CREATE TABLE IF NOT EXISTS payout_history (
    host        TEXT NOT NULL,
    source      TEXT NOT NULL,      -- site | dns | manifest | forwarded
    domain      TEXT,
    address     TEXT NOT NULL,
    issued      TEXT,
    signer      TEXT NOT NULL,
    first_seen  TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS payout_history_key ON payout_history
    (host, source, address, COALESCE(issued, ''), signer);
CREATE TRIGGER IF NOT EXISTS payout_history_proof AFTER INSERT ON payout_proofs BEGIN
    INSERT OR IGNORE INTO payout_history VALUES (NEW.host, NEW.source, NEW.domain, NEW.address, NEW.issued,
        NEW.signer, strftime('%Y-%m-%dT%H:%M:%SZ','now'));
END;
CREATE TRIGGER IF NOT EXISTS payout_history_forwarded AFTER INSERT ON payout_forwarded BEGIN
    INSERT OR IGNORE INTO payout_history VALUES (NEW.host, 'forwarded', NULL, NEW.address, NEW.issued,
        NEW.signer, strftime('%Y-%m-%dT%H:%M:%SZ','now'));
END;
CREATE TABLE IF NOT EXISTS payout_seen (
    host        TEXT NOT NULL,      -- every address a host's proof has counted, kept after it's gone
    address     TEXT NOT NULL,
    source      TEXT NOT NULL,      -- site | dns | manifest
    level       TEXT NOT NULL,      -- the level it had (see LEVELS)
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    PRIMARY KEY (host, address, source)
);
"""

# A new address in a host's payout proof only counts after this long, if the host already had a proven
# address before it (trust on first use, like SSH host keys). Whoever takes over a web server can rewrite the
# .well-known file and sign it with a wallet of their own; whoever takes over the domain at the registrar can
# do the same with DNS. Holding the new address means the board keeps trusting the old one meanwhile (quotes of
# the new one show as a mismatch) while watchers get an email that it was listed (alerts.py). A planned rotation passes: list
# the new address alongside the old one, wait out the hold, then switch. First-time proofs aren't held.
HOLD_HOURS = 72
ANCHOR_DAYS = 30  # an earlier address only anchors the host if a check saw it this recently
GONE_DAYS = 30    # how long a DNS proof that disappeared is still mentioned (see gone())


# ---------- proof checking ----------

def message(domain, address, issued, network=None):
    """The signed text (spec 4). A network-scoped proof (c=, or a file entry's network) adds a Network line."""
    text = MESSAGE.format(domain=domain.lower(), address=address.lower(), issued=issued)
    return text.replace("\nIssued: ", f"\nNetwork: {network}\nIssued: ") if network else text


FORWARD_HEADER = "x402 payout forwarding\n\nDomain: {domain}\nIssued: {issued}\nForwarded:"
EVM = re.compile(r"0x[0-9a-fA-F]{40}")
LEGACY = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")     # untagged non-EVM records predate n= and were Solana
TAGGED = re.compile(r"[-.%a-zA-Z0-9]{1,128}")           # CAIP-10 account address, when n= names the family
NAMESPACE = re.compile(r"[-a-z0-9]{3,8}")               # CAIP-2 namespace
CAIP2 = re.compile(r"([-a-z0-9]{3,8}):([-_a-zA-Z0-9]{1,32})")  # CAIP-2 chain ID, for c= and a file entry's network
# The chains the board can ask a contract wallet whether it signed (ERC-1271), by CAIP-2 chain ID.
def SIGNATURE_RPCS():
    return {k: v for k, v in (("eip155:8453", config.BASE_RPC_URL), ("eip155:4217", config.TEMPO_RPC_URL)) if v}


_SOLANA = {"mainnet": "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp", "devnet": "EtWTRABZaYq6iMfeYKouRu166VU2xqa1",
           "testnet": "4uhcVJyU9pJkvQyS88uRDiswHXSCkY3z"}
# Names some 402s use for a network (x402 v1 does), by CAIP-2 id. Same list as proofs.js (a test compares them).
NETWORKS = {
    "base": "eip155:8453", "base-sepolia": "eip155:84532", "ethereum": "eip155:1", "sepolia": "eip155:11155111",
    "polygon": "eip155:137", "polygon-amoy": "eip155:80002", "avalanche": "eip155:43114", "avalanche-fuji": "eip155:43113",
    "arbitrum": "eip155:42161", "optimism": "eip155:10", "solana": "solana:" + _SOLANA["mainnet"],
    **{"solana-" + k: "solana:" + v for k, v in _SOLANA.items()},
}


def network_id(network):
    """A quote's network as a CAIP-2 id, or None. The same as networkId() in proofs.js: a 402 can write one network
    several ways, and compared as written a swapped wallet could look like it's on a network the proof doesn't cover."""
    n = str(network or "").strip()
    low = n.lower()
    if low in NETWORKS:
        return NETWORKS[low]
    space, colon, ref = low.partition(":")
    if not colon:
        return n or None
    if space == "solana":
        for known in _SOLANA.values():
            if ref.startswith(known.lower()):
                return "solana:" + known
    if space == "eip155":  # payers read an EVM chain as a number, so "eip155:08453" is paid on 8453
        return "eip155:" + ((ref.lstrip("0") or "0") if re.fullmatch("[0-9]+", ref) else ref)
    return space + ":" + n.split(":", 1)[1]


def applies(scope, network):
    """Does a proof count for a quote on this network? scope is the set of networks it's scoped to (spec 3.1 c=),
    or None for an unscoped proof, which counts across its family. When the quote's EVM chain isn't plain digits,
    some payers still find a chain in it, so it can't be ruled out: every EVM proof counts. Same as proofs.js."""
    if scope is None:
        return True
    quoted, own = network_id(network), {network_id(s) for s in scope}
    unreadable = bool(re.match(r"eip155:(?![0-9]+\Z)", quoted or ""))
    return quoted in own or (unreadable and any(s and s.startswith("eip155:") for s in own))


MAX_FORWARDED = 256


def family_of(address, tag=None):
    """An address's chain family (spec 6.2): its tag, eip155 for a 0x address, else None (unknown)."""
    if tag:
        return tag
    return "eip155" if EVM.fullmatch(address or "") else None


def quote_family(pay_to, network=None):
    """A quote's family: its CAIP-2 network's namespace, else the same inference from the address."""
    n = network_id(network) or ""
    return n.split(":", 1)[0] if ":" in n else family_of(pay_to)


def bad_address(address, tag=None):
    """None when an address (with its optional family tag) is usable, else why not (spec 3.1, 3.2)."""
    if not address:
        return "no address"
    if tag is not None and not NAMESPACE.fullmatch(tag):
        return "bad namespace tag"
    if tag == "eip155" and not EVM.fullmatch(address):
        return "eip155 tag on a non-0x address"
    if EVM.fullmatch(address):
        return None
    return None if (TAGGED if tag else LEGACY).fullmatch(address) else "unrecognised address"


def forwarded_message(domain, issued, addresses):
    """The forwarded list's signed text (spec 4.4): addresses deduplicated, 0x lower-cased, sorted by UTF-8 bytes."""
    norm = sorted({a.lower() if EVM.fullmatch(a) else a for a in addresses}, key=lambda a: a.encode("utf-8"))
    return FORWARD_HEADER.format(domain=domain.lower(), issued=issued) + "".join("\n" + a for a in norm)


def check_forwarded(domain, fw, own_signers):
    """(status, addresses) for a file's forwarded list: valid only when signed (EIP-191, an EOA) by a wallet the
    domain proves at its deciding level. status: none | invalid | unproven-signer | valid."""
    if not fw:
        return "none", []
    if not isinstance(fw, dict):
        return "invalid", []
    addrs = [a for a in (fw.get("addresses") or []) if isinstance(a, str)] if isinstance(fw.get("addresses"), list) else []
    signer, issued, sig = str(fw.get("signer") or ""), fw.get("issued"), fw.get("signature")
    if len(addrs) > MAX_FORWARDED or not issued or not sig or not EVM.fullmatch(signer):
        return "invalid", []
    if signer.lower() not in {a.lower() for a in own_signers}:
        return "unproven-signer", []
    raw = hexbytes(sig)
    if not raw or len(raw) != 65:
        return "invalid", []
    if recover_address(personal_hash(forwarded_message(domain, issued, addrs)), raw) != signer.lower():
        return "invalid", []
    return "valid", addrs


def _valid_date(issued):
    try:
        d = datetime.strptime(issued, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return False
    return d <= datetime.now(timezone.utc) + timedelta(days=1)


def _rpc(method, params, url=None):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(url or config.BASE_RPC_URL, data=body, method="POST",
                                 headers={"Content-Type": "application/json",
                                          "User-Agent": config.USER_AGENT})
    with urllib.request.urlopen(req, timeout=config.PROBE_TIMEOUT) as resp:
        out = json.loads(resp.read(65536))
    if "error" in out:
        raise RuntimeError(out["error"])
    return out.get("result")


def _erc1271_valid(address, msg_hash, signature, url=None):
    """Ask a smart-contract wallet whether it signed this hash. None if there's no contract at the
    address on this chain, so the caller can try the next one."""
    if _rpc("eth_getCode", [address, "latest"], url) in (None, "0x", "0x0"):
        return None
    sig = signature
    padded = sig + b"\x00" * (-len(sig) % 32)
    data = ("0x1626ba7e" + msg_hash.hex() + (64).to_bytes(32, "big").hex()
            + len(sig).to_bytes(32, "big").hex() + padded.hex())
    result = _rpc("eth_call", [{"to": address, "data": data}, "latest"], url) or ""
    return result.lower().startswith("0x1626ba7e")


def check_signature(domain, address, issued, signature, network=None):
    """(signer, detail): wallet / contract when the signature checks out. A contract wallet is asked only on the
    network the proof names (spec 4.1): never on a chain a quote picked."""
    if not signature:
        return "unsigned", ""
    if not re.fullmatch(r"0x[0-9a-fA-F]{40}", address or ""):
        return "unverifiable", "only Ethereum-style (0x…) addresses can be signature-checked so far"
    if not _valid_date(issued):
        return "invalid", "issued date missing, malformed, or in the future"
    sig = hexbytes(signature)
    if not sig:
        return "invalid", "signature is not hex"
    msg_hash = personal_hash(message(domain, address, issued, network))
    if len(sig) == 65 and recover_address(msg_hash, sig) == address.lower():
        return "wallet", ""
    if sig.endswith(ERC6492_SUFFIX):
        return "unverifiable", "smart wallet not deployed yet (ERC-6492); deploy it or sign with a regular wallet"
    # A smart wallet is checked on the network its proof names, and only there (spec 4.1): without one, the
    # same address on another chain could be undeployed or someone else's, so there's nothing safe to ask.
    if not network:
        # Asking a chain whether the address is a contract at all is safe; asking it to validate isn't. An address
        # with no code on any chain here is an ordinary wallet whose signature doesn't match: invalid.
        for name, url in SIGNATURE_RPCS().items():
            try:
                code = _rpc("eth_getCode", [address, "latest"], url)
            except Exception as exc:
                return "unverifiable", f"couldn't reach {name} to see whether this is a smart wallet: {exc}"[:200]
            if code not in (None, "0x", "0x0"):
                return "unverifiable", ("a smart wallet's signature is checked only on the network its proof names: "
                                        "add c= (for example c=eip155:8453) to the record")
        return "invalid", "signature doesn't match this address and message"
    url = SIGNATURE_RPCS().get(network)
    if not url:
        return "unverifiable", f"no RPC here to check a smart-wallet signature on {network}"
    try:
        ok = _erc1271_valid(address, msg_hash, sig, url)
    except Exception as exc:  # RPC trouble: try again tomorrow rather than call it invalid
        return "unverifiable", f"couldn't reach {network} to check a smart-wallet signature: {exc}"[:200]
    if ok:
        return "contract", ""
    return "invalid", "signature doesn't match this address and message"


# ---------- reading the proofs ----------

def parse_file(text, host):
    """Entries from a .well-known file. Returns (entries, problem)."""
    try:
        data = json.loads(text)
    except ValueError:
        return [], "file isn't valid JSON"
    if not isinstance(data, dict) or not isinstance(data.get("payTo"), list):
        return [], 'file needs a "payTo" list'
    domain = str(data.get("domain") or host).lower()
    if domain != host:
        return [], f'file says domain "{domain}" but was served from {host}'
    out, bad = [], 0
    for item in data["payTo"][:20]:
        if isinstance(item, str):
            item = {"address": item}
        if isinstance(item, dict) and item.get("address"):
            address = str(item["address"])
            tag = item.get("namespace")
            net = item.get("network")
            scope = None
            if isinstance(net, str) and ":" in net:  # a CAIP-2 network scopes the entry like c= (spec 3.2)
                m = CAIP2.fullmatch(net)
                if not m or (tag is not None and tag != m.group(1)):
                    bad += 1
                    continue
                scope, tag = net, (tag if tag is not None else m.group(1))
            if bad_address(address, tag):
                bad += 1
                continue
            out.append((domain, address, item.get("issued"), item.get("signature"), family_of(address, tag), scope))
    problem = "" if out else "no addresses listed"
    if bad:
        problem = (problem + "; " if problem else "") + f"{bad} unusable entr{'y' if bad == 1 else 'ies'}"
    return out, problem


def parse_forwarded(text, host):
    """The forwarded list from a host's file (unchecked), or None."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or str(data.get("domain") or host).lower() != host:
        return None
    return data.get("forwarded")


def parse_manifest(text):
    """Pay-to addresses named in a site's own x402 service manifest (/.well-known/x402).

    Weaker than the payout file: it's unsigned and not made for this purpose, so it can
    confirm an address the endpoint asks for, but never on its own make a mismatch."""
    try:
        data = json.loads(text)
    except ValueError:
        return []
    found = set()

    def walk(node, depth=0):
        if depth > 6 or len(found) > 20:
            return
        if isinstance(node, dict):
            for k, v in node.items():
                if k in ("payTo", "pay_to") and isinstance(v, str):
                    found.add(v)
                elif k == "payToByNetwork" and isinstance(v, dict):
                    found.update(x for x in v.values() if isinstance(x, str))
                else:
                    walk(v, depth + 1)
        elif isinstance(node, list):
            for v in node[:200]:
                walk(v, depth + 1)

    walk(data)
    return sorted(a for a in found if re.fullmatch(r"0x[0-9a-fA-F]{40}|[1-9A-HJ-NP-Za-km-z]{32,44}", a))


def is_proof_txt(rec):
    """Whether a TXT record is meant as a payout proof (v=x402payto1), usable or not."""
    return any(k.strip().lower() == "v" and v.strip() == "x402payto1"
               for k, _, v in (part.partition("=") for part in rec.split(";")))


def parse_txt(records, domain):
    out = []
    for rec in records:
        fields, repeated = {}, False
        for part in rec.split(";"):
            k, eq, v = part.partition("=")
            k = k.strip().lower()
            if not eq or not k:
                continue
            repeated = repeated or k in fields
            fields[k] = v.strip()
        if repeated:
            continue  # malformed: the same key twice, so verifiers could keep different values (spec 3.1)
        if fields.get("v") == "x402payto1" and fields.get("a"):
            tag = fields["n"].lower() if "n" in fields else None
            scope = None
            if "c" in fields:  # c= scopes the proof to one network; its namespace is the family (spec 3.1)
                m = CAIP2.fullmatch(fields["c"])
                if not m or (tag is not None and tag != m.group(1)):
                    continue  # malformed
                scope, tag = fields["c"], (tag if tag is not None else m.group(1))
            if bad_address(fields["a"], tag):
                continue  # malformed: decide as if absent (spec 6.2)
            out.append((domain, fields["a"], fields.get("d"), fields.get("s"), family_of(fields["a"], tag), scope))
    return out


def dns_names(host):
    """The host and its parents that a DNS proof could sit on.

    Empty for shared hosting (a DNS record on onrender.com says nothing about one
    customer's subdomain); those sellers use the .well-known file instead."""
    h = host.lower().rstrip(".")
    if re.fullmatch(r"[0-9.]+|\[?[0-9a-f:]+\]?", h) or "." not in h:
        return []  # an IP address or bare name has no DNS of its own to check
    if any(h == s or h.endswith("." + s) for s in SHARED_SUFFIXES):
        return []
    suffix, shared = psl.public_suffix(h)
    if shared or h == suffix:
        return []
    labels = h.split(".")
    names = []
    for i in range(len(labels)):
        name = ".".join(labels[i:])
        if name == suffix:
            break
        names.append(name)
    return names


_opener = urllib.request.build_opener(NoRedirect)


def fetch_file(host, path=WELL_KNOWN):
    url = f"https://{host}{path}"
    try:
        netguard.check_url(url)
    except netguard.Blocked as exc:
        return None, str(exc)
    req = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT,
                                               "Accept": "application/json"})
    try:
        with _opener.open(req, timeout=config.PROBE_TIMEOUT) as resp:
            return resp.read(65536).decode("utf-8", "replace"), ""
    except urllib.error.HTTPError as exc:
        return None, f"HTTP {exc.code}"
    except Exception as exc:
        return None, str(exc)[:120]


def fetch_txt(name, with_dnssec=False):
    """TXT records for a name, via DNS-over-HTTPS (the standard library has no DNS client). with_dnssec: also
    return validated | insecure | unknown from the resolver's AD bit (spec 6.2)."""
    url = config.DOH_URL + "?" + urllib.parse.urlencode({"name": name, "type": "TXT"})
    req = urllib.request.Request(url, headers={"Accept": "application/dns-json",
                                               "User-Agent": config.USER_AGENT})
    with urllib.request.urlopen(req, timeout=config.PROBE_TIMEOUT) as resp:
        data = json.loads(resp.read(65536))
    status = data.get("Status", 0)
    if status not in (0, 3):  # SERVFAIL, REFUSED...: no evidence either way, never "no record"
        raise RuntimeError(f"DNS lookup failed (status {status})")
    if status == 3 and any(a.get("type") == 5 for a in data.get("Answer") or []):
        # NXDOMAIN through a CNAME: the chain points at a name that doesn't exist (spec 3.1)
        raise RuntimeError("the _x402-payto CNAME points at a name that doesn't exist")
    out = []
    for ans in data.get("Answer") or []:
        if ans.get("type") == 16:
            out.append("".join(re.findall(r'"((?:[^"\\]|\\.)*)"', ans.get("data", ""))) or ans.get("data", ""))
    if with_dnssec:
        ad = data.get("AD")
        return out, ("validated" if ad is True else "insecure" if ad is False else "unknown")
    return out


def check_host(host):
    """Look for both kinds of proof for one host. Returns (proofs, summary).

    proofs is None when a DNS lookup failed (SERVFAIL, REFUSED, a timeout, an unreadable answer, a dangling
    CNAME): that's no evidence either way, not "no DNS proof", so the file must not stand in for DNS on this
    pass and the host keeps what was recorded before (spec 6, step 1). Only a clean NOERROR or NXDOMAIN at
    every name lets the file count."""
    proofs, notes, dns_failed = [], [], False
    text, problem = fetch_file(host)
    fw = None
    if text is not None:
        entries, problem = parse_file(text, host)
        for e in entries:
            proofs.append(("site",) + e)
        fw = parse_forwarded(text, host)
    notes.append(f"site file: {problem or 'found'}")
    mtext, problem = fetch_file(host, MANIFEST)
    named = parse_manifest(mtext) if mtext else []
    if named:
        notes.append(f"x402 manifest: {len(named)} address(es)")
        proofs += [("manifest", host, a, None, None, family_of(a), None) for a in named]
    dnssec, dns_broken = {}, False
    for name in dns_names(host):
        try:
            records, dnssec[name] = fetch_txt(DNS_LABEL + name, with_dnssec=True)
        except Exception as exc:
            notes.append(f"dns {name}: lookup failed ({str(exc)[:60]})")
            dns_failed = True
            continue
        entries = parse_txt(records, name)
        broken = sum(map(is_proof_txt, records)) - len(entries)
        if broken:
            dns_broken = True
            notes.append(f"dns {name}: {broken} broken record(s)")
        if entries:
            notes.append(f"dns {name}: {len(entries)} record(s)")
            proofs += [("dns",) + e for e in entries]
    if dns_broken and not any(p[0] == "dns" for p in proofs):
        # A broken record isn't "no record" (spec 6, step 1): the file can't stand in, because whoever takes over
        # the web server can write it. The seller has no usable proof until the record is fixed.
        if fw is not None or any(p[0] == "site" for p in proofs):
            notes.append("site file ignored: the DNS record is broken")
        proofs, fw = [p for p in proofs if p[0] != "site"], None
    checked = []
    for source, domain, address, issued, signature, family, scope in proofs:
        signer, detail = check_signature(domain, address, issued, signature, scope)
        checked.append({"source": source, "domain": domain, "address": norm_addr(address),
                        "issued": issued, "signer": signer, "detail": detail, "family": family, "network": scope,
                        "dnssec": dnssec.get(domain) if source == "dns" else None})
    if dns_failed:
        notes.append("DNS unchecked: kept the previous result")
        return None, "; ".join(notes)
    # A relay's forwarded list counts only under a signature from a wallet the host proves at its deciding level.
    deciding = "dns" if any(p["source"] == "dns" for p in checked) else "site"
    signers = [p["address"] for p in checked if p["source"] == deciding and level_of(p["source"], p["signer"])]
    status, addrs = check_forwarded(host, fw, signers)
    if fw is not None:
        notes.append(f"forwarded list: {status}" + (f" ({len(addrs)} addresses)" if addrs else ""))
    for a in addrs:
        checked.append({"source": "forwarded", "domain": host, "address": norm_addr(a), "issued": fw.get("issued"),
                        "signer": fw.get("signer", "").lower(), "detail": "", "family": family_of(a), "network": None})
    return checked, "; ".join(notes)


# ---------- the cycle step ----------

EXTRA_HOSTS_FILE = Path(__file__).resolve().parent.parent / "proof-hosts.txt"


def extra_hosts(path=None):
    """Domains listed in proof-hosts.txt: they publish a proof but no catalog lists them."""
    try:
        lines = Path(path or EXTRA_HOSTS_FILE).read_text().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        h = line.split("#")[0].strip().lower().rstrip(".")
        if h and re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", h) and h not in out:
            out.append(h)
    return out


def due_hosts(conn):
    """Hosts that quoted a pay-to address recently and haven't been checked today, plus the domains in
    proof-hosts.txt. Hosts someone gets alerts for are read every cycle, so a new wallet is reported early."""
    from . import alerts  # alerts imports this module
    since = (datetime.now(timezone.utc) - timedelta(days=config.SCORE_WINDOW_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=20)).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = conn.execute(
        """SELECT DISTINCT e.host FROM probes p JOIN endpoints e USING (resource)
           WHERE p.ts >= ? AND p.quoted_pay_to IS NOT NULL AND e.host IS NOT NULL
             AND e.host NOT IN (SELECT host FROM payout_checks WHERE checked_at >= ?)""",
        (since, cutoff)).fetchall()
    hosts = [r[0].split(":")[0] for r in rows]
    recent = {r[0] for r in conn.execute("SELECT host FROM payout_checks WHERE checked_at >= ?", (cutoff,))}
    hosts += [h for h in extra_hosts() if h not in recent and h not in hosts]
    return hosts + [h for h in alerts.watched_hosts() if h not in hosts]


def level_of(source, signer):
    """The proof level for one stored proof, or None if it proves nothing."""
    if signer == "invalid":
        return None  # a broken signature proves nothing either way; don't count the claim
    if source == "manifest":
        return "manifest"
    return ("dns" if source == "dns" else "site") + ("_signed" if signer in ("wallet", "contract") else "")


def save(conn, host, proofs, summary, now=None):
    now = now or db.now()
    _migrate(conn)
    conn.execute("DELETE FROM payout_proofs WHERE host=?", (host,))
    conn.execute("DELETE FROM payout_forwarded WHERE host=?", (host,))
    # One row per (source, address): an address scoped to several networks keeps them all (space-separated), and
    # an unscoped proof of the same address makes the row family-wide (network NULL).
    scopes = {}
    for p in proofs:
        k = (p["source"], p["address"])
        if k in scopes and scopes[k] is None:
            continue
        scopes[k] = None if not p.get("network") else (scopes.get(k) or set()) | {p["network"]}
    for p in proofs:
        if p["source"] == "forwarded":
            conn.execute("INSERT OR REPLACE INTO payout_forwarded VALUES (?,?,?,?)",
                         (host, p["address"], p["signer"], p["issued"]))
            continue
        scope = scopes.get((p["source"], p["address"]))
        prev = conn.execute("SELECT signer FROM payout_proofs WHERE host=? AND source=? AND address=?",
                            (host, p["source"], p["address"])).fetchone()
        if prev and level_of(p["source"], prev[0]) and not level_of(p["source"], p["signer"]):
            continue  # keep the stronger of two records for the same address
        conn.execute("INSERT OR REPLACE INTO payout_proofs (host, source, domain, address, issued, signer, detail, family, "
                     "network, dnssec) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (host, p["source"], p["domain"], p["address"], p["issued"], p["signer"], p["detail"], p.get("family"),
                      " ".join(sorted(scope)) if scope else None, p.get("dnssec")))
        level = level_of(p["source"], p["signer"])
        if level:
            conn.execute(
                """INSERT INTO payout_seen VALUES (?,?,?,?,?,?)
                   ON CONFLICT (host, address, source) DO UPDATE SET level=excluded.level, last_seen=excluded.last_seen""",
                (host, p["address"], p["source"], level, now, now))
    conn.execute("INSERT OR REPLACE INTO payout_checks VALUES (?,?,?)", (host, now, summary))


def run(conn=None, hosts=None, log=print):
    conn = conn or db.connect()
    conn.executescript(SCHEMA)
    hosts = hosts or due_hosts(conn)
    if not hosts:
        return 0
    log(f"Checking payout proofs for {len(hosts):,} hosts")
    found = 0
    with ThreadPoolExecutor(max_workers=8) as pool:
        for host, (proofs, summary) in zip(hosts, pool.map(check_host, hosts)):
            if proofs is None:  # DNS couldn't be read: record the attempt, keep the proofs we had
                conn.execute("INSERT OR REPLACE INTO payout_checks VALUES (?,?,?)", (host, db.now(), summary))
                found += bool(conn.execute("SELECT 1 FROM payout_proofs WHERE host=? LIMIT 1", (host,)).fetchone())
                continue
            save(conn, host, proofs, summary)
            found += bool(proofs)
    conn.commit()
    log(f"Payout proofs: {found:,} of the {len(hosts):,} hosts re-checked this run publish one")
    return found


def _migrate(conn):
    conn.executescript(SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(payout_proofs)")}
    if "family" not in cols:  # chain family (spec 3.1 n=), added Dec 2026
        conn.execute("ALTER TABLE payout_proofs ADD COLUMN family TEXT")
        conn.commit()
    if "network" not in cols:  # network scope (spec 3.1 c=): space-separated CAIP-2 IDs, NULL = family-wide
        conn.execute("ALTER TABLE payout_proofs ADD COLUMN network TEXT")
        conn.commit()
    if "dnssec" not in cols:  # validated | insecure | unknown for a DNS proof's answer (spec 6.2)
        conn.execute("ALTER TABLE payout_proofs ADD COLUMN dnssec TEXT")
        conn.commit()


# Weakest source first, so the proof that decides is read last. A site's own manifest often names the same address
# with no network on it, and must not widen what the payout file or DNS record says.
# A proof with a broken signature proves nothing, so it says nothing about the network either.
_BY_STRENGTH = """FROM payout_proofs WHERE signer != 'invalid'
                  ORDER BY CASE source WHEN 'dns' THEN 2 WHEN 'site' THEN 1 ELSE 0 END"""


def families(conn):
    """{host: {address: family or None}} for stored proofs (None: an untagged non-EVM proof, which counts for
    every quote, as before n=)."""
    _migrate(conn)
    out = {}
    for host, address, family in conn.execute(f"SELECT host, address, family {_BY_STRENGTH}"):
        out.setdefault(host, {})[address] = family or family_of(address)
    return out


def scopes(conn):
    """{host: {address: set of CAIP-2 networks}} for proofs scoped with c= (spec 3.1); an address missing here is
    family-wide. DNS decides when it exists, so a DNS row's scope wins over a file row's."""
    _migrate(conn)
    out, dns = {}, set()
    for host, source, address, network in conn.execute(f"SELECT host, source, address, network {_BY_STRENGTH}"):
        if source == "dns":
            dns.add((host, address))
        elif (host, address) in dns:
            continue
        if network:
            out.setdefault(host, {})[address] = set(network.split())
        else:
            out.setdefault(host, {}).pop(address, None)
    return out


def forwarded(conn):
    """{host: set(addresses)} from relays' validly signed forwarded lists."""
    _migrate(conn)
    out = {}
    for host, address in conn.execute("SELECT host, address FROM payout_forwarded"):
        out.setdefault(host, set()).add(address)
    return out


def load(conn, now=None):
    """{host: {address: level}}, keeping the strongest proof per address.

    DNS decides when it exists: once a host has a DNS proof, an address that appears only in the
    well-known file or the manifest doesn't count. Whoever takes over the web server can rewrite
    the file (and sign it with a wallet of their own), but not the domain's DNS.

    Without DNS, a file address that's new on a host that already had a proven address is held for
    HOLD_HOURS: the earlier addresses keep counting instead (see HOLD_HOURS). Same for DNS addresses."""
    conn.executescript(SCHEMA)
    out, in_dns = {}, {}
    for host, source, address, signer in conn.execute("SELECT host, source, address, signer FROM payout_proofs"):
        level = level_of(source, signer)
        if not level:
            continue
        if source == "dns":
            in_dns.setdefault(host, set()).add(address)
        cur = out.setdefault(host, {}).get(address)
        if cur is None or LEVELS[level] > LEVELS[cur]:
            out[host][address] = level
    for host, addrs in in_dns.items():
        out[host] = {a: lv for a, lv in out[host].items() if a in addrs}
    now = datetime.strptime(now or db.now(), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    hold_from = (now - timedelta(hours=HOLD_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for host in out:
        source = "dns" if host in in_dns else "site"
        seen = conn.execute("SELECT address, level, first_seen, last_seen FROM payout_seen WHERE host=? AND source=?",
                            (host, source)).fetchall()
        first = {}
        for address, _level, first_seen, _last in seen:
            first[address] = min(first.get(address, first_seen), first_seen)
        held = {a for a in out[host] if first.get(a, "") >= hold_from}
        if not held:
            continue
        start = min(first[a] for a in held)
        anchor_from = (datetime.strptime(start, "%Y-%m-%dT%H:%M:%SZ") - timedelta(days=ANCHOR_DAYS)).strftime(
            "%Y-%m-%dT%H:%M:%SZ")
        anchors = {a: lv for a, lv, fs, ls in seen if a not in held and fs < start and ls >= anchor_from}
        if not anchors:
            # The host's first proof. Nothing to compare it against except what the endpoint was asking to be
            # paid at before it appeared: a hijacker who swaps the address and publishes a "first" proof for
            # it in the same move shouldn't come out verified. Hold it if it names an address the host wasn't
            # quoting; the usual switched-wallet checks apply meanwhile. A seller who proves the address it was
            # already using, or a brand-new host with no history, isn't held.
            #
            # "Already using" means its own 402s asked for the address at least one hold ago, so a seller with
            # several wallets in use has none of them held. Which was seen first doesn't matter: every such seller
            # has one the board happened to check later. Only live 402s count. Someone else can write a directory
            # listing that names a wallet, so a listing says nothing about what the seller was using.
            quotes = quoted_before(conn, host, anchor_from, start)
            settled = (datetime.strptime(start, "%Y-%m-%dT%H:%M:%SZ") - timedelta(hours=HOLD_HOURS)).strftime(
                "%Y-%m-%dT%H:%M:%SZ")
            new = set()
            for a in held:
                began = min([ts for ts, q in quotes if q == a] + [start])  # when the host started asking for it
                if began <= settled:
                    continue
                if any(q != a for ts, q in quotes if ts < began):
                    new.add(a)
            if new:
                out[host] = {a: lv for a, lv in out[host].items() if a not in new}
            continue
        kept = {a: lv for a, lv in out[host].items() if a not in held}
        for a, lv in anchors.items():
            if a not in kept or LEVELS[lv] > LEVELS[kept[a]]:
                kept[a] = lv
        out[host] = kept
    return out


def quoted_before(conn, host, since, until):
    """[(ts, address)] the host's endpoints asked to be paid at between two times (empty without probe data)."""
    try:
        rows = conn.execute(
            """SELECT p.ts, p.quoted_pay_to FROM probes p JOIN endpoints e USING (resource)
               WHERE (e.host = ? OR e.host LIKE ?) AND p.ts >= ? AND p.ts < ? AND p.quoted_pay_to IS NOT NULL
               ORDER BY p.ts""",
            (host, host + ":%", since, until)).fetchall()
    except Exception:
        return []
    return [(ts, norm_addr(q)) for ts, q in rows]


def held(conn, now=None):
    """{host: [address, ...]} for new addresses load() is holding right now (for `payout HOST` and pages)."""
    conn.executescript(SCHEMA)
    counted = load(conn, now)
    with_dns = {h for (h,) in conn.execute("SELECT DISTINCT host FROM payout_proofs WHERE source='dns'")}
    out = {}
    for host, address, source, signer in conn.execute("SELECT host, address, source, signer FROM payout_proofs"):
        if source == ("dns" if host in with_dns else "site") and level_of(source, signer) \
                and address not in counted.get(host, {}) and address not in out.get(host, []):
            out.setdefault(host, []).append(address)
    return out


def listed(conn, now=None):
    """{host: {address: {"source", "domain", "until"}}}: the addresses in each host's deciding proof (DNS when it has
    any, else the file) for every host whose proof has been read, {} when it publishes none. "until" is when the
    hold ends for an address being held, else None. For the alert about a newly listed wallet."""
    conn.executescript(SCHEMA)
    holding = held(conn, now)
    out = {h: {} for (h,) in conn.execute("SELECT host FROM payout_checks")}
    with_dns = {h for (h,) in conn.execute("SELECT DISTINCT host FROM payout_proofs WHERE source='dns'")}
    for host, source, domain, address, signer in conn.execute(
            "SELECT host, source, domain, address, signer FROM payout_proofs"):
        if source != ("dns" if host in with_dns else "site") or not level_of(source, signer):
            continue
        until = None
        if address in holding.get(host, []):
            first = conn.execute("SELECT first_seen FROM payout_seen WHERE host=? AND address=? AND source=?",
                                 (host, address, source)).fetchone()
            if first:
                until = (datetime.strptime(first[0], "%Y-%m-%dT%H:%M:%SZ") + timedelta(hours=HOLD_HOURS)).strftime(
                    "%Y-%m-%dT%H:%M:%SZ")
        out.setdefault(host, {})[address] = {"source": source, "domain": domain or host, "until": until}
    return out


def gone(conn, now=None):
    """{host: {"last_seen", "domain", "addresses"}} for hosts whose DNS listed a payout wallet and lists none now.

    On its own a missing record reads the same as one that was never there, so whoever takes over a domain could
    delete it and skip the hold a new wallet gets (Andrii Barabash found his agent paying in that case). The board
    remembers. "addresses" are the wallets the record last listed: being asked for one of those is nothing new,
    being asked for another is worth stopping for.

    Only a record that was up for at least HOLD_HOURS and seen in the last GONE_DAYS: taking one down is a seller's
    right, and a test that lasted an hour was never relied on. A failed lookup keeps the stored proof (run()), so it
    never counts as gone."""
    conn.executescript(SCHEMA)
    _migrate(conn)
    now = datetime.strptime(now or db.now(), "%Y-%m-%dT%H:%M:%SZ")
    since = (now - timedelta(days=GONE_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    there = {h for h, signer in conn.execute("SELECT host, signer FROM payout_proofs WHERE source='dns'")
             if level_of("dns", signer)}
    rows = {}
    for host, address, first, last in conn.execute(
            "SELECT host, address, first_seen, last_seen FROM payout_seen WHERE source='dns'"):
        if host not in there:
            rows.setdefault(host, []).append((address, first, last))
    out = {}
    for host, seen in rows.items():
        # Only wallets the record listed past the hold count as the seller's. A thief who swaps their own wallet in for
        # a day and then deletes the record would otherwise leave that wallet behind as the one it listed.
        settled = [(a, last) for a, first, last in seen if last >= since
                   and datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ") - datetime.strptime(first, "%Y-%m-%dT%H:%M:%SZ")
                   >= timedelta(hours=HOLD_HOURS)]
        if not settled:
            continue
        domain = conn.execute("SELECT domain FROM payout_history WHERE host=? AND source='dns' AND domain IS NOT NULL "
                              "ORDER BY first_seen DESC LIMIT 1", (host,)).fetchone()
        latest = max(last for _, last in settled)
        out[host] = {"last_seen": max(r[2] for r in seen), "domain": domain[0] if domain else host,
                     "addresses": sorted(a for a, last in settled if last == latest)}
    return out


def describe(conn, host):
    """Human-readable result for one host (for the `payout HOST` command)."""
    conn.executescript(SCHEMA)
    row = conn.execute("SELECT checked_at, summary FROM payout_checks WHERE host=?", (host,)).fetchone()
    lines = [f"{host}: " + (f"checked {row[0]} ({row[1]})" if row else "not checked yet")]
    for r in conn.execute("SELECT source, domain, address, issued, signer, detail FROM payout_proofs WHERE host=?",
                          (host,)):
        verdict = {"wallet": "VERIFIED (wallet signature)", "contract": "VERIFIED (smart-wallet signature)",
                   "unsigned": "declared, not signed", "invalid": "signature INVALID",
                   "unverifiable": "can't check signature"}[r[4]]
        lines.append(f"  {r[0]:<8} {r[2]}  {verdict}" + (f": {r[5]}" if r[5] else ""))
    for address in held(conn).get(host, []):
        lines.append(f"  HELD     {address}  new in the payout proof; counts {HOLD_HOURS}h after first seen "
                     "(the earlier address keeps counting until then)")
    was = gone(conn).get(host)
    if was:
        lines.append(f"  GONE     the DNS record at {DNS_LABEL}{was['domain']} was last there {was['last_seen']}")
    return "\n".join(lines)


# ---------- the whole decision, for the shared vectors ----------

def decide(host, dns=(), file=None, pay_to=None, network=None):
    """Spec 6 and 6.2 for one quote from proofs already in hand, stateless (history none): the same function as
    proofs.js decide(), checked against docs/payout-proof-vectors.json. dns: TXT record texts; file: parsed
    well-known file or None. Returns {outcome, level?, forwarded_list, history}."""
    host = host.lower()
    dns_entries = parse_txt(list(dns), host)
    dns_broken = sum(map(is_proof_txt, dns)) > len(dns_entries)
    malformed = dns_broken
    file_entries = []
    if file is not None:
        file_entries, problem = parse_file(json.dumps(file), host)
        if problem and ("domain" in problem or "unusable" in problem or not isinstance(file, dict)):
            malformed = True
    # A broken DNS record isn't "no record": the file can't stand in for it (spec 6, step 1).
    own = [("dns",) + e for e in dns_entries] if dns_entries else [] if dns_broken else [("site",) + e for e in file_entries]
    proven = []
    for source, domain, address, issued, signature, family, scope in own:
        signer, _ = check_signature(domain, address, issued, signature, scope)
        level = level_of(source, signer)
        proven.append({"address": address, "family": family, "level": level, "source": source,
                       "scope": {scope} if scope else None})
    fw = file.get("forwarded") if isinstance(file, dict) and str(file.get("domain") or "").lower() == host else None
    status, addrs = check_forwarded(host, fw, [p["address"] for p in proven if p["level"]])
    same = lambda a, b: a.lower() == b.lower() if EVM.fullmatch(a or "") and EVM.fullmatch(b or "") else a == b
    base = {"forwarded_list": status, "history": "none"}
    # Only proofs that count for this quote's network (spec 3.1 c=): a scoped proof is as if not published elsewhere.
    mine = next((p for p in proven if same(p["address"], pay_to) and applies(p["scope"], network)), None)
    if mine:
        return {"outcome": "verified", "level": mine["level"] or mine["source"], **base}
    if any(same(a, pay_to) for a in addrs):
        return {"outcome": "forwarded", **base}
    fam = quote_family(pay_to, network)
    in_family = [p for p in proven if applies(p["scope"], network) and (fam is None or p["family"] is None or p["family"] == fam)]
    if not in_family:
        # Proofs exist but none counts here (spec 6.2): for another network of this family, or only other families.
        same_family = any(fam is None or p["family"] is None or p["family"] == fam for p in proven)
        why = {"uncovered": "network" if same_family else "family"} if proven else {}
        return {"outcome": "malformed" if malformed and not proven else "absent", **why, **base}
    return {"outcome": "mismatch", **base}
