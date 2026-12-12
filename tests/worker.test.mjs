// The routing of the Worker of opendata.unytics.io/mcp (cloudflare/worker.js): node --test tests/worker.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import worker, { NO_EDGE_CACHE, BROWSER } from '../cloudflare/worker.js';

const ORIGIN = 'https://opendata-mcp-123.europe-west1.run.app';

async function call(url, { env = { MCP_ORIGIN: ORIGIN }, headers = {}, method = 'GET', body, upstream } = {}) {
  const forwarded = [];
  const options = [];
  const original = globalThis.fetch;
  globalThis.fetch = async (request, init = {}) => {
    forwarded.push(request);
    options.push(init);
    return upstream ? upstream() : new Response('upstream', { headers: { 'Cache-Control': 'max-age=7200', Expires: 'Tue, 08 Dec 2026 23:03:39 GMT' } });
  };
  try {
    const init = { headers, method, body };
    if (body) init.duplex = 'half';
    const response = await worker.fetch(new Request(url, init), env);
    return { response, forwarded, options };
  } finally {
    globalThis.fetch = original;
  }
}

test('/mcp and the paths under it go to the server, path and query string kept', async () => {
  for (const [from, to] of [
    ['https://opendata.unytics.io/mcp', `${ORIGIN}/mcp`],
    ['https://opendata.unytics.io/mcp/', `${ORIGIN}/mcp/`],
    ['https://opendata.unytics.io/mcp/health', `${ORIGIN}/mcp/health`],
    ['https://opendata.unytics.io/mcp?session=1', `${ORIGIN}/mcp?session=1`],
  ]) {
    const { forwarded, options } = await call(from);
    assert.equal(forwarded.length, 1, from);
    assert.equal(forwarded[0].url, to);
    assert.equal(options[0].cache, 'no-store', 'never read from nor kept in the cache of the zone');
  }
});

test('other paths of the route go to the static site, untouched', async () => {
  for (const url of ['https://opendata.unytics.io/mcpx', 'https://opendata.unytics.io/mcp-guide/',
    'https://opendata.unytics.io/', 'https://opendata.unytics.io/artifacts/co2-emissions-world/']) {
    const { response, forwarded, options } = await call(url);
    assert.equal(forwarded.length, 1);
    assert.equal(forwarded[0].url, url, 'same address: GitHub Pages');
    assert.equal(options[0].cf, undefined, 'the cache rules of the zone apply to the site');
    assert.equal(options[0].cache, undefined);
    assert.equal(response.headers.get('Cache-Control'), 'max-age=7200');
  }
});

test('method, headers and body are passed on', async () => {
  const body = JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'initialize', params: {} });
  const { forwarded } = await call('https://opendata.unytics.io/mcp', {
    method: 'POST', body,
    headers: { 'Content-Type': 'application/json', Accept: 'application/json, text/event-stream', 'Mcp-Session-Id': 'abc', 'CF-Connecting-IP': '203.0.113.7' },
  });
  const request = forwarded[0];
  assert.equal(request.method, 'POST');
  assert.equal(request.headers.get('Content-Type'), 'application/json');
  assert.equal(request.headers.get('Accept'), 'application/json, text/event-stream');
  assert.equal(request.headers.get('Mcp-Session-Id'), 'abc');
  assert.equal(request.headers.get('CF-Connecting-IP'), '203.0.113.7', 'the client address, for the rate limits');
  assert.equal(await request.text(), body);
  for (const method of ['GET', 'DELETE', 'OPTIONS']) {
    const { forwarded: f } = await call('https://opendata.unytics.io/mcp', { method });
    assert.equal(f[0].method, method);
  }
});

test('the answer is streamed (Server-Sent Events), status kept, never cached', async () => {
  let pull = 0;
  const upstream = () => new Response(new ReadableStream({
    pull(controller) {
      pull++;
      if (pull <= 2) controller.enqueue(new TextEncoder().encode(`event: message\ndata: {"n":${pull}}\n\n`));
      else controller.close();
    },
  }), { status: 200, headers: { 'Content-Type': 'text/event-stream', 'Cache-Control': 'max-age=60', Expires: 'x' } });
  const { response } = await call('https://opendata.unytics.io/mcp', { method: 'POST', body: '{}', upstream });
  assert.equal(response.status, 200);
  assert.equal(response.headers.get('Content-Type'), 'text/event-stream');
  assert.equal(response.headers.get('Cache-Control'), 'no-store');
  assert.equal(response.headers.get('Expires'), null);
  assert.ok(response.body instanceof ReadableStream, 'a stream, not a buffered body');
  const reader = response.body.getReader();
  const first = new TextDecoder().decode((await reader.read()).value);
  assert.match(first, /data: \{"n":1\}/);
  assert.ok(pull < 3, 'the first event arrives before the upstream answer ends');
  await reader.cancel();

  const failing = () => new Response('{"error":"x"}', { status: 429, headers: { 'Retry-After': '30' } });
  const { response: limited } = await call('https://opendata.unytics.io/mcp', { upstream: failing });
  assert.equal(limited.status, 429);
  assert.equal(limited.headers.get('Retry-After'), '30');
});

test('without MCP_ORIGIN, /mcp answers 503 and the site still works', async () => {
  const { response, forwarded } = await call('https://opendata.unytics.io/mcp', { env: {} });
  assert.equal(response.status, 503);
  assert.equal(forwarded.length, 0);
  const site = await call('https://opendata.unytics.io/mcpx', { env: {} });
  assert.equal(site.forwarded.length, 1);
});

test('/api/ goes to the server too; other paths of its route go to the site', async () => {
  for (const [from, to] of [
    ['https://opendata.unytics.io/api/artifacts/co2-emissions-world/vote', `${ORIGIN}/api/artifacts/co2-emissions-world/vote`],
    ['https://opendata.unytics.io/api/counts?x=1', `${ORIGIN}/api/counts?x=1`],
  ]) {
    const { forwarded } = await call(from, { method: from.endsWith('vote') ? 'POST' : 'GET', body: from.endsWith('vote') ? '{}' : undefined });
    assert.equal(forwarded[0].url, to, from);
  }
  for (const url of ['https://opendata.unytics.io/apifoo', 'https://opendata.unytics.io/api']) {
    const { forwarded, options } = await call(url);
    assert.equal(forwarded[0].url, url, 'the static site');
    assert.equal(options[0].cf, undefined);
  }
});

test('every /api answer bypasses the cache of the zone, GET /api/counts included, and is no-store for browsers', async () => {
  assert.deepEqual(NO_EDGE_CACHE, { cache: 'no-store' });
  assert.equal(BROWSER, 'no-store', 'the Browser Cache TTL of the zone never raises no-store');
  const upstream = () => new Response('{"artifacts":{}}', { headers: { 'Cache-Control': 'public, max-age=60, s-maxage=60', Expires: 'x' } });
  for (const method of ['GET', 'HEAD']) {
    const { response, forwarded, options } = await call('https://opendata.unytics.io/api/counts', { method, upstream });
    assert.equal(forwarded[0].url, `${ORIGIN}/api/counts`);
    assert.equal(options[0].cache, 'no-store', `${method} /api/counts: no lookup, no store at the edge`);
    assert.equal(options[0].cf, undefined, 'no edge TTL of any kind');
    assert.equal(response.headers.get('Cache-Control'), 'no-store');
    assert.equal(response.headers.get('Expires'), null);
  }

  const failing = () => new Response('{}', { status: 503, headers: { 'Cache-Control': 'public, max-age=60' } });
  const { response: down } = await call('https://opendata.unytics.io/api/counts', { upstream: failing });
  assert.equal(down.status, 503);
  assert.equal(down.headers.get('Cache-Control'), 'no-store');

  for (const path of ['vote', 'report']) {
    const { response, options } = await call(`https://opendata.unytics.io/api/artifacts/x/${path}`, { method: 'POST', body: '{}', upstream });
    assert.equal(options[0].cache, 'no-store', `a POST ${path} bypasses the cache`);
    assert.equal(response.headers.get('Cache-Control'), 'no-store');
  }
});

test('the secret ORIGIN_AUTH goes to the server in X-Origin-Auth; a value sent by the client never does', async () => {
  const env = { MCP_ORIGIN: ORIGIN, ORIGIN_AUTH: 'the-secret' };
  for (const url of ['https://opendata.unytics.io/mcp', 'https://opendata.unytics.io/api/counts']) {
    const { forwarded } = await call(url, { env, headers: { 'X-Origin-Auth': 'forged', 'CF-Connecting-IP': '203.0.113.7' } });
    assert.equal(forwarded[0].headers.get('X-Origin-Auth'), 'the-secret', url);
    assert.equal(forwarded[0].headers.get('CF-Connecting-IP'), '203.0.113.7');
  }
  const { forwarded } = await call('https://opendata.unytics.io/mcp', { headers: { 'X-Origin-Auth': 'forged' } });
  assert.equal(forwarded[0].headers.get('X-Origin-Auth'), null, 'without the secret (before Terraform), no header');
  const site = await call('https://opendata.unytics.io/mcpx', { env });
  assert.equal(site.forwarded[0].headers.get('X-Origin-Auth'), null, 'the static site never gets it');
});
