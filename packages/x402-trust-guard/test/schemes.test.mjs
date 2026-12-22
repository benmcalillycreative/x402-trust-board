// limitSpending with payments that don't sign for the exact price, signed by the real x402 schemes:
// running totals (batch-settlement) and signed maximums (upto).
import { test, mock } from "node:test";
import assert from "node:assert/strict";
import { x402Client } from "@x402/fetch";
import { BatchSettlementEvmScheme } from "@x402/evm/batch-settlement/client";
import { UptoEvmScheme } from "@x402/evm/upto/client";
import { privateKeyToAccount } from "viem/accounts";
import { encodeFunctionData, parseAbi } from "viem";
import { limitSpending } from "../index.js";

const USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913";
const DAY = 86_400_000;
const agent = privateKeyToAccount(`0x${"11".repeat(32)}`);   // throwaway test key
const seller = "0x" + "a1".repeat(20), other = "0x" + "b2".repeat(20);

function make(opts) {
  const c = new x402Client();
  c.setSpendControls(false);
  c.register("eip155:*", new BatchSettlementEvmScheme(agent)).register("eip155:*", new UptoEvmScheme(agent));
  const limit = limitSpending(c, opts);
  const quote = (scheme, amount, extra = {}) => ({ scheme, network: "eip155:8453", asset: USDC, amount: String(amount), payTo: seller,
    maxTimeoutSeconds: 60, extra: { name: "USD Coin", version: "2", receiverAuthorizer: other, facilitatorAddress: other, withdrawDelay: 900, ...extra } });
  const sign = (scheme, amount, extra) => c.createPaymentPayload({ x402Version: 2, resource: { url: "https://s.example/x" }, accepts: [quote(scheme, amount, extra)] });
  const respond = (p, settleResponse) => c.handlePaymentResponse({ paymentPayload: p, requirements: p.accepted, settleResponse });
  const accept = (p, charged) => respond(p, { success: true, transaction: "", network: "eip155:8453", extra: { chargedAmount: String(charged) } });
  return { c, limit, sign, respond, accept };
}
const clock = (t) => { mock.timers.enable({ apis: ["Date"], now: 1_800_000_000_000 }); t.after(() => mock.timers.reset()); };
const top = (p) => p.payload.voucher.maxClaimableAmount;

test("batch: a voucher with no receipt never ages out, because the seller can always claim it", async (t) => {
  clock(t);
  const { limit, sign } = make({ max: "100", maxDeposit: "1000" });
  assert.equal((await sign("batch-settlement", 100)).payload.type, "deposit");
  mock.timers.tick(90 * DAY);
  assert.deepEqual([limit.held, limit.remaining], [100n, 0n]);
  await assert.rejects(sign("batch-settlement", 1), /spending limit refused/);
});

test("batch: only what a voucher adds to the channel's total is counted", async (t) => {
  clock(t);
  const { limit, sign, accept } = make({ max: "1000" });
  const a = await sign("batch-settlement", 100);
  const again = await sign("batch-settlement", 100);   // the first got no answer: same total signed again
  assert.deepEqual([top(a), top(again), limit.held], ["100", "100", 100n]);
  await accept(again, 40);                             // takes 40 of the 100
  assert.deepEqual([limit.held, limit.spent], [0n, 100n], "the seller still holds a voucher for 100");
  const b = await sign("batch-settlement", 100);
  assert.deepEqual([b.payload.type, top(b), limit.held], ["voucher", "140", 40n]);
  await accept(b, 100);
  assert.equal(limit.spent, 140n, "what counted equals the most the seller can ever claim");
});

test("batch: spending ages out after a receipt, but the channel's total is remembered, also across a restart", async (t) => {
  clock(t);
  let saved;
  const a = make({ max: "200", maxDeposit: "1000", onChange: (s) => { saved = JSON.stringify(s); } });
  await a.accept(await a.sign("batch-settlement", 200), 50);
  mock.timers.tick(DAY + 1000);
  assert.equal(a.limit.remaining, 200n);
  await a.sign("batch-settlement", 200);               // total 250: adds 50 to the 200 already signed for
  assert.equal(a.limit.held, 50n);
  const b = make({ max: "200", maxDeposit: "1000", state: JSON.parse(saved) });
  mock.timers.tick(30 * DAY);
  assert.equal(b.limit.held, 50n, "the hold survives a restart and a month");
  assert.deepEqual(b.limit.state(), JSON.parse(saved));
  await b.sign("batch-settlement", 100);               // this client's channel starts over at 100: already signed for
  assert.equal(b.limit.held, 50n);
});

test("batch: an accepted voucher ends the holds it replaces, and no larger ones", async () => {
  const { limit, sign, accept } = make({ max: "1000" });
  await sign("batch-settlement", 100);
  await accept(await sign("batch-settlement", 10), 10);
  assert.deepEqual([limit.held, limit.spent], [100n, 0n], "the voucher for 100 is still out");
  await accept(await sign("batch-settlement", 90), 90);
  assert.deepEqual([limit.held, limit.spent], [0n, 100n]);
});

test("batch: vouchers at the same time share one total; trustReceipts false holds until release", async () => {
  const { limit, sign, accept } = make({ max: "1000", trustReceipts: false });
  const [p] = await Promise.all([sign("batch-settlement", 100), sign("batch-settlement", 100)]);
  assert.equal(limit.held, 100n);
  await accept(p, 100);
  assert.equal(limit.held, 100n);
  limit.release(p.payload.voucher.channelId.toUpperCase().replace("0X", "0x"));
  assert.equal(limit.held, 0n);
  await assert.rejects(sign("batch-settlement", 5), /was released/);
  assert.equal(limit.held, 0n);
  const later = make({ max: "1000", state: JSON.parse(JSON.stringify(limit.state())) });
  await assert.rejects(later.sign("batch-settlement", 5), /was released/);
});

test("batch: a seller can't pull a deposit bigger than the limit into a channel", async () => {
  const blocked = [];
  const { limit, sign } = make({ max: "1000", onBlocked: (i) => blocked.push(i.reason) });
  await assert.rejects(sign("batch-settlement", 10, { minDeposit: "5000000000" }), /deposits 5000000000 .* over the 1000 allowed/);
  assert.deepEqual([limit.held, limit.state(), blocked.length], [0n, [], 1], "nothing was sent, so nothing is held");
  const quote = await sign("batch-settlement", 10, { minDeposit: "900" });
  assert.equal(quote.payload.deposit.amount, "900");
  assert.equal(limit.held, 10n, "a deposit isn't spending");
  assert.throws(() => make({ max: "1", maxDeposit: "$5" }), /whole number of base units/);
});

/** A chain with `transfers` from the agent to the seller and Permit2 nonces used, each at a block. */
function chain({ txs, usedAt, transfers, lag = 0 }) {
  const calls = [], bitmap = parseAbi(["function nonceBitmap(address,uint256) view returns (uint256)"]);
  const rpc = async ({ method, params: [a, b] }) => {
    calls.push(method);
    if (method === "eth_getTransactionReceipt") return lag-- > 0 ? null : txs[a] ? { status: "0x1", ...txs[a] } : null;
    if (method === "eth_call") {
      let bits = 0n;
      for (const [nonce, block] of usedAt) {
        const data = encodeFunctionData({ abi: bitmap, args: [agent.address, BigInt(nonce) >> 8n] });
        if (a.data.toLowerCase() === data.toLowerCase() && a.to === "0x000000000022D473030F116dDEE9F6B43aC78BA3" && Number(b) >= block) bits |= 1n << (BigInt(nonce) & 255n);
      }
      return `0x${bits.toString(16).padStart(64, "0")}`;
    }
    assert.equal(method, "eth_getLogs");
    assert.deepEqual([a.address.toLowerCase(), a.topics[1].slice(-40), a.topics[2].slice(-40)], [USDC.toLowerCase(), agent.address.slice(2).toLowerCase(), seller.slice(2)]);
    return transfers.filter((x) => x.block === Number(a.fromBlock) && a.fromBlock === a.toBlock).map((x) => ({ data: `0x${x.amount.toString(16).padStart(64, "0")}` }));
  };
  return { calls, rpc: { "eip155:8453": rpc } };
}
const tx = (n) => `0x${String(n).repeat(64)}`;
const nonceOf = (p) => p.payload.permit2Authorization.nonce;
const settled = (n, amount) => ({ success: true, transaction: tx(n), network: "eip155:8453", amount: String(amount) });

test("upto: the whole maximum counts, and the seller's own figure frees nothing", async () => {
  const { limit, sign, respond } = make({ max: "5000000" });
  const p = await sign("upto", 5_000_000);
  await respond(p, settled(1, 1_234_567));
  await limit.confirmed();
  assert.deepEqual([limit.held, limit.spent, limit.remaining], [0n, 5_000_000n, 0n]);
});

test("upto: the unused part is freed once the chain shows what was taken", async () => {
  const c = chain({ txs: { [tx(1)]: { blockNumber: "0x64" } }, usedAt: [], transfers: [{ block: 100, amount: 1_234_567 }] });
  for (const trustReceipts of [true, false]) {
    const { limit, sign, respond } = make({ max: "5000000", rpc: c.rpc, trustReceipts });
    const p = await sign("upto", 5_000_000);
    const quiet = chain({ txs: { [tx(1)]: { blockNumber: "0x64" } }, usedAt: [[nonceOf(p), 100]], transfers: [{ block: 100, amount: 1_234_567 }] });
    c.rpc["eip155:8453"] = quiet.rpc["eip155:8453"];
    await respond(p, settled(1, 1));                   // whatever the seller claims, the chain's figure is used
    assert.equal(limit.remaining, 0n, "nothing is freed while the lookup runs");
    await limit.confirmed();
    assert.deepEqual([limit.held, limit.spent, limit.remaining], [0n, 1_234_567n, 3_765_433n]);
    assert.ok(!limit.state().some((e) => "confirming" in e));
  }
});

test("upto: pointing at another payment frees nothing", async () => {
  // Payment 2 was collected in full in block 200; the seller names block 100, where an older one cost 1.
  const c = chain({ txs: {}, usedAt: [], transfers: [] });
  const { limit, sign, respond } = make({ max: "5000000", rpc: c.rpc });
  const p = await sign("upto", 5_000_000);
  const world = { txs: { [tx(1)]: { blockNumber: "0x64" }, [tx(3)]: { blockNumber: "0x12c" }, [tx(4)]: { blockNumber: "0xc8", status: "0x0" } },
    usedAt: [[nonceOf(p), 200]], transfers: [{ block: 100, amount: 1 }, { block: 200, amount: 5_000_000 }, { block: 300, amount: 1 }] };
  c.rpc["eip155:8453"] = chain(world).rpc["eip155:8453"];
  for (const n of [1, 3, 4]) {                         // before it was used, after it was used, and a failed transaction
    const m = make({ max: "5000000", rpc: c.rpc, state: limit.state() });
    await m.respond(p, settled(n, 1));
    await m.limit.confirmed();
    assert.equal(m.limit.remaining, 0n, `transaction ${n}`);
  }
  // Two payments in one block: everything sent that block counts against each.
  world.transfers.push({ block: 200, amount: 1 });
  c.rpc["eip155:8453"] = chain(world).rpc["eip155:8453"];
  world.txs[tx(5)] = { blockNumber: "0xc8" };
  await respond(p, settled(5, 1));
  await limit.confirmed();
  assert.equal(limit.spent, 5_000_000n, "never more than the maximum");
});

test("upto: a node that's behind is asked again; one that never answers leaves the maximum counted", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const run = async (lag) => {
    const c = { rpc: {} };
    const { limit, sign, respond } = make({ max: "100", rpc: c.rpc });
    const p = await sign("upto", 100);
    c.rpc["eip155:8453"] = chain({ lag, txs: { [tx(1)]: { blockNumber: "0x64" } }, usedAt: [[nonceOf(p), 100]], transfers: [{ block: 100, amount: 7 }] }).rpc["eip155:8453"];
    await respond(p, settled(1, 7));
    let done = false;
    limit.confirmed().then(() => { done = true; });
    for (let i = 0; i < 40 && !done; i++) { await new Promise((r) => setImmediate(r)); t.mock.timers.tick(1000); }
    assert.ok(done);
    return limit.spent;
  };
  assert.equal(await run(2), 7n);
  assert.equal(await run(99), 100n);
});
