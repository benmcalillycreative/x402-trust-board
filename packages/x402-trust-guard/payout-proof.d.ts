/** The payout-proof check on its own (spec: x402-foundation/x402#4524). No dependencies. */
export type PayoutOutcome = "verified" | "absent" | "mismatch" | "forwarded" | "malformed" | "unchecked";

export interface PayoutCheck {
  host: string;
  outcome: PayoutOutcome;
  /** Lower-level status: match, mismatch, none, error. */
  status: "match" | "mismatch" | "none" | "error";
  /** How strongly the address is proven, when verified: "dns" or "dns_signed". */
  level?: string;
  /** Whether a signed record's signature checked out: valid, invalid, unverifiable or none. */
  signature?: string;
  issued?: string;
  /** The network a scoped proof covers (c=), when it has one. */
  network?: string;
  /** With outcome "absent": the seller has proofs, but none for this payment. "network" means another network of this
   * chain family (treat it as a warning: a hijacked server can switch networks), "family" another kind of chain. */
  uncovered?: "network" | "family";
  /** The same, in a sentence. */
  reason?: string;
  /** The addresses the seller does prove, on a mismatch. */
  proven?: string[];
  /** Whether the DNS answers were DNSSEC-validated. Changes no outcome. */
  dnssec?: "validated" | "insecure" | "unknown";
  history?: "none";
  error?: string;
}

export interface CheckPayToOptions {
  /** The network the 402 names (CAIP-2, e.g. eip155:8453): decides which scoped proofs apply. */
  network?: string;
  /** Look the records up again now if the cached answer is over a minute old. */
  fresh?: boolean;
  /** Bring your own cache (and its settings). */
  cache?: ProofCache;
  fetch?: typeof fetch;
  /** DNS-over-HTTPS endpoint (JSON API). Default: Cloudflare. */
  doh?: string;
  /** Signature check for signed records; null turns it off. Default: viem's recoverMessageAddress if installed. */
  verify?: ((address: string, message: string, signature: string, ctx?: { network?: string | null }) => Promise<boolean | null>) | null;
}

/** Is `payTo` an address the seller behind `urlOrHost` has proven? */
export function checkPayTo(urlOrHost: string, payTo: string, opts?: CheckPayToOptions): Promise<PayoutCheck>;

/** Default signature check (viem, if installed). */
export function verifySignature(address: string, message: string, signature: string): Promise<boolean | null>;

export class ProofCache {
  constructor(opts?: { fetch?: typeof fetch; doh?: string; verify?: CheckPayToOptions["verify"]; now?: () => number });
  check(host: string, payTo: string, opts?: { fresh?: boolean; network?: string | null }): Promise<PayoutCheck>;
}

/** Decide from records you already have (DNS TXT strings and/or the site file). */
export function decide(input: {
  host: string; dns?: string[]; file?: unknown; payTo: string; network?: string | null;
  verify?: CheckPayToOptions["verify"]; dnssec?: string | null;
}): Promise<{ outcome: PayoutOutcome | "held"; level?: string; [k: string]: unknown }>;

export function parseRecord(text: string, domain: string): Record<string, unknown> | null;
export function message(domain: string, address: string, issued: string, network?: string | null): string;
export function registrable(host: string): string | null;
export function dnsNames(host: string): string[];
export function appliesTo(proof: { network?: string | null }, network?: string | null): boolean;

/** The cross-chain part (NEAR Intents) of a payment requirement, or null for an ordinary payment. */
export interface CrossChainDeposit { payTo: string; memo: string | null; resolved: boolean;
  destination: { recipient: string; network: string; asset: string; amount: string }; }
export interface DepositCheck { status: "confirmed" | "refused" | "unproven"; reason: string; }
export declare function depositOf(requirements: any): CrossChainDeposit | null;
/** Ask NEAR Intents whether a single-use deposit address really pays the seller's wallet and refunds you. */
export declare function checkDeposit(requirements: any, opts?: { refundTo?: string | string[]; fetch?: typeof fetch;
  api?: string; now?: () => number; retryMs?: number }): Promise<DepositCheck>;
