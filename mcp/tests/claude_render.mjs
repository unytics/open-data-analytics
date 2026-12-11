// Renders the Claude version of an artifact (no source tag) in Chromium, as claude.ai would show it: a fake
// `window.claude` whose MCP capability sends each batch of queries to the run_queries tool of a running MCP server.
// The same checks as scripts/render.mjs: no console error, every component drawn (not "error", "empty" or still
// loading), every <score-card> shows a figure.
//
//   node mcp/tests/claude_render.mjs --html page.html --mcp http://127.0.0.1:8080/mcp [--screenshot out.png]
//
// The fake capability answers as the runtime of claude.ai documents it: listTools() -> { servers: [{ server, kind,
// authStatus, tools }] }, watchTool(server, tool, input, handler) -> handler({ type: 'data', result }).

import { chromium } from 'playwright';
import { createServer } from 'node:http';
import { readFile } from 'node:fs/promises';

const args = process.argv.slice(2);
const opt = (name, dflt) => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : dflt; };
const HTML = opt('--html');
const MCP = opt('--mcp');
const SHOT = opt('--screenshot');
const TIMEOUT = Number(opt('--timeout', '90')) * 1000;
const CONNECTOR = 'Open Data Analytics';
if (!HTML || !MCP) { console.error('usage: claude_render.mjs --html page.html --mcp http://host/mcp'); process.exit(2); }

let id = 0;
const calls = [];
async function callTool(name, args) {
  const response = await fetch(MCP, {
    method: 'POST',
    headers: { 'content-type': 'application/json', accept: 'application/json, text/event-stream' },
    body: JSON.stringify({ jsonrpc: '2.0', id: ++id, method: 'tools/call', params: { name, arguments: args } }),
  });
  const body = await response.json();
  calls.push({ name, queries: Object.keys(args.queries || {}).length, error: body.error || body.result?.isError || null });
  if (body.error) throw new Error(body.error.message);
  return body.result;
}

const page = await readFile(HTML, 'utf8');
const server = createServer((req, res) => { res.writeHead(200, { 'content-type': 'text/html; charset=utf-8' }); res.end(page); });
await new Promise((ok) => server.listen(0, '127.0.0.1', ok));
const base = `http://127.0.0.1:${server.address().port}`;

const proxy = process.env.HTTPS_PROXY || process.env.https_proxy;
const browser = await chromium.launch(proxy ? { proxy: { server: proxy, bypass: '127.0.0.1,localhost' } } : {});
const context = await browser.newContext({ viewport: { width: 1200, height: 750 }, locale: 'en-US' });
const tab = await context.newPage();
const problems = [];
tab.on('console', (msg) => { if (msg.type() === 'error') problems.push(`console error: ${msg.text().slice(0, 300)}`); });
tab.on('pageerror', (e) => problems.push(`uncaught: ${e.message.slice(0, 300)}`));
await tab.exposeFunction('odaRunQueries', (input) => callTool('run_queries', input));
await tab.addInitScript((connector) => {
  const mcp = {
    async listTools() {
      return { servers: [{ server: connector, authStatus: 'connected', tools: [{ name: 'run_queries', description: '' }] }] };
    },
    watchTool(server, tool, input, handler) {
      let closed = false;
      window.odaRunQueries(input).then(
        (result) => { if (!closed) handler({ type: 'data', result }); },
        (error) => { if (!closed) handler({ type: 'error', error: { code: 'upstream_error', message: String(error), server } }); },
      );
      return () => { closed = true; };
    },
    async callTool(server, tool, input) { return window.odaRunQueries(input); },
    async invalidate() {},
  };
  window.claude = { use: async (name) => (name === 'mcp' ? mcp : null) };
}, CONNECTOR);

const started = Date.now();
await tab.goto(base, { waitUntil: 'domcontentloaded' });
let states = [];
while (Date.now() - started < TIMEOUT) {
  states = await tab.evaluate(() => [...document.querySelectorAll('[data-state]')].map((e) => [e.tagName.toLowerCase(), e.getAttribute('title') || '', e.dataset.state]));
  if (states.length && states.every(([, , s]) => s !== 'loading' && s !== 'waiting')) break;
  await tab.waitForTimeout(250);
}
if (!states.length) problems.push('no component rendered (did the library load?)');
for (const [tag, title, s] of states) {
  if (s === 'loading' || s === 'waiting' || s === 'error' || s === 'empty') problems.push(`<${tag}> "${title}" ended in state ${s}`);
}
const cards = await tab.evaluate(() => [...document.querySelectorAll('score-card')].map((e) => [e.getAttribute('title') || '', (e.shadowRoot?.querySelector('.value') || e.shadowRoot || e).textContent.replace(/\s+/g, ' ').trim()]));
for (const [title, text] of cards) {
  if (!/\d/.test(text.replace(title, ''))) problems.push(`<score-card> "${title}" shows no figure: "${text.slice(0, 80)}"`);
}
const sourceTables = await tab.evaluate(() => document.querySelectorAll('source-table').length);
if (sourceTables) problems.push('the Claude version has a <source-table>');
if (!calls.length) problems.push('run_queries was never called');
if (SHOT) { await tab.waitForTimeout(1000); await tab.screenshot({ path: SHOT }); }
await browser.close();
server.close();
console.log(JSON.stringify({ components: states.length, cards, calls, problems }, null, 1));
process.exit(problems.length ? 1 : 0);
