// Smoke test of the built site (_site/, after pagefind): the gallery, the search and a source page.
//
//   node scripts/check_site.mjs [--site _site] [--screenshots dir]
//
// Fails on a console error (CSP included), a card whose thumbnail does not load, a search with no result,
// a source page that does not list its dashboards, or a theme that does not hold: in a browser that prefers dark,
// the gallery is light, turns dark (page and cards) after a click on its light/dark button, and a source page and
// an artifact opened next are dark too (scripts/theme_check.mjs).

import { chromium } from 'playwright';
import { createServer } from 'node:http';
import { readFile, stat, readdir, mkdir } from 'node:fs/promises';
import { join, extname, resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { THEME_CHECK, checkThemeSwitch, themeProblems } from './theme_check.mjs';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const args = process.argv.slice(2);
const opt = (name, dflt) => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : dflt; };
const SITE = resolve(ROOT, opt('--site', '_site'));
const SHOTS = opt('--screenshots', null);
const TYPES = { '.html': 'text/html; charset=utf-8', '.css': 'text/css', '.js': 'text/javascript', '.json': 'application/json',
  '.png': 'image/png', '.wasm': 'application/wasm' };

const server = createServer(async (req, res) => {
  try {
    const path = decodeURIComponent(new URL(req.url, 'http://x').pathname);
    if (path.includes('..')) throw new Error('bad path');
    let file = join(SITE, path);
    if ((await stat(file)).isDirectory()) file = join(file, 'index.html');
    res.writeHead(200, { 'content-type': TYPES[extname(file)] || 'application/octet-stream' });
    res.end(await readFile(file));
  } catch { res.writeHead(404); res.end('not found'); }
});
await new Promise(ok => server.listen(0, '127.0.0.1', ok));
const base = `http://127.0.0.1:${server.address().port}`;

const problems = [];
const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
page.on('console', m => { if (m.type() === 'error') problems.push(`console error on ${page.url()}: ${m.text().slice(0, 300)}`); });
page.on('pageerror', e => problems.push(`uncaught on ${page.url()}: ${e.message}`));
if (SHOTS) await mkdir(SHOTS, { recursive: true });

// Gallery
const artifacts = (await readdir(join(SITE, 'artifacts'), { withFileTypes: true })).filter(d => d.isDirectory()).length;
await page.goto(base + '/', { waitUntil: 'networkidle' });
const cards = await page.$$eval('.card', els => els.map(e => ({
  title: e.querySelector('h3')?.textContent.trim(),
  img: (() => { const i = e.querySelector('img'); return i ? i.complete && i.naturalWidth > 0 : false; })(),
})));
if (cards.length !== artifacts) problems.push(`gallery shows ${cards.length} cards for ${artifacts} artifacts`);
for (const c of cards) if (!c.img) problems.push(`thumbnail of "${c.title}" does not load`);
if (SHOTS) await page.screenshot({ path: join(SHOTS, 'gallery.png'), fullPage: true });

// Search: a word of a source title, then the source filter
await page.fill('.pagefind-ui__search-input', 'CO2');
await page.waitForSelector('.pagefind-ui__result', { timeout: 15000 }).catch(() => {});
const results = await page.$$eval('.pagefind-ui__result-title', els => els.map(e => e.textContent.trim()));
if (!results.length) problems.push('search for "CO2" returns no result');
const filters = await page.$$eval('.pagefind-ui__filter-name', els => els.map(e => e.textContent.trim()));
if (!filters.some(f => /source/i.test(f))) problems.push(`no "source" filter in the search (filters: ${filters.join(', ')})`);
if (SHOTS) await page.screenshot({ path: join(SHOTS, 'search.png'), fullPage: false });
console.log(`search "CO2": ${results.length} results (${results.slice(0, 4).join(' | ')}); filters: ${filters.join(', ')}`);

// A source page
const sourceDirs = (await readdir(join(SITE, 'sources'), { withFileTypes: true })).filter(d => d.isDirectory()).map(d => d.name);
for (const sid of sourceDirs) {
  await page.goto(`${base}/sources/${sid}/`, { waitUntil: 'load' });
  const n = await page.$$eval('.card', els => els.length);
  const licence = await page.$eval('dl.facts', e => e.textContent.includes('Licence'));
  if (!n) problems.push(`source page ${sid} lists no dashboard`);
  if (!licence) problems.push(`source page ${sid} shows no licence`);
}
if (SHOTS && sourceDirs.length) {
  await page.goto(`${base}/sources/${sourceDirs[0]}/`, { waitUntil: 'networkidle' });
  await page.screenshot({ path: join(SHOTS, 'source.png'), fullPage: true });
}

// Light by default whatever the browser prefers, dark after the switch, and the choice kept from page to page
const themed = await browser.newPage({ viewport: { width: 1280, height: 900 }, colorScheme: 'dark' });
themed.on('console', m => { if (m.type() === 'error') problems.push(`console error on ${themed.url()}: ${m.text().slice(0, 300)}`); });
await themed.goto(base + '/', { waitUntil: 'load' });
problems.push(...await checkThemeSwitch(themed, '.card', 'gallery'));
if (SHOTS) await themed.screenshot({ path: join(SHOTS, 'gallery-dark.png'), fullPage: false });
if (sourceDirs.length) {
  await themed.goto(`${base}/sources/${sourceDirs[0]}/`, { waitUntil: 'load' });
  problems.push(...themeProblems(await themed.evaluate(THEME_CHECK, '.card'), 'dark', 'a source page after the switch'));
}
const firstArtifact = (await readdir(join(SITE, 'artifacts'), { withFileTypes: true })).find(d => d.isDirectory())?.name;
if (firstArtifact) {
  await themed.goto(`${base}/artifacts/${firstArtifact}/`, { waitUntil: 'load' });
  const theme = await themed.evaluate(() => document.documentElement.getAttribute('data-theme'));
  if (theme !== 'dark') problems.push(`artifact ${firstArtifact} after the switch: data-theme="${theme}"`);
  await themed.click('[data-oda-theme-toggle]');  // and back to light, from the footer of the artifact
  const back = await themed.evaluate(() => [document.documentElement.getAttribute('data-theme'), localStorage.getItem('oda-theme')]);
  if (back.join() !== 'light,light') problems.push(`the button of artifact ${firstArtifact} does not switch back to light: ${back}`);
}
await themed.close();

await browser.close();
server.close();
for (const p of problems) console.log(`FAIL ${p}`);
console.log(`site checked: ${cards.length} cards, ${sourceDirs.length} source pages, ${problems.length} problem(s)`);
process.exit(problems.length ? 1 : 0);
