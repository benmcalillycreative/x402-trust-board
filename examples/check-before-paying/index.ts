/**
 * Check an x402 seller before your agent pays it.
 *
 *   npx tsx index.ts check <url>   free, no wallet: prints what the guard would decide
 *   npx tsx index.ts pay <url>     pays, but only if the seller passes the check
 *
 * Pay mode needs EVM_PRIVATE_KEY (a test wallet with a little USDC on Base).
 */
import { config } from "dotenv";
import { x402Client, wrapFetchWithPayment } from "@x402/fetch";
import { ExactEvmScheme } from "@x402/evm/exact/client";
import { privateKeyToAccount } from "viem/accounts";
import {
  withTrustGuard,
  limitPayments,
  reusePaymentOnRetry,
  checkFree,
  type CheckResult,
} from "x402-trust-guard";

config();

const [command, url] = process.argv.slice(2);
if (!url || (command !== "check" && command !== "pay")) {
  console.error("usage: npx tsx index.ts check|pay <url>");
  process.exit(1);
}

/** Ask the seller for its price without paying, and return the address it wants paid. */
async function quotedPayTo(target: string): Promise<string | undefined> {
  const res = await fetch(target);
  if (res.status !== 402) return undefined;
  const header = res.headers.get("payment-required"); // x402 v2
  const terms = header
    ? JSON.parse(Buffer.from(header, "base64").toString())
    : await res.json().catch(() => ({})); // x402 v1 puts the terms in the body
  return terms?.accepts?.[0]?.payTo;
}

async function check(): Promise<void> {
  const payTo = await quotedPayTo(url).catch(() => undefined);
  const r = await checkFree(url, payTo);
  console.log(`${r.verdict.toUpperCase()}  ${r.url}`);
  for (const reason of r.reasons) console.log(`  - ${reason}`);
  if (r.pay_to) console.log(`  pays ${r.pay_to.address}`);
  console.log(`  board: ${r.board}`);
}

async function pay(): Promise<void> {
  const key = process.env.EVM_PRIVATE_KEY as `0x${string}` | undefined;
  if (!key) throw new Error("pay mode needs EVM_PRIVATE_KEY");

  const client = new x402Client();
  client.setSpendControls({ maxAmountPerPayment: "$0.10" }); // cap each payment
  client.register("eip155:*", new ExactEvmScheme(privateKeyToAccount(key)));

  // Before signing, ask Settle Watch about the seller and the address it wants paid.
  // "avoid" (switched or burn wallet, an address the seller's own proof doesn't list) throws.
  let blocked: CheckResult | undefined;
  withTrustGuard(client, {
    mode: "free", // "paid" asks the check API instead: $0.01, at most once a day per endpoint
    onCaution: "allow",
    onResult: r => {
      console.log(`check: ${r.verdict} ${r.url}`);
      if (r.verdict === "avoid") blocked = r as CheckResult;
    },
  });
  reusePaymentOnRetry(client); // a timed-out retry resends the same payment, never a second one
  const limit = limitPayments(client, { perTurn: 1 }); // one purchase per agent turn

  const payFetch = wrapFetchWithPayment(fetch, client);
  try {
    const res = await limit.turn(() => payFetch(url));
    console.log(res.status, (await res.text()).slice(0, 500));
  } catch (e) {
    if (blocked) {
      console.error(`Not paid: ${blocked.reasons.join(" ")}`);
      process.exit(2);
    }
    throw e;
  }
}

(command === "check" ? check() : pay()).catch(e => {
  console.error(e?.message ?? e);
  process.exit(1);
});
