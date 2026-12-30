import json
import threading

import pytest

from x402_payout_proof import ProofChecker

A, B = "0x" + "a1" * 20, "0x" + "b2" * 20


class Net:
    """A made-up internet: TXT records by name, and one site's file."""
    def __init__(self, txt=None, file=None, status=0, ttl=300, ad=None):
        self.txt, self.file, self.status, self.ttl, self.ad, self.asked, self.t = txt or {}, file, status, ttl, ad, [], 0.0
        self.extra = []

    def __call__(self, url, headers, timeout):
        self.asked.append(url)
        if "dns-query" in url:
            name = url.split("name=_x402-payto.")[1].split("&")[0]
            texts = self.txt.get(name, [])
            ans = self.extra + [{"type": 16, "TTL": self.ttl, "data": t if t.startswith('"') else f'"{t}"'} for t in texts]
            body = {"Status": self.status, "Answer": ans}
            if self.ad is not None:
                body["AD"] = self.ad
            return 200, json.dumps(body).encode()
        if isinstance(self.file, Exception):
            raise self.file
        return self.file or (404, b"")

    def checker(self):
        return ProofChecker(get=self, now=lambda: self.t)


def rec(a, more=""):
    return f"v=x402payto1; a={a}{more}"


def out(net, pay_to, url="https://api.shop.example/x", network="eip155:8453", checker=None):
    return (checker or net.checker()).check(url, pay_to, network)["outcome"]


def test_match_swap_and_nothing():
    net = Net({"shop.example": [rec(A)]})
    assert out(net, A.upper().replace("0X", "0x")) == "verified"
    assert out(net, B) == "mismatch"
    assert out(Net(), B) == "absent"


def test_a_kept_site_costs_nothing():
    net = Net({"shop.example": [rec(A)]}); c = net.checker()
    out(net, A, checker=c); n = len(net.asked)
    for _ in range(5):
        assert out(net, A, checker=c) == "verified"
    assert len(net.asked) == n == 2  # one per name; the file isn't needed


def test_expiry_follows_the_record():
    net = Net({"shop.example": [rec(A)]}, ttl=300); c = net.checker()
    out(net, A, checker=c); n = len(net.asked)
    net.t = 299; out(net, A, checker=c); assert len(net.asked) == n
    net.t = 301; out(net, A, checker=c); assert len(net.asked) > n


def test_rotation_passes_after_one_fresh_look():
    net = Net({"shop.example": [rec(A)]}, ttl=86400); c = net.checker()
    out(net, A, checker=c)
    net.txt["shop.example"].append(rec(B)); net.t = 61
    assert out(net, B, checker=c) == "verified"


def test_rechecks_are_limited_to_one_a_minute():
    net = Net({"shop.example": [rec(A)]}, ttl=86400); c = net.checker()
    out(net, A, checker=c); net.t = 61
    out(net, B, checker=c); n = len(net.asked)
    for i in range(20):
        assert out(net, "0x" + f"{i:040x}", checker=c) == "mismatch"
    assert len(net.asked) == n


def test_dns_trouble_is_never_an_answer_and_never_the_file():
    file = (200, json.dumps({"domain": "api.shop.example", "payTo": [B]}).encode())
    net = Net(file=file, status=2)
    assert out(net, B) == "unchecked"
    assert not any("well-known" in u for u in net.asked)


def test_dangling_cname():
    net = Net(status=3); net.extra = [{"type": 5, "TTL": 60, "data": "gone.example."}]
    assert out(net, A) == "unchecked"


def test_dns_beats_a_rewritten_file():
    net = Net({"shop.example": [rec(A)]}, file=(200, json.dumps({"domain": "api.shop.example", "payTo": [B]}).encode()))
    assert out(net, B) == "mismatch"


def test_file_when_dns_is_not_an_option():
    net = Net(file=(200, json.dumps({"domain": "shop.onrender.com", "payTo": [A]}).encode()))
    assert out(net, A, "https://shop.onrender.com/x") == "verified"
    assert out(net, B, "https://shop.onrender.com/x") == "mismatch"
    assert not any("dns-query" in u for u in net.asked)


@pytest.mark.parametrize("file, want", [
    ((200, b"<!doctype html><p>home"), "absent"), ((302, b""), "absent"), ((403, b""), "absent"),
    ((200, b"{nope"), "malformed"), ((200, b"[]"), "malformed"), ((200, b"[" * 60000), "malformed"),
    ((200, b" " * 70000 + b"{}"), "malformed"), ((200, b'{"domain":"else.example","payTo":[]}'), "malformed"),
    ((503, b""), "unchecked"), ((402, b"{}"), "unchecked"), (OSError("refused"), "unchecked"),
])
def test_files_that_do_not_work(file, want):
    assert out(Net(file=file), A) == want


def test_an_unreadable_file_does_not_soften_a_mismatch():
    assert out(Net({"shop.example": [rec(A)]}, file=OSError("down")), B) == "mismatch"


def test_long_records_and_dnssec():
    net = Net({"shop.example": ['"v=x402payto1; a=0x' + "a1" * 10 + '" "' + "a1" * 10 + '"']}, ad=True)
    got = net.checker().check("https://shop.example", A)
    assert (got["outcome"], got["dnssec"]) == ("verified", "validated")


def test_bad_input_raises():
    for url, pay in (("shop.example", A), ("https://shop.example", ""), ("https://shop.example", None)):
        with pytest.raises(ValueError):
            Net().checker().check(url, pay)


def test_threads():
    net = Net({"shop.example": [rec(A)]}); c = net.checker(); got = []
    ts = [threading.Thread(target=lambda i=i: got.append((i % 2, out(net, B if i % 2 else A, checker=c)))) for i in range(40)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert set(got) == {(0, "verified"), (1, "mismatch")}
