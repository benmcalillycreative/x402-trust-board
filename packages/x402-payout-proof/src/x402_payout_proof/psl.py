"""The Public Suffix List (bundled in psl.json, rebuilt by psl_build.py): public suffix and registrable domain.

Same rules as worker/src/proofs.js publicSuffix(): the longest matching rule, wildcards and exceptions included,
else the last label. `private` is true when the rule is in the list's private section (hosting platforms and
the like, where customers don't run the parent's DNS)."""

import json
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def _rules():
    data = json.loads((Path(__file__).with_name("psl.json")).read_text(encoding="utf-8"))
    rules = {r: "icann" for r in data["icann"].split("\n")}
    rules.update({r: "private" for r in data["private"].split("\n")})
    return rules


def public_suffix(host):
    """(suffix, private) for a host."""
    labels = (host or "").strip().lower().rstrip(".").split(".")
    rules = _rules()
    for i in range(len(labels)):
        name = ".".join(labels[i:])
        if "!" + name in rules:
            return ".".join(labels[i + 1:]), rules["!" + name] == "private"
        if name in rules:
            return name, rules[name] == "private"
        wild = "*." + ".".join(labels[i + 1:])
        if i + 1 < len(labels) and wild in rules:
            return name, rules[wild] == "private"
    return labels[-1], False


def registrable(host):
    """The public suffix plus one label, or None for a suffix itself or a bare name."""
    h = (host or "").strip().lower().rstrip(".")
    suffix, _ = public_suffix(h)
    if not h.endswith("." + suffix):
        return None
    return h[:-(len(suffix) + 1)].split(".")[-1] + "." + suffix
