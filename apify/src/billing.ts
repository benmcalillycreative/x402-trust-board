/**
 * Pay per event: one "check" per tool call that returned an answer. Listing tools, starting a session
 * and anything that failed are free.
 */
import { Actor } from 'apify';

export const EVENT = 'check';

export function isCheck(req: { method: string }): boolean {
    return req.method === 'tools/call';
}

export function shouldCharge(req: { method: string }, result: unknown): boolean {
    if (!isCheck(req)) return false;
    const r = result as { isError?: boolean; content?: unknown[] } | null;
    return Boolean(r) && r?.isError !== true && Array.isArray(r?.content) && r.content.length > 0;
}

/** False when the user's spending limit wouldn't cover one more check. */
export async function canCharge(): Promise<boolean> {
    const manager = Actor.getChargingManager();
    return manager.calculateMaxEventChargeCountWithinLimit(EVENT) > 0;
}

export async function chargeCheck(): Promise<void> {
    await Actor.charge({ eventName: EVENT });
}
