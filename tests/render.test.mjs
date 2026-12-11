// Tests of scripts/render.mjs and of the sandbox, on the fixtures of tests/fixtures/artifacts (never published):
//
//   node --test tests/render.test.mjs        (after npm ci and npx playwright install chromium)
//
// - render.mjs fails on an artifact whose query the Host refuses (a function outside the safe list), on a table the
//   artifact does not declare, and on a script that throws, and says which component and the exact error, in its
//   output and in the Markdown of $GITHUB_STEP_SUMMARY;
// - a script of an artifact runs (inline), but in its sandboxed frame: no network, no access to the page of the site.
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { createServer } from 'node:http';
import { mkdtempSync, readFileSync, rmSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve, dirname, extname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const WORK = mkdtempSync(join(tmpdir(), 'oda-render-'));
const SITE = join(WORK, 'site');

before(() => {
  execFileSync(process.env.PYTHON || 'python', ['scripts/build_site.py', '--artifacts', 'tests/fixtures/artifacts', '--out', SITE], { cwd: ROOT, stdio: 'inherit' });
});
after(() => rmSync(WORK, { recursive: true, force: true }));

function render(id) {
  const summary = join(WORK, `${id}.md`);
  const run = spawnSync(process.execPath, ['scripts/render.mjs', '--site', SITE, '--only', id, '--retries', '0', '--no-download', '--timeout', '60'],
    { cwd: ROOT, encoding: 'utf8', env: { ...process.env, GITHUB_STEP_SUMMARY: summary } });
  let markdown = '';
  try { markdown = readFileSync(summary, 'utf8'); } catch { /* none */ }
  return { status: run.status, out: run.stdout + run.stderr, markdown };
}

test('a query refused by the Host (a function outside the safe list) fails, with the component and the error', () => {
  const { status, out, markdown } = render('refused-function');
  assert.equal(status, 1, out);
  assert.match(out, /FAIL refused-function/);
  assert.match(out, /<score-card> "Refused function" ended in state error: Forbidden function "md5" in expression: max\(md5\(country\)\)/);
  assert.match(out, /Host: query refused: table co2, measure max\(md5\(country\)\)/);
  assert.match(markdown, /refused-function/);
  assert.match(markdown, /Forbidden function "md5"/);
});

test('a table the artifact does not declare fails, with the component and the error', () => {
  const { status, out, markdown } = render('unknown-table');
  assert.equal(status, 1, out);
  assert.match(out, /<score-card> "Unknown table" ended in state error: Table "nope" is not available: the dashboard declares "co2"/);
  assert.match(markdown, /Table "nope" is not available/);
});

test('a script of the artifact that throws fails', () => {
  const { status, out } = render('script-error');
  assert.equal(status, 1, out);
  assert.match(out, /boom from the artifact/);
});

const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.parquet': 'application/octet-stream' };

test('a script of an artifact runs in its sandbox: no network, no access to the page of the site', async () => {
  const server = createServer((req, res) => {
    try {
      let file = join(SITE, decodeURIComponent(new URL(req.url, 'http://x').pathname));
      if (statSync(file).isDirectory()) file = join(file, 'index.html');
      res.writeHead(200, { 'content-type': TYPES[extname(file)] || 'application/octet-stream' });
      res.end(readFileSync(file));
    } catch { res.writeHead(404); res.end(); }
  });
  await new Promise((ok) => server.listen(0, '127.0.0.1', ok));
  const proxy = process.env.HTTPS_PROXY || process.env.https_proxy;
  const browser = await chromium.launch(proxy ? { proxy: { server: proxy, bypass: '127.0.0.1,localhost' } } : {});
  try {
    const page = await browser.newPage();
    const requests = [];
    page.on('request', (r) => requests.push(r.url()));
    await page.goto(`http://127.0.0.1:${server.address().port}/artifacts/sandbox-probe/`);
    let probe = null;
    for (let i = 0; i < 120 && !probe; i++) {
      for (const frame of page.frames()) {
        const text = await frame.evaluate(() => document.getElementById('probe')?.textContent).catch(() => null);
        if (text && text !== 'running') probe = JSON.parse(text);
      }
      if (!probe) await page.waitForTimeout(250);
    }
    assert.ok(probe, 'the inline script of the artifact did not run');
    assert.equal(probe.inline, true);
    assert.equal(probe.fetch, 'blocked', 'fetch to another site');
    assert.equal(probe.fetchSite, 'blocked', 'fetch to the site itself');
    assert.equal(probe.parent, 'blocked', 'window.parent.document');
    assert.equal(probe.top, 'blocked', 'window.top.location');
    assert.equal(probe.storage, 'blocked', 'localStorage of an opaque origin');
    assert.ok(!requests.some((url) => url.startsWith('https://example.org')), 'a request left the frame');
    // The page of the site is untouched, and the component of the artifact still got its figure through the Host
    assert.equal(await page.evaluate(() => typeof window.odaHost), 'object');
  } finally {
    await browser.close();
    server.close();
  }
});
