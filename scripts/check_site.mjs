// Smoke test of the built site (_site/, after pagefind): the gallery, its filters, the search, the source pages, the
// navigation without reload of the Host, the width on a phone, and the light/dark switch.
//
//   node scripts/check_site.mjs [--site _site] [--screenshots dir] [--exclude <id>,<id>]
//
// --exclude (ci.yml, pull request labelled needs-mirror): artifacts whose data browsers cannot read until a maintainer
// adds their mirror are not opened (their cards and pages are checked all the same; render.mjs reported them).
//
// Fails on a console error (CSP included) or a problem reported by the Host, a card whose thumbnail does not load, a
// search with no result, a source page that does not list its dashboards, an artifact page without its link to the
// page to download, a navigation that reloads the page or starts DuckDB-WASM and the frame again, or a theme that does
// not hold: in a browser that prefers dark, the gallery is light, turns dark (page and cards) after a click on its
// light/dark button, and the guide (/use-in-claude/), a source page and an artifact opened next are dark too, the
// components of its frame included (scripts/theme_check.mjs). The guide is reached from the header without reload.

import { chromium } from 'playwright';
import { createServer } from 'node:http';
import { fakeApi, noTurnstile } from './test_api.mjs';
import { readFile, stat, readdir, mkdir } from 'node:fs/promises';
import { join, extname, resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { THEME_CHECK, checkThemeSwitch, dashboardFrame, seeTheme, themeProblems } from './theme_check.mjs';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const args = process.argv.slice(2);
const opt = (name, dflt) => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : dflt; };
const SITE = resolve(ROOT, opt('--site', '_site'));
const SHOTS = opt('--screenshots', null);
const EXCLUDE = opt('--exclude', '') ? opt('--exclude').split(',') : [];
const TYPES = { '.html': 'text/html; charset=utf-8', '.css': 'text/css', '.js': 'text/javascript', '.json': 'application/json',
  '.png': 'image/png', '.wasm': 'application/wasm', '.webp': 'image/webp', '.jpg': 'image/jpeg', '.svg': 'image/svg+xml' };

const server = createServer(async (req, res) => {
  if (fakeApi(req, res)) return;  // /api/counts of a site built with the Turnstile site key (test_api.mjs)
  try {
    const path = decodeURIComponent(new URL(req.url, 'http://x').pathname);
    if (path.includes('..')) throw new Error('bad path');
    let file = join(SITE, path);
    if ((await stat(file)).isDirectory()) file = join(file, 'index.html');
    res.writeHead(200, { 'content-type': TYPES[extname(file)] || 'application/octet-stream', 'access-control-allow-origin': '*' });
    res.end(await readFile(file));
  } catch { res.writeHead(404); res.end('not found'); }
});
await new Promise(ok => server.listen(0, '127.0.0.1', ok));
const base = `http://127.0.0.1:${server.address().port}`;

const problems = [];
const proxy = process.env.HTTPS_PROXY || process.env.https_proxy;
const browser = await chromium.launch(proxy ? { proxy: { server: proxy, bypass: '127.0.0.1,localhost' } } : {});
async function open(options = {}) {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 }, ...options });
  // Audience measurement (deploy build only) is never sent from a test
  await ctx.route('https://plausible.io/**', (route) => route.fulfill({ status: 202, contentType: 'text/javascript', body: '' }));
  await noTurnstile(ctx);  // test_api.mjs
  const page = await ctx.newPage();
  page.on('console', m => { if (m.type() === 'error') problems.push(`console error on ${page.url()}: ${m.text().slice(0, 300)}`); });
  page.on('pageerror', e => problems.push(`uncaught on ${page.url()}: ${e.message}`));
  return page;
}
const page = await open();
if (SHOTS) await mkdir(SHOTS, { recursive: true });

// Waits for the components of the frame of the artifact; gives their states
async function frameReady(p, timeout = 90000) {
  const t0 = Date.now();
  let states = [];
  while (Date.now() - t0 < timeout) {
    const frame = await dashboardFrame(p);
    states = frame ? await frame.evaluate(() => [...document.querySelectorAll('[data-state]')].map((e) => e.dataset.state)).catch(() => []) : [];
    if (states.length && states.every((s) => s !== 'loading' && s !== 'waiting')) return states;
    await p.waitForTimeout(250);
  }
  return states;
}

// Gallery
const artifactIds = (await readdir(join(SITE, 'artifacts'), { withFileTypes: true })).filter(d => d.isDirectory()).map(d => d.name);
await page.goto(base + '/', { waitUntil: 'networkidle' });
const cards = await page.$$eval('.card', els => els.map(e => ({
  title: e.querySelector('h3')?.textContent.trim(),
  href: e.querySelector('h3 a')?.getAttribute('href'),
  lang: e.dataset.lang,
  img: (() => { const i = e.querySelector('img'); return i ? i.complete && i.naturalWidth > 0 : false; })(),
})));
if (cards.length !== artifactIds.length) problems.push(`gallery shows ${cards.length} cards for ${artifactIds.length} artifacts`);
for (const c of cards) if (!c.img) problems.push(`thumbnail of "${c.title}" does not load`);
if (SHOTS) await page.screenshot({ path: join(SHOTS, 'gallery.png'), fullPage: true });

// The hero: a capture of a real dashboard (WebP), linked to its page; "Analyze open data from Claude" leads to the guide
// (/use-in-claude/); the address of the connector in #claude too, with its link to the guide
const hero = await page.evaluate(() => {
  const img = document.querySelector('.hero .shot .light img');
  return { href: document.querySelector('.hero a.shot')?.getAttribute('href'), loaded: Boolean(img?.complete && img.naturalWidth),
    src: img?.currentSrc || '', connector: document.querySelector('#claude #oda-mcp-url')?.value || '',
    cta: document.querySelector('.hero .cta a.btn')?.getAttribute('href'), guide: Boolean(document.querySelector('#claude a[href="/use-in-claude/"]')) };
});
if (hero.cta !== '/use-in-claude/') problems.push(`the first button of the hero leads to ${hero.cta}, not to /use-in-claude/`);
if (!hero.guide) problems.push('no link to the guide (/use-in-claude/) in "Use it in Claude" (#claude)');
if (!hero.loaded || !hero.src.endsWith('.webp')) problems.push(`the capture of the hero does not load as WebP: ${hero.src}`);
if (!hero.href || !artifactIds.includes(hero.href.split('/')[2])) problems.push(`the capture of the hero links to ${hero.href}, not to an artifact`);
if (!hero.connector.endsWith('/mcp')) problems.push('no address of the connector in "Use it in Claude" (#claude)');

// Search: a word of a source title, then the source filter
await page.waitForSelector('.pagefind-ui__search-input', { timeout: 15000 }).catch(() => problems.push('no search box (Pagefind)'));
await page.fill('.pagefind-ui__search-input', 'CO2').catch(() => {});
await page.waitForSelector('.pagefind-ui__result', { timeout: 15000 }).catch(() => {});
const results = await page.$$eval('.pagefind-ui__result-title', els => els.map(e => e.textContent.trim()));
if (!results.length) problems.push('search for "CO2" returns no result');
const filters = await page.$$eval('.pagefind-ui__filter-name', els => els.map(e => e.textContent.trim()));
if (!filters.some(f => /source/i.test(f))) problems.push(`no "source" filter in the search (filters: ${filters.join(', ')})`);
if (SHOTS) await page.screenshot({ path: join(SHOTS, 'search.png'), fullPage: false });
console.log(`search "CO2": ${results.length} results (${results.slice(0, 4).join(' | ')}); filters: ${filters.join(', ')}`);

// Filters of the gallery: a language, then a topic, then all again (no request: host.js hides the other cards)
const visible = () => page.$$eval('[data-oda-cards] .card', (els) => els.filter((e) => !e.hidden && e.offsetParent).length);
const french = cards.filter((c) => c.lang === 'fr').length;
await page.click('[data-oda-filter="lang"][data-value="fr"]').catch(() => problems.push('no language filter on the gallery'));
if ((await visible()) !== french) problems.push(`language filter "fr": ${await visible()} cards shown for ${french} French dashboards`);
const topic = await page.$eval('[data-oda-filter="topic"]:not([data-value=""])', (b) => b.dataset.value).catch(() => null);
if (!topic) problems.push('no topic filter on the gallery');
else {
  await page.click('[data-oda-filter="lang"][data-value=""]');
  await page.click(`[data-oda-filter="topic"][data-value="${topic}"]`);
  const expected = await page.$$eval('[data-oda-cards] .card', (els, t) => els.filter((e) => e.dataset.topics.split(' ').includes(t)).length, topic);
  if ((await visible()) !== expected || !expected) problems.push(`topic filter "${topic}": ${await visible()} cards shown, ${expected} expected`);
  const count = await page.$eval('[data-oda-count]', (e) => e.textContent);
  if (!count.startsWith(String(expected))) problems.push(`topic filter "${topic}": the count says "${count}"`);
  await page.click('[data-oda-filter="topic"][data-value=""]');
}
if ((await visible()) !== cards.length) problems.push(`back to all filters: ${await visible()} cards shown for ${cards.length}`);

// Navigation without reload: two artifacts of the same language, one after the other, and back to the gallery. The
// page is never reloaded, DuckDB-WASM is downloaded once, and the second artifact is loaded by the same embedded
// dashboard (dashboard.load). Since BI Components 1.18.0, load() puts another dashboard in a new frame, which replaces
// the previous one: one frame in #oda-stage, the one of the dashboard.
const byLang = {};
const openable = cards.filter((c) => !EXCLUDE.some((id) => c.href === `/artifacts/${id}/`));
for (const c of openable) (byLang[c.lang] ||= []).push(c);
const pair = [byLang.en, ...Object.values(byLang)].find((list) => list?.length >= 2) || openable.slice(0, 2);
const nav = await open();
const wasm = [];
nav.on('request', (r) => { if (r.method() !== 'HEAD' && /@duckdb\/duckdb-wasm@[^/]+\/dist\/[^/]+\.wasm$/.test(r.url())) wasm.push(r.url()); });
await nav.goto(base + '/', { waitUntil: 'load' });
await nav.evaluate(() => { window.__sameDocument = true; });
await nav.click(`.card h3 a[href="${pair[0].href}"]`);
await nav.waitForURL(`**${pair[0].href}`);
let states = await frameReady(nav);
if (!states.length || states.some((s) => s !== 'ready')) problems.push(`navigation to ${pair[0].href}: components ${states.join(', ') || 'none'}`);
const download = await nav.$eval('a[data-oda-download]', (a) => [a.getAttribute('href'), a.hasAttribute('download')]).catch(() => null);
if (!download || !download[1]) problems.push(`${pair[0].href}: no link "download the HTML"`);
else {
  const response = await nav.request.get(base + download[0]);
  if (!response.ok() || !(await response.text()).includes('bi-components.js')) problems.push(`${download[0]}: not a page with bi-components.js`);
}
if (SHOTS) await nav.screenshot({ path: join(SHOTS, 'artifact.png'), fullPage: true });
await nav.evaluate(() => { window.__dashboard = window.odaHost.dashboard; });
await nav.goBack();
await nav.waitForURL(`${base}/`);
await nav.waitForSelector('.card');
if (!(await nav.isHidden('#oda-stage'))) problems.push('the frame of the artifact stays visible on the gallery');
await nav.click(`.card h3 a[href="${pair[1].href}"]`);
await nav.waitForURL(`**${pair[1].href}`);
states = await frameReady(nav);
if (!states.length || states.some((s) => s !== 'ready')) problems.push(`navigation to ${pair[1].href}: components ${states.join(', ') || 'none'}`);
const kept = await nav.evaluate(() => ({ starts: window.odaHost.engine.starts, same: window.__sameDocument === true, embed: window.__dashboard === window.odaHost.dashboard, frames: [...document.querySelectorAll('#oda-stage iframe')].map((f) => f === window.odaHost.dashboard.iframe), title: document.title }));
if (kept.starts !== 1) problems.push(`DuckDB-WASM started ${kept.starts} times for two artifacts (expected once)`);
if (!kept.same) problems.push('following a link of the site reloaded the page (no navigation without reload)');
if (!kept.embed) problems.push(`${pair[1].href}: a new embedDashboard instead of the same one (dashboard.load)`);
if (kept.frames.length !== 1 || !kept.frames[0]) problems.push(`${pair[1].href}: ${kept.frames.length} frame(s) in #oda-stage, expected the one of the dashboard`);
if (!kept.title.includes(pair[1].title)) problems.push(`the title of the page was not updated: "${kept.title}"`);
if (wasm.length !== 1) problems.push(`DuckDB-WASM downloaded ${wasm.length} times for two artifacts (expected once): ${wasm.join(', ')}`);
problems.push(...(await nav.evaluate(() => window.odaHost.problems.map((p) => `Host: ${p.kind} in ${p.artifact}: ${p.message}`))));
console.log(`navigation: ${pair[0].href} then ${pair[1].href} in the same document and dashboard, DuckDB-WASM downloaded ${wasm.length} time(s)`);
await nav.context().close();

// The guide to the connector, reached without reload from the header: the address and its Copy button, the official
// documentation of Claude, the capture of a dashboard
const guide = await open();
await guide.goto(base + '/', { waitUntil: 'load' });
await guide.evaluate(() => { window.__sameDocument = true; });
await guide.click('header.site nav a[href="/use-in-claude/"]');
await guide.waitForURL('**/use-in-claude/');
await guide.waitForSelector('#oda-mcp-url');
await guide.evaluate(() => document.querySelector('.guide-shot.dash')?.scrollIntoView());  // its images are lazy
await guide.waitForFunction(() => [...document.querySelectorAll('.guide-shot.dash img.light')].every((i) => i.complete && i.naturalWidth), null, { timeout: 10000 })
  .catch(() => problems.push('/use-in-claude/: the capture of a dashboard does not load'));
const seen = await guide.evaluate(() => ({ same: window.__sameDocument === true, url: document.querySelector('#oda-mcp-url')?.value || '',
  current: document.querySelector('header.site nav a[aria-current="page"]')?.getAttribute('href'),
  help: Boolean(document.querySelector('a[href^="https://support.claude.com/"]')), title: document.title,
  shots: [...document.querySelectorAll('.guide-shot img')].filter((i) => !i.closest('.dash')).map((i) => i.getAttribute('src')) }));
if (!seen.same) problems.push('the link "Use in Claude" of the header reloaded the page');
if (!seen.url.endsWith('/mcp')) problems.push('/use-in-claude/: no address of the connector');
if (seen.current !== '/use-in-claude/') problems.push(`/use-in-claude/: the header marks ${seen.current} as the current page`);
if (!seen.help) problems.push('/use-in-claude/: no link to the documentation of Claude');
for (const src of seen.shots) {
  const response = await guide.request.get(base + src);
  if (!response.ok()) problems.push(`/use-in-claude/: the capture ${src} does not load`);
}
if (SHOTS) await guide.screenshot({ path: join(SHOTS, 'use-in-claude.png'), fullPage: true });
console.log(`guide: ${seen.title}, ${seen.shots.length} capture(s) of Claude or GitHub`);
await guide.context().close();

// The source pages: each lists exactly the dashboards that read it (catalog.json), none for a source added alone
const catalog = JSON.parse(await readFile(join(SITE, 'catalog.json'), 'utf8'));
const sourceDirs = (await readdir(join(SITE, 'sources'), { withFileTypes: true })).filter(d => d.isDirectory()).map(d => d.name);
for (const sid of sourceDirs) {
  await page.goto(`${base}/sources/${sid}/`, { waitUntil: 'load' });
  const listed = await page.$$eval('.card', els => els.map(e => e.dataset.id).sort().join(', '));
  const expected = catalog.artifacts.filter(a => (a.sources || []).includes(sid))
    .map(a => new URL(a.url).pathname.split('/')[2]).sort().join(', ');
  const licence = await page.$eval('dl.facts', e => e.textContent.includes('Licence'));
  if (listed !== expected) problems.push(`source page ${sid} lists [${listed}], its dashboards are [${expected}]`);
  if (!licence) problems.push(`source page ${sid} shows no licence`);
}
if (SHOTS && sourceDirs.length) {
  await page.goto(`${base}/sources/${sourceDirs[0]}/`, { waitUntil: 'networkidle' });
  await page.screenshot({ path: join(SHOTS, 'source.png'), fullPage: true });
}

// On a phone (360 px), no page scrolls sideways
const phone = await open({ viewport: { width: 360, height: 800 }, isMobile: true, hasTouch: true });
for (const path of ['/', '/sources/', '/use-in-claude/', ...sourceDirs.slice(0, 1).map((sid) => `/sources/${sid}/`)]) {
  await phone.goto(base + path, { waitUntil: 'load' });
  const width = await phone.evaluate(() => document.documentElement.scrollWidth);
  if (width > 360) problems.push(`${path} scrolls sideways on a phone: ${width} px wide for 360`);
}
await phone.context().close();

// Light by default whatever the browser prefers, dark after the switch, and the choice kept from page to page
const themed = await open({ colorScheme: 'dark' });
await themed.goto(base + '/', { waitUntil: 'load' });
problems.push(...await checkThemeSwitch(themed, '.card', 'gallery'));
await themed.waitForFunction(() => { const i = document.querySelector('.hero .shot .dark img'); return i && i.complete && i.naturalWidth > 0; }, null, { timeout: 10000 })
  .catch(() => problems.push('the dark capture of the hero is not shown in dark mode'));
if (await themed.isVisible('.hero .shot .light img')) problems.push('the light capture of the hero stays visible in dark mode');
if (SHOTS) await themed.screenshot({ path: join(SHOTS, 'gallery-dark.png'), fullPage: false });
await themed.goto(`${base}/use-in-claude/`, { waitUntil: 'load' });
problems.push(...themeProblems(await themed.evaluate(THEME_CHECK, '.asks li'), 'dark', 'the guide after the switch'));
await themed.evaluate(() => document.querySelector('.guide-shot.dash')?.scrollIntoView());
await themed.waitForFunction(() => { const i = document.querySelector('.guide-shot.dash img.dark'); return i && i.complete && i.naturalWidth > 0 && i.offsetParent; }, null, { timeout: 10000 })
  .catch(() => problems.push('/use-in-claude/: the dark capture of a dashboard is not shown in dark mode'));
if (sourceDirs.length) {
  await themed.goto(`${base}/sources/${sourceDirs[0]}/`, { waitUntil: 'load' });
  problems.push(...themeProblems(await themed.evaluate(THEME_CHECK, '.card'), 'dark', 'a source page after the switch'));
}
if (artifactIds.some((id) => !EXCLUDE.includes(id))) {
  const id = artifactIds.find((id) => !EXCLUDE.includes(id));
  await themed.goto(`${base}/artifacts/${id}/`, { waitUntil: 'load' });
  await frameReady(themed);
  await themed.waitForTimeout(500);
  problems.push(...themeProblems(await seeTheme(themed), 'dark', `artifact ${id} after the switch`));
  if (SHOTS) await themed.screenshot({ path: join(SHOTS, 'artifact-dark.png'), fullPage: false });
  await themed.click('[data-oda-theme-toggle]');  // and back to light, the frame without reloading
  await themed.waitForTimeout(600);
  const back = await themed.evaluate(() => [document.documentElement.getAttribute('data-theme'), localStorage.getItem('oda-theme')]);
  if (back.join() !== 'light,light') problems.push(`the button does not switch artifact ${id} back to light: ${back}`);
  problems.push(...themeProblems(await seeTheme(themed), 'light', `artifact ${id} back to light`));
}
await themed.context().close();

await browser.close();
server.close();
for (const p of problems) console.log(`FAIL ${p}`);
console.log(`site checked: ${cards.length} cards, ${sourceDirs.length} source pages, ${problems.length} problem(s)`);
process.exit(problems.length ? 1 : 0);
