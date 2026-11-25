/**
 * Settle Watch on Apify: check an x402 or MPP endpoint before your agent pays it.
 *
 * Runs in Standby mode as a remote MCP server at /mcp. Each request is forwarded to the Settle Watch
 * MCP server; each answered check is charged one "check" event (billing.ts).
 *
 * Environment (set in the Actor's settings on Apify):
 *   SETTLEWATCH_KEY      the Apify partner key Settle Watch issued (secret). Without it, checks share
 *                        Settle Watch's free per-address cap of 100 a day.
 *   SETTLEWATCH_MCP_URL  upstream server, default https://api.settlewatch.com/mcp
 */
import { Actor, log } from 'apify';

import { startServer } from './server.js';

const STANDBY_MODE = process.env.APIFY_META_ORIGIN === 'STANDBY';
const SERVER_PORT = parseInt(process.env.ACTOR_WEB_SERVER_PORT || '3001', 10);
const UPSTREAM = process.env.SETTLEWATCH_MCP_URL || 'https://api.settlewatch.com/mcp';

await Actor.init();

if (!STANDBY_MODE) {
    const msg = 'This Actor is an MCP server: connect to its Standby URL at /mcp instead of running it directly.';
    log.error(msg);
    await Actor.exit({ statusMessage: msg });
}

await startServer({ serverPort: SERVER_PORT, upstream: UPSTREAM, key: process.env.SETTLEWATCH_KEY || undefined });
