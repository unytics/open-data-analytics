// Render every artifact of the built site (_site/) in Chromium, check it, and capture its thumbnail.
//
//   node scripts/render.mjs [--site _site] [--only <id>,<id>] [--no-fail] [--timeout 90] [--retries 1] [--no-download]
//
// Each artifact is shown as the reader sees it: the page /artifacts/<id>/ of the site, whose Host (assets/host.js)
// puts the fragment in the sandboxed frame of embedDashboard and answers its queries with DuckDB-WASM. It fails when:
// - a component of the frame ends in state "error" or "empty", or is still loading after --timeout seconds: the
//   message gives its tag, its title and the exact text of its error (a query refused by validateTableSpec, a table
//   the artifact does not declare, a file that cannot be read...);
// - the Host reports a problem (window.odaHost.problems): a <source-table> that cannot be loaded, a query refused,
//   a script of the artifact that throws;
// - any frame of the page (the page, the frames of embedDashboard) or a worker (DuckDB) logs an error to the console,
//   or throws; a request fails (CSP violations are console errors);
// - a <score-card> shows no figure;
// - light and dark (scripts/theme_check.mjs): rendered a second time in a browser that prefers dark, the page and the
//   components of the frame must be light, then dark after a click on the light/dark button, and the choice must hold
//   when the page is loaded again;
// - the page to download (/artifacts/<id>/<id>.html, a page of its own) shows an error (--no-download skips it).
// Then it captures the frame at 1200 px wide, reduced to 600x375, into artifacts/<id>/thumbnail.png (when the artifact
// is one of the repository) and _site/artifacts/<id>/, and writes the key figures read from the frame (its text, the
// values of its score cards, the summaries of its charts, the first rows of its tables: scripts/key_figures.mjs) into
// _site/artifacts/<id>/index.html, in place of the text version of the build. An artifact that fails keeps its text
// version, without figures.
// The failures are also written as Markdown to $GITHUB_STEP_SUMMARY, when it is set (GitHub Actions).
// --no-fail (deploy): report the failures but exit 0 and keep the previous thumbnail of a failing artifact (the image
// of the site, og-image.png, for one that has none yet), so that an outage of one upstream source does not block the
// publication of the gallery.

import { chromium } from 'playwright';
import { createServer } from 'node:http';
import { fakeApi, noTurnstile } from './test_api.mjs';
import { readFile, writeFile, readdir, stat, mkdir, appendFile, access, copyFile } from 'node:fs/promises';
import { join, extname, resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { checkThemeSwitch, dashboardFrame, seeTheme, themeProblems } from './theme_check.mjs';
import { EXTRACT, MAX_ROWS, injectKeyFigures, keyFiguresHtml, pageInfo } from './key_figures.mjs';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const SITE_URL = 'https://opendata.unytics.io';
const args = process.argv.slice(2);
const opt = (name, dflt) => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : dflt; };
const SITE = resolve(ROOT, opt('--site', '_site'));
const ONLY = opt('--only', '') ? opt('--only').split(',') : null;
const NO_FAIL = args.includes('--no-fail');
const DOWNLOAD = !args.includes('--no-download');
const TIMEOUT = Number(opt('--timeout', '90')) * 1000;
const RETRIES = Number(opt('--retries', '1')); // live sources: one more try on a network hiccup
const MAX_THUMB = 300_000;

const TYPES = { '.html': 'text/html; charset=utf-8', '.css': 'text/css', '.js': 'text/javascript', '.json': 'application/json',
  '.png': 'image/png', '.parquet': 'application/octet-stream', '.wasm': 'application/wasm', '.svg': 'image/svg+xml' };

async function fileFor(dir, urlPath) {
  const path = decodeURIComponent(urlPath);
  if (path.includes('..')) throw new Error('bad path');
  let file = join(dir, path);
  if ((await stat(file)).isDirectory()) file = join(file, 'index.html');
  return file;
}

function serve(dir) {
  const server = createServer(async (req, res) => {
    if (fakeApi(req, res)) return;  // /api/counts of a site built with the Turnstile site key (test_api.mjs)
    try {
      const file = await fileFor(dir, new URL(req.url, 'http://x').pathname);
      const body = await readFile(file);
      // Like GitHub Pages: CORS open on every file.
      res.writeHead(200, { 'content-type': TYPES[extname(file)] || 'application/octet-stream', 'access-control-allow-origin': '*' });
      res.end(body);
    } catch {
      res.writeHead(404, { 'content-type': 'text/plain' });
      res.end('not found');
    }
  });
  return new Promise(ok => server.listen(0, '127.0.0.1', () => ok(server)));
}

async function shrink(browser, png) {
  // Reduce the capture with the browser's own high-quality scaling.
  const page = await browser.newPage({ viewport: { width: 600, height: 375 } });
  const dataUrl = await page.evaluate(async b64 => {
    const img = new Image();
    img.src = 'data:image/png;base64,' + b64;
    await img.decode();
    const c = document.createElement('canvas');
    c.width = 600; c.height = 375;
    const ctx = c.getContext('2d');
    ctx.imageSmoothingEnabled = true; ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(img, 0, 0, 600, 375);
    return c.toDataURL('image/png');
  }, png.toString('base64'));
  await page.close();
  return Buffer.from(dataUrl.split(',')[1], 'base64');
}

// The components of a document: [tag, title, state, text of its error]
const COMPONENTS = () => [...document.querySelectorAll('[data-state]')].map((e) => {
  const root = e.shadowRoot || e;
  const error = root.querySelector('.bic-error, [role="alert"], .problem');
  return [e.tagName.toLowerCase(), e.getAttribute('title') || e.getAttribute('label') || e.getAttribute('dimension') || '',
    e.dataset.state, (error?.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 500)];
});
const SCORE_CARDS = () => [...document.querySelectorAll('score-card')].map(e => [e.getAttribute('title') || '', ((e.shadowRoot || e).textContent || '').replace(/\s+/g, ' ').trim()]);

// Audience measurement (Plausible, written by the deploy build only) is never sent from a test: answered empty here;
// nor Turnstile (test_api.mjs)
const quiet = (ctx) => Promise.all([
  ctx.route('https://plausible.io/**', (route) => route.fulfill({ status: 202, contentType: 'text/javascript', body: '' })),
  noTurnstile(ctx),
]);

// Listens to the page, its frames and its workers: console errors, uncaught errors, failed requests
function listen(page, problems) {
  const where = (msg) => {
    const url = msg.location?.()?.url || '';
    return url === 'about:srcdoc' ? ' in the frame of the artifact' : url.startsWith('blob:') ? ' in a worker' : '';
  };
  page.on('console', (msg) => {
    // The Host's own reports are read from window.odaHost.problems, with their kind
    if (msg.type() === 'error' && !msg.text().startsWith('[open-data-analytics]')) problems.push(`console error${where(msg)}: ${msg.text().slice(0, 500)}`);
  });
  page.on('worker', (w) => { try { w.on('console', (msg) => { if (msg.type() === 'error') problems.push(`console error in a worker: ${msg.text().slice(0, 500)}`); }); } catch { /* older Playwright */ } });
  page.on('pageerror', (e) => problems.push(`uncaught: ${e.message.slice(0, 500)}`));
  page.on('requestfailed', (r) => { const f = r.failure()?.errorText || ''; if (!/ERR_ABORTED/.test(f)) problems.push(`request failed: ${r.url().slice(0, 160)} ${f}`); });
}

// Waits until every component of `frame()` is settled; gives what it saw
async function settle(page, frame, t0) {
  let states = [];
  let target = null;
  while (Date.now() - t0 < TIMEOUT) {
    target = await frame();
    if (target) {
      try { states = await target.evaluate(COMPONENTS); } catch { states = []; }
      if (states.length && states.every(([, , s]) => s !== 'loading' && s !== 'waiting')) break;
    }
    await page.waitForTimeout(250);
  }
  return { states, target };
}

function componentProblems(states, cards) {
  const problems = [];
  if (!states.length) problems.push('no component rendered (did the frame of the artifact load?)');
  for (const [tag, title, s, error] of states) {
    if (s === 'loading' || s === 'waiting') problems.push(`<${tag}> "${title}" still ${s} after ${TIMEOUT / 1000}s`);
    if (s === 'error' || s === 'empty') problems.push(`<${tag}> "${title}" ended in state ${s}${error ? `: ${error}` : ''}`);
  }
  for (const [title, text] of cards) {
    const value = text.replace(title, '');
    if (!/\d/.test(value)) problems.push(`<score-card> "${title}" shows no figure: "${text.slice(0, 80)}"`);
  }
  return problems;
}

async function hostProblems(page) {
  const seen = await page.evaluate(() => (window.odaHost ? window.odaHost.problems.map((p) => `${p.kind}: ${p.message}`) : null)).catch(() => null);
  return seen === null ? ['the Host of the site did not start (window.odaHost is missing)'] : seen.map((p) => `Host: ${p}`);
}

async function renderOne(browser, base, id, colorScheme = 'light') {
  const problems = [];
  const ctx = await browser.newContext({ viewport: { width: 1200, height: 750 }, deviceScaleFactor: 1, locale: 'en-US', timezoneId: 'Europe/Paris', colorScheme });
  await quiet(ctx);
  const page = await ctx.newPage();
  listen(page, problems);
  const t0 = Date.now();
  await page.goto(`${base}/artifacts/${id}/`, { waitUntil: 'domcontentloaded' });
  const { states, target } = await settle(page, () => dashboardFrame(page), t0);
  const ms = Date.now() - t0;
  const cards = target ? await target.evaluate(SCORE_CARDS).catch(() => []) : [];
  problems.push(...componentProblems(states, cards));
  await page.waitForTimeout(300);  // an error reported just after the last answer
  problems.push(...await hostProblems(page));
  if (colorScheme === 'light') {
    problems.push(...themeProblems(await seeTheme(page), 'light'));
  } else {
    problems.push(...await checkThemeSwitch(page, undefined, id));
    // The choice holds on the next visit (check_site.mjs checks it across the pages of the gallery)
    await page.reload({ waitUntil: 'domcontentloaded' });
    await settle(page, () => dashboardFrame(page), Date.now());
    await page.waitForTimeout(500);
    const again = await seeTheme(page);
    if (again.theme !== 'dark') problems.push(`the choice of dark is lost on reload (data-theme="${again.theme}")`);
    problems.push(...themeProblems(again, 'dark', 'after a reload'));
  }
  let thumb = null;
  let figures = null;
  if (!problems.length && colorScheme === 'light') {
    figures = await target.evaluate(EXTRACT, MAX_ROWS).catch(() => null);
    await page.waitForTimeout(1500); // let the charts finish their animation
    const box = await page.locator('#oda-stage').boundingBox();
    const width = Math.min(1200, Math.round(box.width));
    const clip = { x: Math.round(box.x), y: Math.round(box.y), width, height: Math.round(width * 375 / 600) };
    thumb = await shrink(browser, await page.screenshot({ type: 'png', fullPage: true, clip }));
  }
  await ctx.close();
  return { id, ms, components: states.length, problems, thumb, figures };
}

// The page to download: a page of its own (bi-components.js, DuckDB-WASM in the page). Its mirrors are read from
// https://opendata.unytics.io/data/, served here from the built site.
async function renderDownload(browser, base, id) {
  const problems = [];
  const ctx = await browser.newContext({ viewport: { width: 1200, height: 750 }, locale: 'en-US', timezoneId: 'Europe/Paris' });
  await ctx.route(`${SITE_URL}/**`, async (route) => {
    try {
      const file = await fileFor(SITE, new URL(route.request().url()).pathname);
      await route.fulfill({ status: 200, body: await readFile(file), headers: { 'content-type': TYPES[extname(file)] || 'application/octet-stream', 'access-control-allow-origin': '*' } });
    } catch { await route.fulfill({ status: 404, body: 'not found' }); }
  });
  await quiet(ctx);
  const page = await ctx.newPage();
  listen(page, problems);
  const t0 = Date.now();
  await page.goto(`${base}/artifacts/${id}/${id}.html`, { waitUntil: 'domcontentloaded' });
  const { states, target } = await settle(page, async () => page.mainFrame(), t0);
  problems.push(...componentProblems(states, target ? await target.evaluate(SCORE_CARDS).catch(() => []) : []));
  await ctx.close();
  return problems.map((p) => `page to download: ${p}`);
}

async function withRetries(label, run, failed) {
  let result = await run();
  for (let attempt = 1; failed(result) && attempt <= RETRIES; attempt++) {
    console.log(`retry ${label}`);
    result = await run();
  }
  return result;
}

async function summary(results) {
  if (!process.env.GITHUB_STEP_SUMMARY) return;
  const failed = results.filter((r) => r.problems.length);
  const lines = [`### Rendering of the artifacts: ${results.length - failed.length}/${results.length} without error`, ''];
  for (const r of failed) {
    lines.push(`<details open><summary><b>${r.id}</b>: ${r.problems.length} problem(s)</summary>`, '');
    for (const p of r.problems) lines.push(`- ${p.replace(/[<>]/g, (c) => (c === '<' ? '&lt;' : '&gt;'))}`);
    lines.push('', '</details>', '');
  }
  if (failed.length && NO_FAIL) lines.push('_--no-fail: the committed thumbnails of these artifacts were kept (the image of the site for one that has none)._', '');
  await appendFile(process.env.GITHUB_STEP_SUMMARY, lines.join('\n') + '\n');
}

// The key figures of an artifact rendered without error, into its page of the built site
async function writeKeyFigures(id, figures) {
  const file = join(SITE, 'artifacts', id, 'index.html');
  const page = await readFile(file, 'utf8').catch(() => '');
  const info = pageInfo(page);
  const section = info && figures ? keyFiguresHtml(figures, { lang: info.lang, sources: info.sources }) : null;
  const written = section ? injectKeyFigures(page, section) : null;
  if (!written) return 'no key figures: the text version is kept';
  await writeFile(file, written);
  const count = (kind) => figures.filter((f) => f.kind === kind).length;
  return `key figures: ${count('kpi')} values, ${count('chart')} charts, ${count('table')} tables`;
}

const artifacts = (await readdir(join(SITE, 'artifacts'), { withFileTypes: true }))
  .filter(d => d.isDirectory() && (!ONLY || ONLY.includes(d.name))).map(d => d.name).sort();
if (!artifacts.length) { console.error(`no artifact in ${SITE}/artifacts: build the site first`); process.exit(1); }

const server = await serve(SITE);
const base = `http://127.0.0.1:${server.address().port}`;
const proxy = process.env.HTTPS_PROXY || process.env.https_proxy;
const browser = await chromium.launch(proxy ? { proxy: { server: proxy, bypass: '127.0.0.1,localhost' } } : {});
const results = [];
for (const id of artifacts) {
  const r = await withRetries(id, () => renderOne(browser, base, id), (x) => x.problems.length);
  if (!r.problems.length) {
    // In a browser that prefers dark: light by default, dark after the switch, page and components together
    const dark = await withRetries(`${id} (browser in dark mode)`, () => renderOne(browser, base, id, 'dark'), (x) => x.problems.length);
    r.problems.push(...dark.problems.map((p) => `browser in dark mode: ${p}`));
  }
  if (!r.problems.length && DOWNLOAD) {
    r.problems.push(...await withRetries(`${id} (page to download)`, () => renderDownload(browser, base, id), (x) => x.length));
  }
  results.push(r);
  if (r.problems.length) {
    console.log(`FAIL ${id} (${r.ms} ms, ${r.components} components)`);
    for (const p of r.problems) console.log(`  - ${p}`);
    // --no-fail (deploy): keep the committed thumbnail the build copied; an artifact that has none yet (just merged
    // from a pull request of save_artifact) gets the image of the site, so its card, og:image and JSON-LD never
    // point to a missing file. The next deployment captures the real one.
    const thumb = join(SITE, 'artifacts', id, 'thumbnail.png');
    if (NO_FAIL && !await access(thumb).then(() => true, () => false)) {
      await copyFile(join(SITE, 'og-image.png'), thumb);
      console.log(`  no thumbnail yet: ${id} gets the image of the site`);
    }
    continue;
  }
  if (r.thumb.length > MAX_THUMB) console.log(`  warning: thumbnail of ${id} is ${Math.round(r.thumb.length / 1000)} KB`);
  const dirs = [join(SITE, 'artifacts', id)];
  if (await access(join(ROOT, 'artifacts', id, 'dashboard.html')).then(() => true, () => false)) dirs.push(join(ROOT, 'artifacts', id));
  for (const dir of dirs) {
    await mkdir(dir, { recursive: true });
    await writeFile(join(dir, 'thumbnail.png'), r.thumb);
  }
  const figures = await writeKeyFigures(id, r.figures);
  console.log(`ok   ${id} (${r.ms} ms, ${r.components} components, thumbnail ${Math.round(r.thumb.length / 1000)} KB, ${figures})`);
}
await browser.close();
server.close();
await summary(results);
const failed = results.filter((r) => r.problems.length).length;
console.log(`${artifacts.length - failed}/${artifacts.length} artifacts rendered without error`);
if (failed && !NO_FAIL) process.exit(1);
