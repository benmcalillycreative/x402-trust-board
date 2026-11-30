export type Verdict = "ok" | "caution" | "avoid" | "unknown";
export interface CheckResult {
  url: string;
  host: string;
  verdict: Verdict;
  reasons: string[];
  endpoint: Record<string, unknown> | null;
  seller: Record<string, unknown> | null;
  pay_to: { address: string; proven_by_seller: string | null; matches_listing: boolean | null; contradicts_seller_proof: boolean; on_hold?: boolean } | null;
  board: string;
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
}
export interface GuardOptions {
  mode?: "paid" | "free";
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
  /** A new address inside the 72-hour hold (it is in the seller's proof, but recently). Default "block"; "allow" makes it "caution". */
  onNewPayout?: "block" | "allow";
  /** DNS-over-HTTPS JSON endpoint. Default Cloudflare. */
  doh?: string;
  onResult?: (result: CheckResult | { url: string; verdict: "error"; reasons: string[] }) => void;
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
  (context: { paymentRequired: any; selectedRequirements: any }) => Promise<void | { abort: true; reason: string }>;
export declare function withTrustGuard<T extends { onBeforePaymentCreation: (hook: any) => unknown }>(client: T, opts?: GuardOptions): T;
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
  opts?: { perTurn?: number; exempt?: string[]; onBlocked?: (info: { url: string; used: number; perTurn: number }) => void }): PaymentLimit;
/** A retry of a purchase whose outcome is unknown resends the payment already signed for it, so it can't charge twice. */
export declare function reusePaymentOnRetry<T extends { createPaymentPayload: (pr: any) => Promise<any>; onPaymentResponse: (hook: any) => unknown }>(
  client: T, opts?: { maxSeconds?: number }): T;

export interface Receipt {
  v: 1;
  issuer: string;
  kid: string;
  issued_at: string;
  checked: { url: string; pay_to: string | null };
  verdict: string;
  result_sha256: string;
  paid_by: string | null;
  signature: string;
}
/** Check a paid answer's receipt against Settle Watch's published keys (fetched unless `keys` is given). */
export declare function verifyReceipt(answer: { receipt?: Receipt } & object,
  opts?: { keys?: object; keysUrl?: string; fetch?: typeof fetch }): Promise<{ valid: boolean; reason: string }>;
