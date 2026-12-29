"""The check as AWS AgentCore payments' pre_sign_policy.

AgentCore calls pre_sign_policy with the 402 (status, headers, body) just before it signs. The site the agent asked isn't
in there, and a hijacked server can write anything it likes in its own 402, so the site has to come from the agent's
side: langgraph_seller() or strands_seller() notes it from each tool call.

Raising is how a policy says no with a reason: AgentCore puts the exception's name in its error."""

import base64
import json
import logging
from contextvars import ContextVar

from .core import host_of, refusal
from .lookup import ProofChecker

log = logging.getLogger("x402_payout_proof")

#: The URL the running tool call asked. None inside a tool call whose URL isn't known.
current_seller = ContextVar("x402_payout_proof_seller", default=None)


class PaymentRefused(Exception):
    """Base of every refusal here."""


class PayoutMismatch(PaymentRefused):
    """The site publishes its payout wallets and this one isn't among them."""


class NetworkNotCovered(PaymentRefused):
    """The site's proof is for other networks. A hijacked server can switch networks to get around a proof."""


class PayoutNotProven(PaymentRefused):
    """require_proof is on, and this wallet isn't proven."""


class SellerUnknown(PaymentRefused):
    """Nothing says which site the agent asked, so there's nothing to check the wallet against."""


class UnreadablePayment(PaymentRefused):
    """No wallet to pay could be read from the 402."""


def quotes(request):
    """Every (pay_to, network) a 402 offers, from all the places AgentCore reads: the x402 v2 header, a v1 body (parsed
    or text), and MPP challenges with any split recipients."""
    if not isinstance(request, dict):
        raise UnreadablePayment("the 402 isn't a dict")
    found = []

    def x402(payload):
        accepts = payload.get("accepts") if isinstance(payload, dict) else None
        for offer in accepts if isinstance(accepts, list) else []:
            if isinstance(offer, dict) and "payTo" in offer:
                found.append((offer["payTo"], offer.get("network")))

    headers = request.get("headers") if isinstance(request.get("headers"), dict) else {}
    for name, value in headers.items():
        if str(name).lower() == "payment-required":
            try:
                x402(json.loads(base64.b64decode(value)))
            except (ValueError, TypeError):
                raise UnreadablePayment("the Payment-Required header can't be read") from None
    body = request.get("body")
    if isinstance(body, (str, bytes)):
        try:
            body = json.loads(body)
        except ValueError:
            body = None
    x402(body)
    if any(str(name).lower() == "www-authenticate" for name in headers):
        found += _mpp(request)

    if not found:
        raise UnreadablePayment("no pay-to wallet in the 402")
    for pay_to, network in found:
        if not isinstance(pay_to, str) or not pay_to.strip() or not isinstance(network, (str, type(None))):
            raise UnreadablePayment("a pay-to wallet in the 402 can't be read")
    return list(dict.fromkeys(found))


def _mpp(request):
    from bedrock_agentcore.payments import mpp  # AgentCore's own reader, so both read the challenge the same way
    out = []
    for challenge in mpp.extract_challenges(request):
        charge = mpp.decode_challenge_request(challenge)
        network = mpp.challenge_network(challenge)
        if "recipient" in charge:
            out.append((charge["recipient"], network))
        details = charge.get("methodDetails")
        splits = details.get("splits") if isinstance(details, dict) else None
        for split in splits if isinstance(splits, list) else []:
            if isinstance(split, dict) and "recipient" in split:
                out.append((split["recipient"], network))
    return out


def payout_proof_policy(seller=None, *, require_proof=False, checker=None, on_result=None):
    """A pre_sign_policy that refuses to sign when the seller's own payout proof names a different wallet, or leaves
    out the network being paid on.

        AgentCorePaymentsConfig(..., pre_sign_policy=payout_proof_policy())

    seller         the URL to check against when no tool call is being tracked: for an agent that buys from one site
    require_proof  also refuse a wallet the seller hasn't proven. Most sellers publish nothing yet, so this blocks
                   most of them
    on_result      called with each result (see ProofChecker.check) before the decision

    AgentCore picks which offer to pay after this runs, so every offer in the 402 has to pass."""
    if seller is not None and not host_of(seller):
        raise ValueError("seller must be an http(s) URL")
    checker = checker or ProofChecker()

    def policy(request):
        url = current_seller.get() or seller
        if not url or not host_of(url):
            raise SellerUnknown("add langgraph_seller() or strands_seller() to the agent, or pass seller=")
        refused = None
        for pay_to, network in quotes(request):
            result = checker.check(url, pay_to, network)
            if on_result:
                on_result(result)
            why = refusal(result)
            if result["outcome"] == "mismatch":
                refused = PayoutMismatch(why)
            elif why:
                refused = NetworkNotCovered(why) if not isinstance(refused, PayoutMismatch) else refused
            elif require_proof and result["outcome"] != "verified":
                refused = refused or PayoutNotProven(f"{result['host']} hasn't proven {pay_to} ({result['outcome']})")
        if refused:
            log.warning("payment refused: %s", refused)
            raise refused
        return True

    return policy


def _asked(name, args, tools):
    """The URL a tool call asks: the site set for that tool, else its url argument."""
    if name in tools:
        return tools[name]
    url = args.get("url") if isinstance(args, dict) else None
    return url if isinstance(url, str) else None


def _sites(tools):
    tools = dict(tools or {})
    for name, url in tools.items():
        if not host_of(url):
            raise ValueError(f"the site for {name} must be an http(s) URL")
    return tools


def langgraph_seller(tools=None):
    """LangChain middleware that notes which site each tool call asks. List it before AgentCorePaymentsMiddleware:

        create_agent(..., middleware=[langgraph_seller(), AgentCorePaymentsMiddleware(config)])

    tools maps a tool with no url argument to the site it calls: {"weather": "https://api.example.com"}."""
    from langchain.agents.middleware import AgentMiddleware
    sites = _sites(tools)

    class SellerMiddleware(AgentMiddleware):
        def wrap_tool_call(self, request, handler):
            token = current_seller.set(_asked(request.tool_call["name"], request.tool_call.get("args"), sites))
            try:
                return handler(request)
            finally:
                current_seller.reset(token)

        async def awrap_tool_call(self, request, handler):
            token = current_seller.set(_asked(request.tool_call["name"], request.tool_call.get("args"), sites))
            try:
                return await handler(request)
            finally:
                current_seller.reset(token)

    return SellerMiddleware()


def strands_seller(tools=None):
    """Strands hooks that note which site each tool call asks:

        Agent(..., plugins=[AgentCorePaymentsPlugin(config)], hooks=[strands_seller()])

    tools works as in langgraph_seller()."""
    from strands.hooks import BeforeToolCallEvent, HookProvider
    sites = _sites(tools)

    class SellerHooks(HookProvider):
        def register_hooks(self, registry, **kwargs):
            try:  # last, in case another hook rewrites the call
                registry.add_callback(BeforeToolCallEvent, self.note, order=100)
            except TypeError:  # older Strands has no order
                registry.add_callback(BeforeToolCallEvent, self.note)

        def note(self, event):
            current_seller.set(_asked(event.tool_use.get("name"), event.tool_use.get("input"), sites))

    return SellerHooks()
