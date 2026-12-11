// Render every artifact of the built site (_site/) in Chromium, check it, and capture its thumbnail.
//
//   node scripts/render.mjs [--site _site] [--only <id>,<id>] [--no-fail] [--timeout 90] [--retries 1]
//
// For each artifact, served from a local server with the Content-Security-Policy of the build, it fails when:
// - the page, or a worker (DuckDB), logs an error to the console, or throws (CSP violations are errors);
// - a component ends in state "error" or "empty", or is still loading after --timeout seconds;
// - a <score-card> shows no figure;
// - light and dark (scripts/theme_check.mjs): rendered a second time in a browser that prefers dark, the page must be
//   light (its background and its first card), then dark after a click on the light/dark button, and the choice must
//   hold when the page is loaded again.
// Then it captures 1200x750, reduced to 600x375, into artifacts/<id>/thumbnail.png and _site/artifacts/<id>/.
// --no-fail (deploy): report the failures but exit 0 and keep the previous thumbnail of a failing artifact, so
// that an outage of one upstream source does not block the publication of the gallery.

import { chromium } from 'playwright';
import { createServer } from 'node:http';
import { readFile, writeFile, readdir, stat, mkdir } from 'node:fs/promises';
import { join, extname, resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { THEME_CHECK, checkThemeSwitch, themeProblems } from './theme_check.mjs';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const args = process.argv.slice(2);
const opt = (name, dflt) => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : dflt; };
const SITE = resolve(ROOT, opt('--site', '_site'));
const ONLY = opt('--only', '') ? opt('--only').split(',') : null;
const NO_FAIL = args.includes('--no-fail');
const TIMEOUT = Number(opt('--timeout', '90')) * 1000;
const RETRIES = Number(opt('--retries', '1')); // live sources: one more try on a network hiccup
const MAX_THUMB = 300_000;

const TYPES = { '.html': 'text/html; charset=utf-8', '.css': 'text/css', '.js': 'text/javascript', '.json': 'application/json',
  '.png': 'image/png', '.parquet': 'application/octet-stream', '.wasm': 'application/wasm', '.svg': 'image/svg+xml' };

function serve(dir) {
  const server = createServer(async (req, res) => {
    try {
      let path = decodeURIComponent(new URL(req.url, 'http://x').pathname);
      if (path.includes('..')) throw new Error('bad path');
      let file = join(dir, path);
      if ((await stat(file)).isDirectory()) file = join(file, 'index.html');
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
  // Reduce the capture by half with the browser's own high-quality scaling.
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

async function renderOne(browser, base, id, colorScheme = 'light') {
  const problems = [];
  const ctx = await browser.newContext({ viewport: { width: 1200, height: 750 }, deviceScaleFactor: 1, locale: 'en-US', timezoneId: 'Europe/Paris', colorScheme });
  const page = await ctx.newPage();
  const onConsole = where => msg => { if (msg.type() === 'error') problems.push(`console error${where}: ${msg.text().slice(0, 400)}`); };
  page.on('console', onConsole(''));
  page.on('worker', w => { if (typeof w.on === 'function') { try { w.on('console', onConsole(' (worker)')); } catch {} } });
  page.on('pageerror', e => problems.push(`uncaught: ${e.message.slice(0, 400)}`));
  page.on('requestfailed', r => { const f = r.failure()?.errorText || ''; if (!/ERR_ABORTED/.test(f)) problems.push(`request failed: ${r.url().slice(0, 160)} ${f}`); });
  const t0 = Date.now();
  await page.goto(`${base}/artifacts/${id}/`, { waitUntil: 'domcontentloaded' });
  let states = [];
  while (Date.now() - t0 < TIMEOUT) {
    states = await page.evaluate(() => [...document.querySelectorAll('[data-state]')].map(e => [e.tagName.toLowerCase(), e.getAttribute('title') || '', e.dataset.state]));
    if (states.length && states.every(([, , s]) => s !== 'loading' && s !== 'waiting')) break;
    await page.waitForTimeout(250);
  }
  const ms = Date.now() - t0;
  if (!states.length) problems.push('no component rendered (did the library load?)');
  for (const [tag, title, s] of states) {
    if (s === 'loading' || s === 'waiting') problems.push(`<${tag}> "${title}" still ${s} after ${TIMEOUT / 1000}s`);
    if (s === 'error' || s === 'empty') problems.push(`<${tag}> "${title}" ended in state ${s}`);
  }
  const cards = await page.evaluate(() => [...document.querySelectorAll('score-card')].map(e => [e.getAttribute('title') || '', ((e.shadowRoot || e).textContent || '').replace(/\s+/g, ' ').trim()]));
  for (const [title, text] of cards) {
    const value = text.replace(title, '');
    if (!/\d/.test(value)) problems.push(`<score-card> "${title}" shows no figure: "${text.slice(0, 80)}"`);
  }
  if (colorScheme === 'light') {
    problems.push(...themeProblems(await page.evaluate(THEME_CHECK), 'light'));
  } else {
    problems.push(...await checkThemeSwitch(page, undefined, id));
    // The choice holds on the next visit (check_site.mjs checks it across the pages of the gallery)
    await page.reload({ waitUntil: 'load' });
    await page.waitForTimeout(500);
    const again = await page.evaluate(THEME_CHECK);
    if (again.theme !== 'dark') problems.push(`the choice of dark is lost on reload (data-theme="${again.theme}")`);
    problems.push(...themeProblems(again, 'dark', 'after a reload'));
  }
  let thumb = null;
  if (!problems.length && colorScheme === 'light') {
    await page.waitForTimeout(1500); // let the charts finish their animation
    thumb = await shrink(browser, await page.screenshot({ type: 'png' }));
  }
  await ctx.close();
  return { id, ms, components: states.length, problems, thumb };
}

const artifacts = (await readdir(join(SITE, 'artifacts'), { withFileTypes: true }))
  .filter(d => d.isDirectory() && (!ONLY || ONLY.includes(d.name))).map(d => d.name).sort();
if (!artifacts.length) { console.error(`no artifact in ${SITE}/artifacts: build the site first`); process.exit(1); }

const server = await serve(SITE);
const base = `http://127.0.0.1:${server.address().port}`;
const proxy = process.env.HTTPS_PROXY || process.env.https_proxy;
const browser = await chromium.launch(proxy ? { proxy: { server: proxy, bypass: '127.0.0.1,localhost' } } : {});
let failed = 0;
for (const id of artifacts) {
  let r = await renderOne(browser, base, id);
  for (let attempt = 1; r.problems.length && attempt <= RETRIES; attempt++) {
    console.log(`retry ${id}: ${r.problems[0]}`);
    r = await renderOne(browser, base, id);
  }
  if (!r.problems.length) {
    // In a browser that prefers dark: light by default, dark after the switch, page and components together
    let dark = await renderOne(browser, base, id, 'dark');
    for (let attempt = 1; dark.problems.length && attempt <= RETRIES; attempt++) {
      console.log(`retry ${id} (browser in dark mode): ${dark.problems[0]}`);
      dark = await renderOne(browser, base, id, 'dark');
    }
    r.problems.push(...dark.problems.map((p) => `browser in dark mode: ${p}`));
  }
  if (r.problems.length) {
    failed++;
    console.log(`FAIL ${id} (${r.ms} ms, ${r.components} components)`);
    for (const p of r.problems) console.log(`  - ${p}`);
    continue;
  }
  if (r.thumb.length > MAX_THUMB) console.log(`  warning: thumbnail of ${id} is ${Math.round(r.thumb.length / 1000)} KB`);
  for (const dir of [join(ROOT, 'artifacts', id), join(SITE, 'artifacts', id)]) {
    await mkdir(dir, { recursive: true });
    await writeFile(join(dir, 'thumbnail.png'), r.thumb);
  }
  console.log(`ok   ${id} (${r.ms} ms, ${r.components} components, thumbnail ${Math.round(r.thumb.length / 1000)} KB)`);
}
await browser.close();
server.close();
console.log(`${artifacts.length - failed}/${artifacts.length} artifacts rendered without error`);
if (failed && !NO_FAIL) process.exit(1);
