// Discovery documents for directories (x402scan reads /openapi.json first, then /.well-known/x402).
export function openapi(env, origin, price) {
  const amount = price.replace("$", "");
  const verdict = {
    type: "object",
    properties: {
      verdict: { type: "string", enum: ["ok", "caution", "avoid", "unknown"] },
      reasons: { type: "array", items: { type: "string" } },
      match: { type: ["string", "null"], enum: ["exact", "other_query", null], description: "How close the board's record is to the URL you asked about. other_query: the same path with something different after the ?. null: nothing at that path, so the answer is about the seller's other endpoints." },
      endpoint: { type: ["object", "null"] },
      seller: { type: ["object", "null"] },
      pay_to: { type: ["object", "null"] },
      data_as_of: { type: "string" },
      data_age_hours: { type: ["number", "null"] },
    },
    required: ["verdict", "reasons"],
  };
  return {
    openapi: "3.1.0",
    info: {
      title: "Settle Watch: check before you pay",
      version: "1.0.0",
      description:
        "Independent pre-payment check for x402, MPP and L402 endpoints: does it answer, do its payment terms match its " +
        "listing, and is the address it wants paid one the seller has proven is theirs.",
      "x-guidance":
        "Before paying any x402, MPP or L402 endpoint, call GET /v1/check?url=<the URL you are about to pay>&payTo=<the " +
        "address its 402 asks for>. Don't pay when verdict is 'avoid'. 'caution' means look at the reasons first.",
      contact: { url: env.BOARD_URL },
    },
    servers: [{ url: origin }],
    paths: {
      "/v1/check": {
        get: {
          operationId: "check",
          summary: "Check an endpoint before paying it",
          tags: ["Trust"],
          "x-payment-info": {
            price: { mode: "fixed", currency: "USD", amount },
            protocols: [{ x402: {} }],
          },
          parameters: [
            { name: "url", in: "query", required: true, description: "The paid URL you're about to call",
              schema: { type: "string", format: "uri" } },
            { name: "payTo", in: "query", required: false, description: "The address its 402 response asks you to pay",
              schema: { type: "string" } },
            { name: "amount", in: "query", required: false,
              description: "The 402's amount in the asset's base units; named in the signed receipt",
              schema: { type: "string", pattern: "^[0-9]{1,78}$" } },
            { name: "network", in: "query", required: false, description: "The 402's network (CAIP-2); named in the receipt",
              schema: { type: "string" } },
            { name: "asset", in: "query", required: false, description: "The 402's asset; named in the receipt",
              schema: { type: "string" } },
          ],
          responses: {
            200: { description: "Verdict", content: { "application/json": { schema: verdict } } },
            400: { description: "The url is missing or malformed (not charged)" },
            402: { description: "Payment Required" },
          },
        },
      },
      "/v1/health": { get: { operationId: "health", summary: "Liveness and payout address", security: [],
        responses: { 200: { description: "OK" } } } },
      "/mcp": { post: { operationId: "mcp", summary: "Free remote MCP server (tools: check_payment, check_listing), 100 checks a day",
        security: [], responses: { 200: { description: "JSON-RPC response" } } } },
      "/v1/listing": { get: { operationId: "listing", security: [],
        summary: "For sellers, free: is this endpoint in Coinbase's Bazaar, and if not, why (with a fix for each finding)",
        parameters: [
          { name: "url", in: "query", required: true, description: "Your paid endpoint's https:// URL", schema: { type: "string", format: "uri" } },
          { name: "method", in: "query", required: false, description: "GET (default) or POST", schema: { type: "string", enum: ["GET", "POST"] } },
        ],
        responses: { 200: { description: "Findings" }, 400: { description: "Bad input" }, 429: { description: "Daily free limit reached" } } } },
    },
  };
}

export function wellKnown(origin) {
  return { version: 1, resources: [`${origin}/v1/check`] };
}
