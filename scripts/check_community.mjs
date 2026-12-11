// Browser test of the community features of the gallery (votes, Popular / Recent, reports, hidden artifacts), on a site
// built WITH a Turnstile site key (any value; CI uses the test key of Cloudflare):
//
//   ODA_TURNSTILE_SITE_KEY=1x00000000000000000000AA python scripts/build_site.py --out _site_community
//   node scripts/check_community.mjs --site _site_community
//
// The API (/api/) and Turnstile (challenges.cloudflare.com) are simulated by the browser (routes of Playwright); the
// script of Turnstile is served under its real address, so the Content-Security-Policy of the site is tested too.
// Checks: the controls are hidden until /api/counts answers, then show the counts; a reported artifact leaves the
// gallery and its page shows a banner; Popular sorts by votes; a vote sends the answer of the challenge and can be
// taken back; a report sends a reason; Turnstile is not loaded before the first action; and when the API does not
// answer, nothing is shown and nothing fails.

import { chromium } from 'playwright';
import { createServer } from 'node:http';
import { readFile, stat } from 'node:fs/promises';
import { join, extname, resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const args = process.argv.slice(2);
const opt = (name, dflt) => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : dflt; };
const SITE = resolve(ROOT, opt('--site', '_site_community'));
const TYPES = { '.html': 'text/html; charset=utf-8', '.css': 'text/css', '.js': 'text/javascript', '.json': 'application/json',
  '.png': 'image/png', '.svg': 'image/svg+xml', '.webp': 'image/webp', '.jpg': 'image/jpeg' };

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
await new Promise((ok) => server.listen(0, '127.0.0.1', ok));
const base = `http://127.0.0.1:${server.address().port}`;

const problems = [];
const proxy = process.env.HTTPS_PROXY || process.env.https_proxy;
const browser = await chromium.launch(proxy ? { proxy: { server: proxy, bypass: '127.0.0.1,localhost' } } : {});

const FAKE_TURNSTILE = `window.turnstile = { n: 0,
  render(el, o) { window.__challenges = (window.__challenges || 0) + 1; setTimeout(() => o.callback('token-' + o.action + '-' + o.sitekey), 10); return 'w' + (++this.n); },
  remove() {} };`;

async function open({ api = true } = {}) {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const posts = [];
  const turnstileLoads = [];
  await ctx.route('https://plausible.io/**', (route) => route.fulfill({ status: 202, contentType: 'text/javascript', body: '' }));
  await ctx.route('https://challenges.cloudflare.com/**', (route) => { turnstileLoads.push(route.request().url()); route.fulfill({ contentType: 'text/javascript', body: FAKE_TURNSTILE }); });
  await ctx.route(`${base}/api/**`, async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (!api) return route.fulfill({ status: 503, contentType: 'application/json', body: '{"error":"off"}' });
    if (path === '/api/counts') return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ artifacts: COUNTS, threshold: 3 }) });
    const body = JSON.parse(request.postData() || '{}');
    posts.push({ path, body });
    if (path.endsWith('/vote')) return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ voted: body.vote, votes: body.vote ? 8 : 7 }) });
    return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ reported: true, new: true, reports: 1 }) });
  });
  const page = await ctx.newPage();
  page.on('pageerror', (e) => problems.push(`uncaught on ${page.url()}: ${e.message}`));
  // Errors of the community features and of the Content-Security-Policy; not those of the frames of the artifacts
  // (their data, read from the original hosts, which do not allow this local origin: render.mjs checks them) nor
  // the 404 of the files this build has no reason to hold (Pagefind index, thumbnails)
  page.on('console', (m) => {
    const text = m.text();
    if (m.type() !== 'error' || !/open-data-analytics|Content Security Policy|turnstile|\/api\//i.test(text + (m.location()?.url || ''))) return;
    // The 503 of /api/counts when the API is off is logged by the browser itself: expected there, nowhere else
    if (!api && /status of 503/.test(text)) return;
    problems.push(`console error on ${page.url()}: ${text.slice(0, 300)}`);
  });
  return { page, posts, turnstileLoads };
}

// The order of the gallery as built (most recent first); the counts make the last one the most popular and hide one
const built = await (async () => {
  const { page } = await open({ api: false });
  await page.goto(`${base}/`, { waitUntil: 'load' });
  const ids = await page.$$eval('[data-oda-cards] .card', (els) => els.map((e) => e.dataset.id));
  await page.context().close();
  return ids;
})();
if (built.length < 3) problems.push(`the gallery has ${built.length} cards: at least 3 are needed for this test`);
const [hiddenId, , popularId] = [built[0], built[1], built[built.length - 1]];
const COUNTS = Object.fromEntries(built.map((id, i) => [id, { votes: i, reports: 0, hidden: false }]));
COUNTS[hiddenId] = { votes: 1, reports: 3, hidden: true };
COUNTS[popularId] = { votes: 7, reports: 0, hidden: false };

// 1. The API answers
{
  const { page, posts, turnstileLoads } = await open();
  await page.goto(`${base}/`, { waitUntil: 'load' });
  await page.waitForSelector('[data-oda-vote]:not([hidden])', { state: 'attached', timeout: 10000 }).catch(() => problems.push('no vote button shown on the gallery'));
  const state = await page.evaluate(() => ({
    shown: [...document.querySelectorAll('[data-oda-cards] .card')].filter((c) => !c.hidden).map((c) => c.dataset.id),
    count: document.querySelector('[data-oda-count]').textContent,
    sorts: !document.querySelector('[data-oda-sorts]').hidden,
    note: !document.querySelector('[data-oda-community-note]').hidden,
    votes: Object.fromEntries([...document.querySelectorAll('[data-oda-vote]')].map((b) => [b.dataset.odaVote, b.textContent.trim()])),
  }));
  if (state.shown.includes(hiddenId)) problems.push(`the reported artifact ${hiddenId} is still in the gallery`);
  if (state.shown.length !== built.length - 1) problems.push(`${state.shown.length} cards shown for ${built.length - 1}`);
  if (!state.count.startsWith(String(built.length - 1))) problems.push(`the count says "${state.count}"`);
  if (!state.sorts) problems.push('no Popular / Recent buttons');
  if (!state.note) problems.push('no sentence about the community on the gallery');
  if (state.votes[popularId] !== '7') problems.push(`the vote button of ${popularId} says "${state.votes[popularId]}", not 7`);
  if (turnstileLoads.length) problems.push('Turnstile was loaded before any action');

  await page.click('[data-oda-sort="popular"]');
  const popular = await page.$$eval('[data-oda-cards] .card:not([hidden])', (els) => els.map((e) => e.dataset.id));
  if (popular[0] !== popularId) problems.push(`Popular: first card ${popular[0]}, not ${popularId}`);
  await page.click('[data-oda-sort="recent"]');
  const recent = await page.$$eval('[data-oda-cards] .card', (els) => els.map((e) => e.dataset.id));
  if (recent.join() !== built.join()) problems.push(`Recent does not give back the order of the build: ${recent.join()}`);

  // A vote: the challenge, then the POST with its answer; the button is pressed and counts 8; a second click takes it back
  const button = `[data-oda-vote="${popularId}"]`;
  await page.click(button);
  await page.waitForFunction((b) => document.querySelector(b).getAttribute('aria-pressed') === 'true', button, { timeout: 10000 })
    .catch(() => problems.push('the vote button is not pressed after a vote'));
  const after = await page.$eval(button, (b) => b.textContent.trim());
  if (after !== '8') problems.push(`after a vote the button says "${after}", not 8`);
  const sent = posts.find((p) => p.path === `/api/artifacts/${popularId}/vote`);
  if (!sent || sent.body.vote !== true || !String(sent.body.token).startsWith('token-vote-')) problems.push(`the vote sent ${JSON.stringify(sent)}`);
  if (turnstileLoads.length !== 1) problems.push(`Turnstile loaded ${turnstileLoads.length} times at the first vote`);
  const stored = await page.evaluate(() => localStorage.getItem('oda-votes'));
  if (!stored?.includes(popularId)) problems.push('the vote is not remembered by this browser');
  const cookies = await page.context().cookies();
  if (cookies.length) problems.push(`cookies were set: ${cookies.map((c) => c.name).join(', ')}`);
  await page.click(button);
  await page.waitForFunction((b) => document.querySelector(b).getAttribute('aria-pressed') === 'false', button, { timeout: 10000 })
    .catch(() => problems.push('a second click does not take the vote back'));
  if (posts.filter((p) => p.path.endsWith('/vote')).at(-1)?.body.vote !== false) problems.push('taking the vote back did not send vote: false');

  // The page of the reported artifact: reachable, with its banner; a report sends its reason and the challenge
  await page.goto(`${base}/artifacts/${hiddenId}/`, { waitUntil: 'load' });
  await page.waitForSelector('[data-oda-hidden-banner]:not([hidden])', { timeout: 10000 }).catch(() => problems.push(`no banner on the page of the reported artifact ${hiddenId}`));
  await page.click('[data-oda-report] summary');
  await page.selectOption('[data-oda-report] select', 'licence');
  await page.click('[data-oda-report-send]');
  await page.waitForFunction(() => /Thank you/.test(document.querySelector('[data-oda-report-status]')?.textContent || ''), null, { timeout: 10000 })
    .catch(() => problems.push('no thanks after a report'));
  const report = posts.find((p) => p.path === `/api/artifacts/${hiddenId}/report`);
  if (!report || report.body.reason !== 'licence' || !String(report.body.token).startsWith('token-report-')) problems.push(`the report sent ${JSON.stringify(report)}`);

  await page.goto(`${base}/artifacts/${popularId}/`, { waitUntil: 'load' });
  await page.waitForSelector('.oda-actions [data-oda-vote]:not([hidden])', { timeout: 10000 }).catch(() => problems.push('no vote button on an artifact page'));
  if (!(await page.isHidden('[data-oda-hidden-banner]'))) problems.push(`a banner on the page of ${popularId}, which nobody reported`);
  await page.context().close();
}

// 2. The API does not answer: nothing is shown, the gallery is as without the community features
{
  const { page, turnstileLoads } = await open({ api: false });
  await page.goto(`${base}/`, { waitUntil: 'networkidle' });
  await page.waitForTimeout(300);
  const state = await page.evaluate(() => ({
    buttons: [...document.querySelectorAll('[data-oda-vote]')].filter((b) => !b.hidden).length,
    sorts: !document.querySelector('[data-oda-sorts]').hidden,
    cards: [...document.querySelectorAll('[data-oda-cards] .card')].filter((c) => !c.hidden).length,
  }));
  if (state.buttons || state.sorts) problems.push('API off: community controls are shown');
  if (state.cards !== built.length) problems.push(`API off: ${state.cards} cards shown for ${built.length}`);
  await page.goto(`${base}/artifacts/${hiddenId}/`, { waitUntil: 'networkidle' });
  if (!(await page.isHidden('[data-oda-report]'))) problems.push('API off: the Report button is shown');
  if (turnstileLoads.length) problems.push('API off: Turnstile was loaded');
  await page.context().close();
}

await browser.close();
server.close();
for (const p of problems) console.log(`FAIL ${p}`);
console.log(`community checked: ${built.length} cards, ${problems.length} problem(s)`);
process.exit(problems.length ? 1 : 0);
