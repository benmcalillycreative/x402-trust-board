export type Verdict = "ok" | "caution" | "avoid" | "unknown";
export interface CheckResult {
  url: string;
  host: string;
  verdict: Verdict;
  reasons: string[];
  endpoint: Record<string, unknown> | null;
  seller: Record<string, unknown> | null;
  pay_to: { address: string; proven_by_seller: string | null; matches_listing: boolean | null; contradicts_seller_proof: boolean; on_hold?: boolean;
    /** The seller has a proof, but not for this payment: "network" (another network of this family) or "family" (another kind of chain). */
    uncovered?: "network" | "family" } | null;
  board: string;
  /** What the verdict covers and what it doesn't (the board never pays, so it can't test delivery). */
  scope?: string;
  /** Present when the seller's DNS payout proof was read live: none | match | mismatch | error. */
  dns_live?: "none" | "match" | "mismatch" | "error";
  /** The live DNS check in the spec's terms (payout-proof spec, section 6.2). */
  dns_outcome?: "verified" | "mismatch" | "malformed" | "absent" | "unchecked" | null;
  /** Signature status of the DNS proof that listed this address (only with dns_outcome "verified"). */
  dns_signature?: "valid" | "invalid" | "unverifiable" | "none";
  /** The proof's Issued date (reported, never used to soften a mismatch). */
  dns_issued?: string;
  /** Paid mode: the ENS payee-name the endpoint declares (Identity WG draft) and whether it binds this payTo. */
  payee_name?: { name: string; verdict: true | false | "inconclusive"; reason: string;
                 expires_at: string | null; parent_can_control: boolean | "unknown" | null };
  /** With `manifests: true`: the signed payout manifest check (x402-foundation/x402#4564). */
  manifest?: ManifestResult;
  /** A new payout address inside the hold, with nothing else wrong: how the guard decided. */
  hold_decision?: "allowed" | "small_amount" | "reviewed" | "review_declined" | "blocked";
  /** Which site was checked: the one the agent asked, or (when that can't be seen) the one the seller's reply claims. */
  site?: "asked" | "claimed";
}
export type ManifestOutcome = "verified" | "binding-mismatch" | "not-checked-cold-floor" | "refused-rollback" | "excluded" | "not-listed"
  | "refused-signature" | "refused-origin" | "refused-malformed" | "not-checked" | "absent";
/** Two fields that must not be flattened: `binding` in #4524's words, and whether the sequence floor was checked. */
export interface ManifestResult {
  outcome: ManifestOutcome;
  reason: string | null;
  freshness: "warm" | "pinned" | "dns-only" | null;
  binding: "verified" | "mismatch" | "malformed" | "absent" | "unchecked";
  rollback: "checked" | "not-checked-cold-floor" | "refused" | "not-checked";
  rollback_reason: string | null;
  sequence: number | null;
  client: ManifestClient;
}
export interface ManifestClient { highest_seen: number | null; pinned_floor: number | null }
export interface ManifestRequest { resource: string; network: string; payTo: string; asset?: string }
export type SignatureVerifier = (sig: Uint8Array, msg: Uint8Array, pub: Uint8Array) => boolean | Promise<boolean>;
export declare function verifyManifest(
  p: { request: ManifestRequest; manifestText: string | null; txt: (name: string) => string[] | Promise<string[]>; client?: Partial<ManifestClient>;
    /** The #4524 result for the plain payout proof, combined into `binding` (a #4524 mismatch is never lifted). */
    payoutProof4524?: "verified" | "mismatch" | "malformed" | "absent" | "unchecked" },
  opts?: { verifiers?: Record<string, SignatureVerifier | null> },
): Promise<ManifestResult>;
export declare function checkManifest(request: ManifestRequest,
  opts?: { client?: Partial<ManifestClient>; fetch?: typeof fetch; doh?: string; payoutProof4524?: string; verifiers?: Record<string, SignatureVerifier | null> }): Promise<ManifestResult>;
export declare function manifestRequest(resource: string, requirement: { network?: string; payTo?: string; asset?: string }): ManifestRequest;
export declare class ManifestCache {
  constructor(opts?: { fetch?: typeof fetch; doh?: string; pinnedFloors?: Record<string, number>;
    state?: Map<string, { highest_seen: number | null }>; cacheSeconds?: number; verifiers?: Record<string, SignatureVerifier | null> });
  check(request: ManifestRequest, opts?: { payoutProof4524?: string }): Promise<ManifestResult>;
}
export interface GuardOptions {
  /** Default "free" (no payment). `apiKey` picks "partner"; `onReceipt` picks "paid", which returns the receipts. */
  mode?: "free" | "paid" | "partner";
  /** A Settle Watch platform key: checks with signed receipts, no payment. Picks partner mode. Server-side only. */
  apiKey?: string;
  /** Paid mode: the signed receipt on each paid answer, to keep as proof the payee was checked. */
  onReceipt?: (receipt: Receipt, answer: object) => void | Promise<void>;
  onCaution?: "allow" | "block";
  onUnknown?: "allow" | "block";
  onError?: "allow" | "block";
  cacheSeconds?: number;
  /** Read the seller's _x402-payto DNS proof live (cached by its TTL, at most 24h). Default true. */
  dnsProofs?: boolean;
  /** When the seller's DNS proof doesn't list the quoted address. Default "block". */
  onProofMismatch?: "block" | "allow";
  /** The seller's proof covers other networks of this chain family, not the one being paid on. Default "block"; "allow" makes it "caution". */
  onUncovered?: "block" | "allow";
  /** A new address inside the 72-hour hold (it is in the seller's proof, but recently). Default "block"; "allow" makes it "caution". */
  onNewPayout?: "block" | "allow";
  /** Inside the hold, let a payment of at most this many dollars (USDC) through as "caution", when the hold is the only problem. Default 0 (none). */
  newPayoutAllowUsd?: number;
  /** Inside the hold, for a payment above newPayoutAllowUsd: ask a person. Only `true` lets it through; false, an error or no answer in time blocks it. */
  onNewPayoutReview?: (info: {
    url: string; host: string; payTo: string; usd: number | null; network?: string; asset?: string; result: CheckResult;
  }) => boolean | Promise<boolean>;
  /** How long onNewPayoutReview may take. Default 120000 (two minutes). */
  newPayoutReviewTimeoutMs?: number;
  /** Also check the seller's signed payout manifest (rollback profile, x402-foundation/x402#4564). Default false. */
  manifests?: boolean;
  /** A manifest refusal: restored below a floor (refused-rollback), or a complete manifest without this payTo (excluded). Default "block". */
  onManifestRefusal?: "block" | "allow";
  /** Your wallet(s) for refunds, for cross-chain payments through NEAR Intents: without it a deposit address can't be confirmed. */
  refundTo?: string | string[];
  /** A cross-chain deposit address that couldn't be confirmed or ruled out. Default "block". */
  onUnprovenDeposit?: "block" | "allow";
  /** Origin -> minimum manifest sequence learned out of band (a pinned floor). */
  pinnedFloors?: Record<string, number>;
  /** Keep this Map to carry the highest sequence seen per origin across restarts. */
  manifestState?: Map<string, { highest_seen: number | null }>;
  /** DNS-over-HTTPS JSON endpoint. Default Cloudflare. */
  doh?: string;
  /** Called with every answer. The second argument records what the agent did with it: "proceed" (paid),
   *  "block", or "continue" (a DNS or manifest finding the policy let through to the board check), and the
   *  setting that decided it, like "onUnknown: allow" (null when the verdict decides alone). */
  onResult?: (
    result: CheckResult | { url: string; verdict: "error"; reasons: string[] },
    decision: {
      action: "proceed" | "block" | "continue";
      policy: string | null;
      /** SHA-256 of the answer acted on (canonical JSON, receipt removed): equals receipt.result_sha256 on a paid answer. */
      answer_sha256: string | null;
      answer_signed: boolean;
    },
  ) => void;
  fetch?: typeof fetch;
  api?: string;
  board?: string;
}
export declare const DEFAULT_API: string;
export declare const DEFAULT_BOARD: string;
export declare class PaymentBlocked extends Error { result: CheckResult; }
/**
 * The guard's result if `error` (or its cause chain) is a payment the guard blocked, else null.
 * The x402 client rewraps a blocked payment as a plain Error, so `instanceof PaymentBlocked` won't match
 * what @x402/fetch throws; use this instead.
 */
export declare function blockedBy(error: unknown): CheckResult | null;
/**
 * The check as a bare before-payment hook, for clients you can't reach (AgentKit's x402 action provider
 * takes it as `beforePayment`). Free mode by default; pass `client` (a separate x402Client) for paid mode.
 */
export declare function trustGuardHook(opts?: GuardOptions & { client?: { onBeforePaymentCreation: (hook: any) => unknown } }):
  (context: { paymentRequired: any; selectedRequirements: any; /** The URL the agent asked, if you know it. */ requestUrl?: string }) => Promise<void | { abort: true; reason: string }>;
export declare function withTrustGuard<T extends { onBeforePaymentCreation: (hook: any) => unknown }>(client: T, opts?: GuardOptions): T;
/**
 * fetch, with the address of every 402 noted for the guard: `wrapFetchWithPayment(watchFetch(fetch), client)`.
 * Needed only outside Node (Cloudflare Workers, Deno, Bun, browsers) or with a custom transport.
 */
export declare function watchFetch(fetchFn?: typeof fetch): typeof fetch;
export declare function checkFree(url: string, payTo?: string, opts?: { board?: string; fetch?: typeof fetch }): Promise<CheckResult>;

export interface PaymentLimit {
  /** Start a new turn: the agent may make `perTurn` purchases again. */
  newTurn(): void;
  /** Run `fn` as one turn. */
  turn<T>(fn: () => Promise<T> | T): Promise<T>;
  readonly used: number;
  readonly remaining: number;
}
/** At most `perTurn` purchases (default 1) until `newTurn()`. Register after withTrustGuard. */
export declare function limitPayments(client: { onBeforePaymentCreation: (hook: any) => unknown;
  onPaymentCreationFailure: (hook: any) => unknown; onPaymentResponse: (hook: any) => unknown },
  opts?: { perTurn?: number; exempt?: string[]; returnSlotOnRefusal?: boolean;
    onBlocked?: (info: { url: string; used: number; perTurn: number }) => void }): PaymentLimit;
/** One payment counted by limitSpending, as saved by `state()`. Amounts are base units, times are ms. Rows with a
 * `channel` belong to a running total; one of them, with amount 0, remembers the most signed for on that channel. */
export interface SpendingHold { amount: string; at: number; until: number; settled: boolean; nonce: string | null;
  channel?: string; ceiling?: string; released?: boolean; }
export interface SpendingLimit {
  /** Signed and still collectable (or signed within the window with no receipt). */
  readonly held: bigint;
  /** Settled within the window. */
  readonly spent: bigint;
  readonly remaining: bigint;
  /** Plain JSON to save and pass back as `state` after a restart. */
  state(): SpendingHold[];
  /** Drop the holds on a payment channel you've closed, once its money is back. That channel is refused afterwards. */
  release(channelId: string): void;
  /** Resolves when the chain lookups running now have finished. */
  confirmed(): Promise<void>;
}
/**
 * Cap what the agent can owe over a rolling window (default a day). A signature counts as a hold until a receipt
 * says it settled or it can no longer be collected, even when that outlasts the window. Register it last.
 * `rpc` (a node URL or request function per network) frees the unused part of an `upto` maximum once the chain
 * confirms it. `maxDeposit` (default `max`) is the most one payment may deposit into a payment channel.
 */
export declare function limitSpending(client: { onBeforePaymentCreation: (hook: any) => unknown;
  onAfterPaymentCreation: (hook: any) => unknown; onPaymentCreationFailure: (hook: any) => unknown;
  onPaymentResponse: (hook: any) => unknown },
  opts: { max: string | number | bigint; windowSeconds?: number; assets?: Record<string, string> | string[];
    trustReceipts?: boolean; maxDeposit?: string | number | bigint;
    rpc?: Record<string, string | ((req: { method: string; params: any[] }) => Promise<any>)>; state?: SpendingHold[]; onChange?: (state: SpendingHold[]) => void;
    onBlocked?: (info: { url: string; amount: bigint | null; held: bigint; spent: bigint; max: bigint; reason: string }) => void }): SpendingLimit;
/** A retry of a purchase whose outcome is unknown resends the payment already signed for it, so it can't charge twice. */
export declare function reusePaymentOnRetry<T extends { createPaymentPayload: (pr: any) => Promise<any>; onPaymentResponse: (hook: any) => unknown }>(
  client: T, opts?: { maxSeconds?: number }): T;

/** USDC contracts on Base and Base Sepolia (lower case), the default asset for each network. */
export declare const USDC: Record<string, string>;
export interface PurchaseExpectation {
  /** What the next purchase should look like. Fields left out aren't checked. */
  next(e?: { url?: string; maxAmount?: string | number | bigint; budget?: string | number | bigint; payTo?: string }): void;
  /** Back to the standing rules only. */
  clear(): void;
  readonly current: { host: string | null; proto: string | null; max: bigint | null; payTo: string | null; budget: bigint | null } | null;
  /** Signed for since next(), in the asset's base units. */
  readonly spent: bigint;
}
/** OFAC SDN EVM addresses bundled with this release (lower case), and the date of that copy. */
export declare const OFAC_EVM: ReadonlySet<string>;
export declare const SANCTIONS_AS_OF: string;
/** Hold each payment to standing rules and to what the agent expected to buy. Register after withTrustGuard. */
export declare function expectPurchase(client: { onBeforePaymentCreation: (hook: any) => unknown; registerPolicy: (p: any) => unknown },
  opts?: { networks?: string[]; assets?: Record<string, string> | string[]; maxAmount?: string | number | bigint;
    maxTimeoutSeconds?: number; gatewayBatched?: boolean; httpsOnly?: boolean; sanctioned?: Iterable<string> | ((address: string) => boolean); onBlocked?: (info: { reason: string; url?: string }) => void }): PurchaseExpectation;

export interface Receipt {
  v: 1;
  issuer: string;
  kid: string;
  issued_at: string;
  /** amount, network and asset name the quote checked; null when the caller didn't pass them (absent on older receipts) */
  checked: { url: string; pay_to: string | null; amount?: string | null; network?: string | null; asset?: string | null };
  verdict: string;
  result_sha256: string;
  paid_by: string | null;
  signature: string;
}
/** Check a paid answer's receipt against Settle Watch's keys. Pin them: pass `keys` saved before your first payment;
 * without it the published document is fetched at verification time. */
export declare function verifyReceipt(answer: { receipt?: Receipt } & object,
  opts?: { keys?: object; keysUrl?: string; fetch?: typeof fetch; maxAgeSeconds?: number; now?: () => number;
    expect?: { url?: string; payTo?: string; amount?: string; network?: string; asset?: string } }): Promise<{ valid: boolean; reason: string; retired?: boolean }>;
/** The field of a receipt's `checked` that differs from `expect`, or null. */
export declare function checkedMismatch(checked: Receipt["checked"] | undefined,
  expect?: { url?: string; payTo?: string; amount?: string; network?: string; asset?: string }): string | null;

/** The cross-chain part (NEAR Intents) of a payment requirement, or null for an ordinary payment. */
export interface CrossChainDeposit { payTo: string; memo: string | null; resolved: boolean;
  destination: { recipient: string; network: string; asset: string; amount: string }; }
export interface DepositCheck { status: "confirmed" | "refused" | "unproven"; reason: string; }
export declare function depositOf(requirements: any): CrossChainDeposit | null;
/** Ask NEAR Intents whether a single-use deposit address really pays the seller's wallet and refunds you. */
export declare function checkDeposit(requirements: any, opts?: { refundTo?: string | string[]; fetch?: typeof fetch;
  api?: string; now?: () => number; retryMs?: number }): Promise<DepositCheck>;
