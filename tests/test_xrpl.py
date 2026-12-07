"""XRPL payment terms: XRP in drops, RLUSD as a 40-hex currency code with its issuer, amounts as decimals.

The shapes below are those of a live multi-chain seller's 402 (addresses replaced)."""

from x402trust import parse

PAY_TO = "rPEPPER7kfTD9w2To4CQk6UCfuHM9c6GDY"

XRP = {"scheme": "exact", "network": "xrpl:0", "asset": "XRP", "amount": "150000", "payTo": PAY_TO,
       "maxTimeoutSeconds": 300, "extra": {"sourceTag": 1, "invoiceId": "AB"}}
RLUSD = {"scheme": "exact", "network": "xrpl:0", "asset": "524C555344000000000000000000000000000000",
         "amount": "0.15", "payTo": PAY_TO, "maxTimeoutSeconds": 300,
         "extra": {"sourceTag": 1, "issuer": "rMxCKbEDwqr76QuheSUMdEGf4B9xJ8m5De", "invoiceId": "CD"}}
BASE = {"scheme": "exact", "network": "eip155:8453", "asset": "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913",
        "amount": "150000", "payTo": "0x" + "1" * 40}


def test_rlusd_is_priced_in_dollars():
    f = parse.requirement_fields(RLUSD)
    assert f["network"] == "xrpl:0" and f["usd"] == 0.15 and f["pay_to"] == PAY_TO


def test_rlusd_from_another_issuer_is_not_dollars():
    fake = {**RLUSD, "extra": {**RLUSD["extra"], "issuer": "rrrrrrrrrrrrrrrrrrrrBZbvji"}}
    assert parse.requirement_fields(fake)["usd"] is None
    assert parse.requirement_fields({**RLUSD, "network": "xrpl:1"})["usd"] is None


def test_xrp_has_no_dollar_price_without_a_rate():
    f = parse.requirement_fields(XRP)
    assert f["amount"] == "150000" and f["usd"] is None


def test_xrpl_only_seller_prefers_rlusd_over_xrp():
    assert parse.pick_requirement([XRP, RLUSD]) is RLUSD


def test_multichain_seller_still_compared_on_base_usdc_first():
    # Order among dollar stablecoins keeps the seller's own order, so a Base-first seller stays on Base.
    assert parse.pick_requirement([BASE, XRP, RLUSD]) is BASE


def test_xrpl_testnets_rank_last():
    test = {**RLUSD, "network": "xrpl:1"}
    assert parse.pick_requirement([test, XRP]) is XRP


def test_junk_rlusd_amount():
    assert parse.requirement_fields({**RLUSD, "amount": "abc"})["usd"] is None
    assert parse.requirement_fields({**RLUSD, "amount": "-1"})["usd"] is None
