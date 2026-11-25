/**
 * The Actor's MCP server: a thin proxy to the Settle Watch MCP server (api.settlewatch.com/mcp).
 *
 * Every request is forwarded upstream unchanged. A tools/call is charged one "check" event, and only
 * when it came back with an answer: a refused, malformed or failed check costs the user nothing.
 */
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StreamableHTTPClientTransport } from '@modelcontextprotocol/sdk/client/streamableHttp.js';
import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { DEFAULT_REQUEST_TIMEOUT_MSEC } from '@modelcontextprotocol/sdk/shared/protocol.js';
import { CallToolRequestSchema, CallToolResultSchema, ListToolsRequestSchema, ListToolsResultSchema } from '@modelcontextprotocol/sdk/types.js';
import { log } from 'apify';

import { canCharge, chargeCheck, shouldCharge } from './billing.js';

const NO_BUDGET = {
    isError: true,
    content: [
        {
            type: 'text',
            text: 'Your Apify spending limit for this Actor is reached, so no check was run and nothing was charged.',
        },
    ],
};

export async function getMcpServer(upstream: string, key?: string): Promise<McpServer> {
    const proxy = await getUpstreamClient(upstream, key);
    const server = new McpServer(
        { name: 'settle-watch', title: 'Settle Watch', version: '1.0.0' },
        { capabilities: { tools: {} }, instructions: proxy.getInstructions() },
    );

    // The upstream server offers tools only (check_payment, check_listing); initialize and ping are
    // answered here by the SDK, with the upstream's instructions passed through.
    server.server.setRequestHandler(ListToolsRequestSchema, async (req) =>
        proxy.request(req, ListToolsResultSchema, { timeout: DEFAULT_REQUEST_TIMEOUT_MSEC }),
    );
    server.server.setRequestHandler(CallToolRequestSchema, async (req) => {
        if (!(await canCharge())) return NO_BUDGET;
        const result = await proxy.request(req, CallToolResultSchema, { timeout: DEFAULT_REQUEST_TIMEOUT_MSEC });
        if (shouldCharge(req, result)) {
            await chargeCheck().catch((error) => log.error('Charging failed', { error }));
        }
        return result;
    });
    server.server.onclose = () => {
        proxy.close().catch((error) => log.error('Error closing the upstream client', { error }));
    };
    return server;
}

export async function getUpstreamClient(upstream: string, key?: string): Promise<Client> {
    // The key marks these calls as coming through the Apify Store, which bills its own users, so the
    // Settle Watch server doesn't apply its per-address free cap to them.
    const headers: Record<string, string> = key ? { authorization: `Bearer ${key}` } : {};
    const transport = new StreamableHTTPClientTransport(new URL(upstream), { requestInit: { headers } });
    const client = new Client({ name: 'settle-watch-apify', version: '1.0.0' });
    await client.connect(transport);
    log.info('Connected to the Settle Watch MCP server', { upstream, partnerKey: Boolean(key) });
    return client;
}
