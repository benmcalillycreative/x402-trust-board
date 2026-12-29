import json
import re
from pathlib import Path

import pytest

from x402_payout_proof import core, psl

ROOT = Path(__file__).resolve().parents[3]
DOC = json.loads((ROOT / "docs" / "payout-proof-vectors.json").read_text())
EVM = "0xb0F1dB8AeDF5043493c405347167611dD0F0C391"
OTHER = "0x" + "ab" * 20


@pytest.mark.parametrize("case", DOC["cases"], ids=lambda c: c["id"])
def test_shared_case(case):
    i = case["input"]
    got = core.decide(i["host"], i["dns"], i["file"], i["quote"]["payTo"], i["quote"]["network"])
    for key, value in case["expected"].items():
        assert got[key] == value, (key, case["why"])
    assert got.get("uncovered") == case["expected"].get("uncovered"), case["why"]


def test_copies_match_the_board():
    here = Path(core.__file__).parent
    for name in ("psl.json", "psl.py", "ethsig.py"):
        assert (here / name).read_bytes() == (ROOT / "x402trust" / name).read_bytes(), name
    js = (ROOT / "packages/x402-trust-guard/proofs.js").read_text()
    listed = re.search(r"SHARED_SUFFIXES = \[(.*?)\]", js, re.S).group(1)
    assert set(re.findall(r'"([^"]+)"', listed)) == core.SHARED_SUFFIXES


@pytest.mark.parametrize("url, host", [
    ("https://API.Example.com./x?y=1", "api.example.com"),
    ("http://example.com:8080/", "example.com"),
    ("https://good.com@evil.com/", "evil.com"),
    ("https://good.com\\@evil.com/", None), ("https://good.com /", None), ("https://a.com\n.evil.com", None),
    ("ftp://example.com", None), ("example.com", None), ("https://", None), ("https://a.com:x/", None), (None, None),
])
def test_host_of(url, host):
    assert core.host_of(url) == host


def test_host_of_reads_urls_the_way_httpx_does():
    httpx = pytest.importorskip("httpx")
    for url in ("https://Bücher.example/a", "https://straße.example", "https://a.b:443/x", "https://u:p@h.example/"):
        assert core.host_of(url) == httpx.URL(url).raw_host.decode()


@pytest.mark.parametrize("host, names", [
    ("a.b.example.co.uk", ["a.b.example.co.uk", "b.example.co.uk", "example.co.uk"]),
    ("shop.onrender.com", []), ("x.github.io", []), ("127.0.0.1", []), ("localhost", []), ("com", []),
])
def test_dns_names(host, names):
    assert core.dns_names(host) == names


@pytest.mark.parametrize("network", ["eip155:8453", "EIP155:8453", "Eip155:8453", "base", "BASE", "base-sepolia", None])
def test_a_network_in_any_case_cannot_hide_a_swap(network):
    assert core.decide("s.example", [f"v=x402payto1; a={EVM}"], None, OTHER, network)["outcome"] == "mismatch"


@pytest.mark.parametrize("network", ["solana", "SOLANA:5eykt4usfv8p8njdtrepy1vzqkqzkvdp", "solana-mainnet",
                                     "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d"])
def test_solana_names_reach_a_scoped_proof(network):
    wallet = "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"
    rec = f"v=x402payto1; c=solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp; a={wallet}"
    assert core.decide("s.example", [rec], None, wallet, network)["outcome"] == "verified"
    assert core.decide("s.example", [rec], None, wallet.lower(), network)["outcome"] == "mismatch"


def test_scoped_proof_with_a_v1_name():
    rec = [f"v=x402payto1; c=eip155:8453; a={EVM}"]
    assert core.decide("s.example", rec, None, EVM.lower(), "base")["outcome"] == "verified"
    assert core.decide("s.example", rec, None, EVM, "base-sepolia")["outcome"] == "absent"


def test_broken_record_keeps_the_file_out():
    file = {"domain": "s.example", "payTo": [OTHER]}
    assert core.decide("s.example", ["v=x402payto1; a=nope"], file, OTHER)["outcome"] == "malformed"
    assert core.decide("s.example", [], file, OTHER)["outcome"] == "verified"


def test_public_suffix():
    assert psl.registrable("a.b.co.uk") == "b.co.uk"


@pytest.mark.parametrize("network, stops", [("eip155:137", True), ("polygon", True), ("eip155:8453", True), ("solana", False)])
def test_refusal(network, stops):
    got = core.decide("s.example", [f"v=x402payto1; c=eip155:8453; a={EVM}"], None, OTHER, network)
    assert bool(core.refusal(got)) is stops
    assert core.refusal(core.decide("s.example", [], None, OTHER, network)) is None


@pytest.mark.parametrize("network", ["eip155:08453", "eip155:8453abc", "eip155:0x2105"])
def test_an_odd_way_to_write_the_chain_cannot_hide_a_swap(network):
    rec = [f"v=x402payto1; c=eip155:8453; a={EVM}"]
    assert core.decide("s.example", rec, None, OTHER, network)["outcome"] == "mismatch"
    assert core.decide("s.example", rec, None, EVM, network)["outcome"] == "verified"
