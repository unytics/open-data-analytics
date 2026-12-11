// The routing of the Worker of opendata.unytics.io/mcp (cloudflare/worker.js): node --test tests/worker.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import worker, { NO_EDGE_CACHE, EDGE_CACHE_COUNTS, COUNTS_BROWSER } from '../cloudflare/worker.js';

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
    assert.deepEqual(options[0].cf, NO_EDGE_CACHE, 'never kept at the edge');
  }
});

test('other paths of the route go to the static site, untouched', async () => {
  for (const url of ['https://opendata.unytics.io/mcpx', 'https://opendata.unytics.io/mcp-guide/',
    'https://opendata.unytics.io/', 'https://opendata.unytics.io/artifacts/co2-emissions-world/']) {
    const { response, forwarded, options } = await call(url);
    assert.equal(forwarded.length, 1);
    assert.equal(forwarded[0].url, url, 'same address: GitHub Pages');
    assert.equal(options[0].cf, undefined, 'the cache rules of the zone apply to the site');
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
    ['https://opendata.unytics.io/api/counts?x=1', `${ORIGIN}/api/counts`],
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

test('GET /api/counts: 60 s at the edge, no-cache for browsers (never the max-age of the zone); every other answer of /api is never cached', async () => {
  const upstream = () => new Response('{"artifacts":{}}', { headers: { 'Cache-Control': 'public, max-age=60, s-maxage=60' } });
  const { response, options } = await call('https://opendata.unytics.io/api/counts', { upstream });
  assert.deepEqual(options[0].cf, EDGE_CACHE_COUNTS);
  assert.equal(EDGE_CACHE_COUNTS.cacheTtlByStatus['200-299'], 60);
  assert.equal(EDGE_CACHE_COUNTS.cacheTtlByStatus['300-599'], -1, 'an error is never kept at the edge');
  assert.equal(response.headers.get('Cache-Control'), COUNTS_BROWSER);
  assert.equal(COUNTS_BROWSER, 'no-cache', 'the Browser Cache TTL of the zone never raises no-cache');

  const failing = () => new Response('{}', { status: 503, headers: { 'Cache-Control': 'public, max-age=60' } });
  const { response: down } = await call('https://opendata.unytics.io/api/counts', { upstream: failing });
  assert.equal(down.headers.get('Cache-Control'), 'no-store', 'an error is never kept');

  const { response: vote, options: voteOptions } = await call('https://opendata.unytics.io/api/artifacts/x/vote', { method: 'POST', body: '{}', upstream });
  assert.deepEqual(voteOptions[0].cf, NO_EDGE_CACHE, 'a POST bypasses the cache');
  assert.equal(vote.headers.get('Cache-Control'), 'no-store');
});
