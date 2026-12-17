#!/usr/bin/env node
// Pay one x402 URL from a small agent wallet, checked by x402-trust-guard before anything is signed.
// Made for an agent (like an OpenClaw agent) that runs shell commands: one command, one JSON answer.
//
//   node agent-pay.mjs --new-key           make the wallet (once); prints only its address
//   node agent-pay.mjs --address           print the wallet's address (to fund it)
//   node agent-pay.mjs <url> [--max 0.10] [--method POST --body '{"q":"..."}']
//
// The private key lives in X402_KEY_FILE (default ~/.x402/agent.key), readable only by this user, and is
// never printed. Pays only USDC on Base, at most --max dollars (default 0.10), one payment per run, and only
// when Settle Watch's check says the seller and its payout address look right: an "avoid", a "caution" or a
// seller the board has never seen all refuse. Keep the balance small: it's the real limit.
//
// Setup: npm install x402-trust-guard @x402/fetch @x402/evm viem

import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { wrapFetchWithPayment, x402Client } from "@x402/fetch";
import { ExactEvmScheme } from "@x402/evm/exact/client";
import { generatePrivateKey, privateKeyToAccount } from "viem/accounts";
import { withTrustGuard, limitPayments, reusePaymentOnRetry, blockedBy } from "x402-trust-guard";

const BASE = "eip155:8453";
const USDC = "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913";
const KEY_FILE = process.env.X402_KEY_FILE || path.join(os.homedir(), ".x402", "agent.key");
const BODY_LIMIT = 20000;

const out = (obj, code = 0) => { process.stdout.write(JSON.stringify(obj, null, 2) + "\n"); process.exit(code); };

function args(argv) {
  const a = { _: [] };
  for (let i = 0; i < argv.length; i++) {
    const k = argv[i];
    if (k.startsWith("--")) {
      const name = k.slice(2);
      const next = argv[i + 1];
      if (next === undefined || next.startsWith("--")) a[name] = true; else { a[name] = next; i++; }
    } else a._.push(k);
  }
  return a;
}

function readKey() {
  let key;
  try { key = fs.readFileSync(KEY_FILE, "utf8").trim(); } catch { return null; }
  if (!/^0x[0-9a-fA-F]{64}$/.test(key)) out({ ok: false, error: `The key file ${KEY_FILE} isn't a 0x private key.` }, 1);
  const mode = fs.statSync(KEY_FILE).mode & 0o077;
  if (mode) out({ ok: false, error: `The key file ${KEY_FILE} can be read by other users. Run: chmod 600 ${KEY_FILE}` }, 1);
  return key;
}

const a = args(process.argv.slice(2));

if (a["new-key"]) {
  if (fs.existsSync(KEY_FILE)) out({ ok: false, error: `A wallet already exists at ${KEY_FILE}. Not replacing it.` }, 1);
  fs.mkdirSync(path.dirname(KEY_FILE), { recursive: true, mode: 0o700 });
  const key = generatePrivateKey();
  fs.writeFileSync(KEY_FILE, key + "\n", { mode: 0o600, flag: "wx" });
  out({ ok: true, address: privateKeyToAccount(key).address, key_file: KEY_FILE,
    next: "Send a small amount of USDC on Base to this address. No ETH is needed." });
}

const key = readKey();
if (!key) out({ ok: false, error: `No wallet yet. Run: node agent-pay.mjs --new-key` }, 1);
const account = privateKeyToAccount(key);
if (a.address) out({ ok: true, address: account.address, network: BASE, asset: "USDC" });

const url = a._[0];
if (!url || !/^https:\/\//.test(url)) out({ ok: false, error: "Give an https:// URL to pay." }, 1);
const max = Number(a.max ?? 0.10);
if (!(max > 0 && max <= 5)) out({ ok: false, error: "--max must be between 0 and 5 dollars." }, 1);

const client = new x402Client().register("eip155:*", new ExactEvmScheme(account));
let refused = null;
// Only USDC on Base, and never more than --max: checked before the trust check, so nothing bigger is even asked about.
client.onBeforePaymentCreation(async ({ selectedRequirements: r }) => {
  if (r?.network !== BASE || String(r?.asset || "").toLowerCase() !== USDC) {
    refused = `Asked for ${r?.asset} on ${r?.network}; this wallet only pays USDC on Base.`;
    return { abort: true, reason: refused };
  }
  const usd = Number(r.amount) / 1e6;
  if (!(usd <= max)) {
    refused = `Asked for $${usd}; the limit for this payment is $${max}.`;
    return { abort: true, reason: refused };
  }
});
let seen = null;
withTrustGuard(client, { mode: "free", onCaution: "block", onUnknown: "block", onError: "block",
  onResult: (r) => { seen = r; } });
reusePaymentOnRetry(client);
limitPayments(client, { perTurn: 1 });

const pay = wrapFetchWithPayment(fetch, client);
try {
  const init = { method: String(a.method || "GET").toUpperCase() };
  if (a.body) { init.body = String(a.body); init.headers = { "content-type": "application/json" }; }
  const res = await pay(url, init);
  const text = await res.text();
  const receipt = res.headers.get("payment-response") || res.headers.get("x-payment-response");
  out({ ok: res.ok, status: res.status, paid: Boolean(receipt), check: seen && { verdict: seen.verdict, reasons: seen.reasons },
    body: text.length > BODY_LIMIT ? text.slice(0, BODY_LIMIT) + "\n[cut]" : text }, res.ok ? 0 : 2);
} catch (e) {
  const blocked = blockedBy(e);
  if (blocked) out({ ok: false, paid: false, blocked: true, verdict: blocked.verdict, reasons: blocked.reasons }, 3);
  if (refused) out({ ok: false, paid: false, blocked: true, reasons: [refused] }, 3);
  out({ ok: false, paid: false, error: String(e?.message || e) }, 1);
}
