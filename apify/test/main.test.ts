// The proxy forwards to the Settle Watch server with the partner key, and charges one event per
// answered check: never for listing tools, a refused check or a failed one.
import http from 'node:http';
import type { AddressInfo } from 'node:net';

import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { InMemoryTransport } from '@modelcontextprotocol/sdk/inMemory.js';
import { afterAll, beforeAll, describe, expect, it, vi } from 'vitest';

const charges: string[] = [];
let budget = true;
vi.mock('../src/billing.js', async (orig) => {
    const real = await orig<typeof import('../src/billing.js')>();
    return { ...real, canCharge: async () => budget, chargeCheck: async () => { charges.push('check'); } };
});

const { getMcpServer } = await import('../src/mcp.js');
const { shouldCharge } = await import('../src/billing.js');

// A stand-in for api.settlewatch.com/mcp: stateless JSON-RPC over POST, like the real one.
const seen: string[] = [];
const upstream = http.createServer((req, res) => {
    // Like the real server: POST only (no SSE stream to open, no session to delete).
    if (req.method !== 'POST') { res.writeHead(405).end(); return; }
    let body = '';
    req.on('data', (c) => (body += c));
    req.on('end', () => {
        seen.push(String(req.headers.authorization || ''));
        const msg = JSON.parse(body);
        if (msg.id === undefined) { res.writeHead(202).end(); return; }
        const reply = (result: unknown) => {
            res.writeHead(200, { 'content-type': 'application/json' });
            res.end(JSON.stringify({ jsonrpc: '2.0', id: msg.id, result }));
        };
        if (msg.method === 'initialize') {
            reply({ protocolVersion: msg.params.protocolVersion, capabilities: { tools: {} },
                serverInfo: { name: 'x402-trust-board', version: '1.0.0' }, instructions: 'Call check_payment before paying.' });
        } else if (msg.method === 'tools/list') {
            reply({ tools: [{ name: 'check_payment', description: 'Check', inputSchema: { type: 'object', properties: {} } }] });
        } else if (msg.params?.arguments?.url === 'bad') {
            reply({ isError: true, content: [{ type: 'text', text: 'Pass the full https:// URL.' }] });
        } else {
            reply({ content: [{ type: 'text', text: 'OK: fine to pay.' }] });
        }
    });
});

let client: Client;
beforeAll(async () => {
    await new Promise<void>((r) => upstream.listen(0, '127.0.0.1', r));
    const url = `http://127.0.0.1:${(upstream.address() as AddressInfo).port}/mcp`;
    const server = await getMcpServer(url, 'k-test');
    const [a, b] = InMemoryTransport.createLinkedPair();
    await server.connect(a);
    client = new Client({ name: 'test', version: '1.0.0' });
    await client.connect(b);
});
afterAll(() => { upstream.close(); });

describe('Settle Watch Actor', () => {
    it('forwards calls with the partner key and charges only answered checks', async () => {
        expect(client.getInstructions()).toContain('check_payment');
        expect((await client.listTools()).tools.map((t) => t.name)).toEqual(['check_payment']);
        expect(charges).toEqual([]);
        const ok = await client.callTool({ name: 'check_payment', arguments: { url: 'https://seller.example/x' } });
        expect(ok.isError).toBeFalsy();
        expect(charges).toEqual(['check']);
        const bad = await client.callTool({ name: 'check_payment', arguments: { url: 'bad' } });
        expect(bad.isError).toBe(true);
        expect(charges).toEqual(['check']);
        expect(seen.every((h) => h === 'Bearer k-test')).toBe(true);
    });

    it('refuses without charging when the spending limit is reached', async () => {
        budget = false;
        const r = await client.callTool({ name: 'check_payment', arguments: { url: 'https://seller.example/x' } });
        expect(r.isError).toBe(true);
        expect(charges).toEqual(['check']);
        budget = true;
    });

    it('charges nothing for non-check methods', () => {
        expect(shouldCharge({ method: 'tools/list' }, { tools: [] })).toBe(false);
        expect(shouldCharge({ method: 'tools/call' }, { content: [] })).toBe(false);
    });
});
