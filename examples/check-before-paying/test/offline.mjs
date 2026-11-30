// Offline stand-in for settlewatch.com, Cloudflare DNS and a fake seller, so `npm test` needs no network or money.
// /good asks the address the seller proved; /hijacked asks a different one.
const GOOD = "0x" + "a1".repeat(20), BAD = "0x" + "dd".repeat(20);
const USDC = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913";
const SELLER = { host: "seller.example", name: "Seller", grade: "A", generated_at: new Date().toISOString(),
  payout: { verified: true, proofs: [{ address: GOOD, level: "dns_signed" }] },
  endpoints: [{ resource: "https://seller.example/good", grade: "A", score: 95, listed_pay_to: GOOD, flags: [] },
              { resource: "https://seller.example/hijacked", grade: "A", score: 95, listed_pay_to: GOOD, flags: [] }] };
const j = (b, s = 200, h = {}) => new Response(JSON.stringify(b), { status: s, headers: { "content-type": "application/json", ...h } });
globalThis.fetch = async (input, init = {}) => {
  const req = input instanceof Request ? input : new Request(input, init);
  const u = new URL(req.url);
  if (u.host === "settlewatch.com") return u.pathname === "/seller/seller.example.json" ? j(SELLER) : j({}, 404);
  if (u.host === "cloudflare-dns.com") return j({ Status: 0, Answer: [{ type: 16, TTL: 300, data: `"v=x402payto1; a=${GOOD}"` }] });
  if (u.host === "seller.example") {
    if (req.headers.get("payment-signature") || req.headers.get("x-payment")) return j({ data: "paid content" });
    const payTo = u.pathname === "/hijacked" ? BAD : GOOD;
    const pr = { x402Version: 2, resource: { url: req.url }, accepts: [{ scheme: "exact", network: "eip155:8453", amount: "1000",
      asset: USDC, payTo, maxTimeoutSeconds: 60, extra: { name: "USD Coin", version: "2" } }] };
    return j({}, 402, { "payment-required": Buffer.from(JSON.stringify(pr)).toString("base64") });
  }
  throw new Error("unexpected fetch " + req.url);
};
