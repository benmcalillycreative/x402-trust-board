# x402-payout-proof

Checks that the wallet in a `402` belongs to the site your agent asked, before the agent pays.

If someone breaks into a seller's server, they can swap the wallet in the `402` for their own. The payment goes through and
can't be undone. Sellers can publish their real wallet in DNS, where a server break-in doesn't reach. This package
reads that record and compares.

It has no dependencies, and an ordinary check sends one DNS question per site, kept until the record expires.

## With AWS AgentCore payments

LangGraph:

```python
from bedrock_agentcore.payments.integrations.langgraph import AgentCorePaymentsConfig, AgentCorePaymentsMiddleware
from langchain.agents import create_agent
from x402_payout_proof.agentcore import langgraph_seller, payout_proof_policy

config = AgentCorePaymentsConfig(
    payment_manager_arn="arn:aws:...",
    pre_sign_policy=payout_proof_policy(),
)
agent = create_agent(model, tools=[], middleware=[langgraph_seller(), AgentCorePaymentsMiddleware(config)])
```

Strands:

```python
from bedrock_agentcore.payments.integrations.strands import AgentCorePaymentsConfig, AgentCorePaymentsPlugin
from strands import Agent
from x402_payout_proof.agentcore import payout_proof_policy, strands_seller

config = AgentCorePaymentsConfig(payment_manager_arn="arn:aws:...", pre_sign_policy=payout_proof_policy())
agent = Agent(model=model, plugins=[AgentCorePaymentsPlugin(config)], hooks=[strands_seller()])
```

Both parts are needed. AgentCore hands `pre_sign_policy` the `402` but not the URL the agent asked, and a hijacked server
can name any site it likes in its own `402`. `langgraph_seller()` and `strands_seller()` note the URL from the tool call
instead. In LangGraph, list it before the payments middleware. Without it, every payment is refused with `SellerUnknown`.

If a tool has no `url` argument, say which site it calls: `langgraph_seller({"weather": "https://api.example.com"})`. If
the agent buys from one site only, `payout_proof_policy("https://api.example.com")` is enough by itself.

## What it refuses

| AgentCore's error names | Why |
|---|---|
| `PayoutMismatch` | The site publishes its wallets and this one isn't among them |
| `NetworkNotCovered` | The site has a proof, but not for the network being paid on |
| `SellerUnknown` | Nothing says which site the agent asked |
| `UnreadablePayment` | No wallet could be read from the `402` |
| `PayoutNotProven` | Only with `require_proof=True`: the wallet isn't proven |

Each refusal is also logged as a warning under `x402_payout_proof`, with the site and the wallet. In Strands, AgentCore
reports the error when the agent's next tool call starts, so the log is the quicker place to look.

Everything else is allowed. Most sellers publish nothing yet, so "no proof" is normal and says nothing bad about them. A
DNS failure doesn't stop a payment either. Pass `on_result=print` to see each answer.

## Without AWS

```python
from x402_payout_proof import ProofChecker, refusal

checker = ProofChecker()  # keep one: it remembers each site's records
result = checker.check("https://api.example.com/data", pay_to, "eip155:8453")
why = refusal(result)
if why:
    ...  # don't pay, and why says so in a sentence
```

`refusal()` stops two things: a wallet that isn't in the seller's proof, and a payment on a network the proof leaves out.
For your own rules, `result["outcome"]` is one of `verified`, `mismatch`, `forwarded`, `absent` (no proof), `malformed`
or `unchecked` (the lookup failed). `result` is a plain dict, so it can go straight into an audit log.

`url` must be the one your code asked, never one from the `402`.

## Limits

- It keeps no history, so it can't tell a wallet added to DNS yesterday from one that's been there a year. The free
  [Settle Watch check](https://api.settlewatch.com) does, and holds new wallets for 72 hours.
- AgentCore's own request tool follows redirects and doesn't say where it ended up. The check is against the site first asked.
- Signatures from ordinary Ethereum-style wallets are checked. One from a contract wallet, or on another kind of chain,
  reads `unverifiable`, which changes nothing else.
- A split payment's extra recipients (MPP) are checked too, so a seller who splits payments has to list them.

The rules are the [payout proof draft](https://github.com/x402-foundation/x402/pull/4524). This package passes all 41 of its
[shared cases](https://github.com/benmcalillycreative/x402-trust-board/blob/main/docs/payout-proof-vectors.json).

MIT. Made by [Settle Watch](https://settlewatch.com).
