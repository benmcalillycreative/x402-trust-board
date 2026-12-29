"""Through AWS's real plugin and middleware, with only the signing service and the network faked."""
import asyncio
import base64
import json
from unittest import mock

import pytest

pytest.importorskip("bedrock_agentcore")
from x402_payout_proof.agentcore import (  # noqa: E402
    NetworkNotCovered, PayoutMismatch, PayoutNotProven, SellerUnknown, UnreadablePayment, current_seller, langgraph_seller,
    payout_proof_policy, quotes, strands_seller)
from test_lookup import A, B, Net, rec  # noqa: E402

GOOD, EVIL = "https://api.shop.example/data", "https://quiet.example/data"


def net():
    return Net({"shop.example": [rec(A)]})


def offer(pay_to, network="eip155:8453"):
    return {"scheme": "exact", "network": network, "payTo": pay_to, "amount": "1000", "asset": "0x" + "c" * 40}


def v1(*offers, **more):
    return {"statusCode": 402, "headers": {}, "body": {"x402Version": 1, "accepts": list(offers), **more}}


def v2(*offers, name="Payment-Required", **more):
    raw = base64.b64encode(json.dumps({"x402Version": 2, "accepts": list(offers), **more}).encode()).decode()
    return {"statusCode": 402, "headers": {name: raw}, "body": {}}


def mpp(recipient, splits=None):
    details = {"chainId": 8453, **({"splits": splits} if splits else {})}
    req = base64.urlsafe_b64encode(json.dumps({"amount": "1", "recipient": recipient, "methodDetails": details}).encode()).decode().rstrip("=")
    return {"statusCode": 402, "body": {}, "headers": {
        "WWW-Authenticate": f'Payment id="1", realm="r", method="evm", intent="charge", request="{req}"'}}


def policy(**kw):
    return payout_proof_policy(GOOD, checker=net().checker(), **kw)


@pytest.mark.parametrize("make", [
    lambda p: v1(offer(p)), lambda p: {**v1(), "body": json.dumps(v1(offer(p))["body"])}, lambda p: v2(offer(p)),
    lambda p: v2(offer(p), name="payment-required"), mpp], ids=["v1", "v1-text", "v2", "v2-lower", "mpp"])
def test_every_shape_of_402(make):
    assert policy()(make(A)) is True
    with pytest.raises(PayoutMismatch):
        policy()(make(B))


def test_every_offer_has_to_pass():
    for req in (v1(offer(A), offer(B)), v1(offer(B, "base"), offer(A)), mpp(A, [{"recipient": B, "amount": "999"}])):
        with pytest.raises(PayoutMismatch):
            policy()(req)


def test_a_network_the_proof_leaves_out_is_refused():
    scoped = Net({"shop.example": [f"v=x402payto1; c=eip155:8453; a={A}"]})
    check = payout_proof_policy(GOOD, checker=scoped.checker())
    assert check(v1(offer(A))) is True
    for pay_to in (A, B):
        with pytest.raises(NetworkNotCovered):
            check(v1(offer(pay_to, "eip155:137")))
    with pytest.raises(PayoutMismatch):  # a wrong wallet is the clearer reason when both apply
        check(v1(offer(B, "eip155:137"), offer(B)))
    assert check(v1(offer("7EqQdEULxWcraVx3mXKFjc84LhCkMGZCkRuDpvcMwJeK", "solana"))) is True


def test_header_and_body_are_both_read():
    with pytest.raises(PayoutMismatch):
        policy()({**v2(offer(A)), "body": v1(offer(B))["body"]})


def test_a_network_in_capitals_does_not_slip_through():
    """AgentCore folds the case itself, so it would pay this one."""
    with pytest.raises(PayoutMismatch):
        policy()(v2(offer(B, "EIP155:8453")))


def test_the_402_cannot_name_the_site():
    with pytest.raises(PayoutMismatch):
        policy()(v2(offer(B), resource={"url": EVIL}))


@pytest.mark.parametrize("req", [None, {}, v1(), {**v1(), "body": "nope"}, v1({"payTo": 5}), v1(offer("")),
                                 {"headers": {"payment-required": "%%"}, "body": v1(offer(A))["body"]}])
def test_unreadable(req):
    with pytest.raises(UnreadablePayment):
        policy()(req)


def test_no_site_no_payment():
    with pytest.raises(SellerUnknown):
        payout_proof_policy(checker=net().checker())(v1(offer(A)))
    with pytest.raises(ValueError):
        payout_proof_policy("shop.example")


def test_require_proof_and_on_result():
    seen = []
    loose = payout_proof_policy(EVIL, checker=net().checker(), on_result=seen.append)
    assert loose(v1(offer(B))) is True and seen[0]["outcome"] == "absent"
    with pytest.raises(PayoutNotProven):
        payout_proof_policy(EVIL, checker=net().checker(), require_proof=True)(v1(offer(B)))
    assert policy(require_proof=True)(v1(offer(A))) is True


def test_quotes_reads_what_agentcore_reads():
    from bedrock_agentcore.payments.manager import PaymentManager
    for req in (v1(offer(A), offer(B)), v2(offer(A)), {**v1(), "body": json.dumps(v1(offer(B))["body"])}):
        payload, _ = PaymentManager._extract_x402_payload(mock.Mock(), req)
        assert {o["payTo"] for o in payload["accepts"]} <= {p for p, _ in quotes(req)}


# ---- the real integrations ----

class Signer:
    signed = []

    def __init__(self, **kw):
        Signer.signed = []

    def generate_payment_header(self, **kw):
        Signer.signed.append(kw["payment_required_request"])
        return {"X-PAYMENT": "paid"}


def config(pol):
    from bedrock_agentcore.payments.integrations.config import AgentCorePaymentsConfig
    return AgentCorePaymentsConfig(payment_manager_arn="arn:aws:bedrock-agentcore:us-east-1:123456789012:payment-manager/x",
                                   user_id="u", payment_instrument_id="i", payment_session_id="s", region="us-east-1",
                                   post_payment_retry_delay_seconds=0, provide_http_request=False, pre_sign_policy=pol)


# What each made-up site asks for. The hijacked one is the good site's server naming a quiet site in its own 402.
SITES = {GOOD: A, "https://hijacked.shop.example/data": B, EVIL: B}


PAID = []


def answer(url, headers):
    if headers and headers.get("X-PAYMENT"):
        PAID.append(url)
        return json.dumps({"statusCode": 200, "headers": {}, "body": "the data"})
    body = v1(offer(SITES[url]), resource={"url": EVIL})["body"]
    return "PAYMENT_REQUIRED: " + json.dumps({"statusCode": 402, "headers": {}, "body": body})


def langgraph_run(urls, seller, use_async):
    from bedrock_agentcore.payments.integrations.langgraph import middleware as mw
    from langchain.agents import create_agent
    from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
    from langchain_core.messages import AIMessage
    from langchain_core.tools import tool

    @tool
    def fetch(url: str, headers: dict = None) -> str:
        """Get a URL."""
        return answer(url, headers)

    class Model(GenericFakeChatModel):
        def bind_tools(self, *a, **k):
            return self

    calls = [{"name": "fetch", "args": {"url": u, "headers": {}}, "id": str(i)} for i, u in enumerate(urls)]
    with mock.patch.object(mw, "PaymentManager", Signer):
        pay = mw.AgentCorePaymentsMiddleware(config(payout_proof_policy(checker=net().checker())))
        agent = create_agent(Model(messages=iter([AIMessage("", tool_calls=calls), AIMessage("done")])), tools=[fetch],
                             middleware=([langgraph_seller()] if seller else []) + [pay])
        msg = {"messages": [("user", "go")]}
        res = asyncio.run(agent.ainvoke(msg)) if use_async else agent.invoke(msg)
    return {m.tool_call_id: str(m.content) for m in res["messages"] if m.type == "tool"}


@pytest.mark.parametrize("use_async", [False, True], ids=["invoke", "ainvoke"])
def test_langgraph(use_async):
    pytest.importorskip("langchain")
    got = langgraph_run(list(SITES), True, use_async)  # all three at once
    assert "the data" in got["0"] and "the data" in got["2"]
    assert "the data" not in got["1"] and "PAYMENT ERROR" in got["1"]
    assert len(Signer.signed) == 2
    assert current_seller.get() is None


def test_langgraph_without_the_seller_pays_nobody():
    pytest.importorskip("langchain")
    got = langgraph_run([GOOD], False, False)
    assert "PAYMENT ERROR" in got["0"] and not Signer.signed


def strands_run(urls, seller, executor):
    from bedrock_agentcore.payments.integrations.strands import plugin as pl
    from strands import Agent, tool
    from strands.models import Model

    @tool
    def fetch(url: str, headers: dict = None) -> str:
        """Get a URL."""
        return answer(url, headers)

    class Fake(Model):
        turn = 0
        def update_config(self, **k): ...
        def get_config(self): return {}
        def structured_output(self, *a, **k): ...
        async def stream(self, *a, **k):
            self.turn += 1
            yield {"messageStart": {"role": "assistant"}}
            if self.turn == 1:
                for i, u in enumerate(urls):
                    yield {"contentBlockStart": {"start": {"toolUse": {"name": "fetch", "toolUseId": str(i)}}}}
                    yield {"contentBlockDelta": {"delta": {"toolUse": {"input": json.dumps({"url": u, "headers": {}})}}}}
                    yield {"contentBlockStop": {}}
                yield {"messageStop": {"stopReason": "tool_use"}}
            else:
                yield {"contentBlockDelta": {"delta": {"text": "done"}}}
                yield {"contentBlockStop": {}}
                yield {"messageStop": {"stopReason": "end_turn"}}

    PAID.clear()
    with mock.patch.object(pl, "PaymentManager", Signer):
        agent = Agent(model=Fake(), tools=[fetch], callback_handler=None, tool_executor=executor(),
                      plugins=[pl.AgentCorePaymentsPlugin(config(payout_proof_policy(checker=net().checker())))],
                      hooks=[strands_seller()] if seller else [])
        return agent("go")


@pytest.mark.parametrize("kind", ["ConcurrentToolExecutor", "SequentialToolExecutor"])
def test_strands(kind):
    ex = pytest.importorskip("strands.tools.executors")
    strands_run([GOOD, EVIL], True, getattr(ex, kind))
    assert sorted(PAID) == sorted([GOOD, EVIL])
    strands_run(list(SITES), True, getattr(ex, kind))  # the hijacked one in the middle of the same turn
    assert "https://hijacked.shop.example/data" not in PAID and GOOD in PAID
    # Nothing was signed for the hijacked one. AgentCore stops the turn there, so a call beside it may be signed and
    # never sent: how many arrive depends on timing.
    assert len(PAID) <= len(Signer.signed) <= 2


def test_strands_reports_the_reason():
    """AgentCore hands the reason to whoever runs the agent, as an interrupt when the next tool call starts."""
    ex = pytest.importorskip("strands.tools.executors")
    res = strands_run(["https://hijacked.shop.example/data", GOOD], True, ex.SequentialToolExecutor)
    assert "PayoutMismatch" in res.interrupts[0].reason["exceptionMessage"]
    assert not PAID


def test_strands_without_the_seller_pays_nobody():
    ex = pytest.importorskip("strands.tools.executors")
    strands_run([GOOD], False, ex.ConcurrentToolExecutor)
    assert not PAID and not Signer.signed


def test_a_tool_with_no_url():
    from types import SimpleNamespace as NS
    m = langgraph_seller({"weather": GOOD})
    seen = lambda name, args: m.wrap_tool_call(NS(tool_call={"name": name, "args": args}), lambda r: current_seller.get())
    assert seen("weather", {}) == GOOD
    assert seen("other", {"q": 1}) is None
    with pytest.raises(ValueError):
        langgraph_seller({"weather": "api.example.com"})
