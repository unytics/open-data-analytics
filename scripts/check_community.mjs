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
// taken back; a report sends a reason; and when the API does not answer, nothing is shown and nothing fails.
// The speed of a vote: Turnstile is not loaded at the display of a page, but as soon as the reader points at a vote
// button, and its token is ready before the click; the button and its count change at the click, before the server
// answers (the API and the challenge are given realistic delays); a failed vote comes back with a note; a token
// serves once (a new one is prepared after use) and an expired one is not sent.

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

// The challenge answers after window.__challengeMs (10 ms by default), with a new token each time
const FAKE_TURNSTILE = `window.turnstile = { n: 0,
  render(el, o) { const n = window.__challenges = (window.__challenges || 0) + 1; setTimeout(() => o.callback('token-' + o.action + '-' + o.sitekey + '-' + n), window.__challengeMs ?? 10); return 'w' + (++this.n); },
  remove() {} };`;

// api.voteMs: delay of the answer to a vote; api.failVotes: votes answered 503
async function open({ api = true } = {}) {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  const posts = [];
  const control = { voteMs: 0, failVotes: false };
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
    if (path.endsWith('/vote')) {
      if (control.voteMs) await new Promise((ok) => setTimeout(ok, control.voteMs));
      if (control.failVotes) return route.fulfill({ status: 503, contentType: 'application/json', body: '{"error":"off"}' });
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ voted: body.vote, votes: body.vote ? 8 : 7 }) });
    }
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
    // and the 503 of the vote made to fail (the failure test)
    if (control.failVotes && /status of 503/.test(text)) return;
    problems.push(`console error on ${page.url()}: ${text.slice(0, 300)}`);
  });
  return { page, posts, turnstileLoads, control };
}

// The order of the gallery as built (most recent first); the counts make the last one the most popular (7 votes, the
// others 0 to 3 whatever the number of artifacts) and hide the first
const built = await (async () => {
  const { page } = await open({ api: false });
  await page.goto(`${base}/`, { waitUntil: 'load' });
  const ids = await page.$$eval('[data-oda-cards] .card', (els) => els.map((e) => e.dataset.id));
  await page.context().close();
  return ids;
})();
if (built.length < 3) problems.push(`the gallery has ${built.length} cards: at least 3 are needed for this test`);
const [hiddenId, , popularId] = [built[0], built[1], built[built.length - 1]];
const COUNTS = Object.fromEntries(built.map((id, i) => [id, { votes: i % 4, reports: 0, hidden: false }]));
COUNTS[hiddenId] = { votes: 1, reports: 3, hidden: true };
COUNTS[popularId] = { votes: 7, reports: 0, hidden: false };

// 1. The API answers
{
  const { page, posts, turnstileLoads, control } = await open();
  await page.clock.install();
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
  // The whole order: by votes, then most recent first (the order of the build), the hidden one left out
  const expected = built.filter((id) => id !== hiddenId).sort((a, b) => COUNTS[b].votes - COUNTS[a].votes);
  if (popular.join() !== expected.join()) problems.push(`Popular: ${popular.join()}, not ${expected.join()}`);
  await page.click('[data-oda-sort="recent"]');
  const recent = await page.$$eval('[data-oda-cards] .card', (els) => els.map((e) => e.dataset.id));
  if (recent.join() !== built.join()) problems.push(`Recent does not give back the order of the build: ${recent.join()}`);

  // Pointing at a vote button loads Turnstile and prepares a token, before any click
  const button = `[data-oda-vote="${popularId}"]`;
  const challenges = () => page.evaluate(() => window.__challenges || 0);
  await page.hover(button);
  await page.waitForFunction(() => window.__challenges === 1, null, { timeout: 10000 })
    .catch(() => problems.push('pointing at a vote button does not prepare the challenge'));
  if (turnstileLoads.length !== 1) problems.push(`Turnstile loaded ${turnstileLoads.length} times when pointing at a vote button`);
  await page.waitForTimeout(100);  // the token of the challenge is ready

  // A vote: the button is pressed and counts 8 at the click, while the server takes 800 ms to answer; then the POST
  // carries the token prepared, and a new challenge is prepared for the next vote
  control.voteMs = 800;
  const clicked = Date.now();
  await page.click(button);
  const atClick = await page.$eval(button, (b) => ({ pressed: b.getAttribute('aria-pressed'), text: b.textContent.trim() }));
  const shownMs = Date.now() - clicked;
  if (atClick.pressed !== 'true' || atClick.text !== '8') problems.push(`at the click the button is ${JSON.stringify(atClick)}, not pressed with 8`);
  if (shownMs > 400) problems.push(`the vote is shown ${shownMs} ms after the click`);
  await page.waitForFunction((b) => !document.querySelector(b).dataset.odaPending, button, { timeout: 10000 })
    .catch(() => problems.push('the vote is never confirmed'));
  const confirmedMs = Date.now() - clicked;
  const after = await page.$eval(button, (b) => ({ pressed: b.getAttribute('aria-pressed'), text: b.textContent.trim() }));
  if (after.pressed !== 'true' || after.text !== '8') problems.push(`after the answer the button is ${JSON.stringify(after)}`);
  const sent = posts.filter((p) => p.path === `/api/artifacts/${popularId}/vote`);
  if (sent.length !== 1 || sent[0].body.vote !== true || sent[0].body.token !== 'token-vote-1x00000000000000000000AA-1') problems.push(`the vote sent ${JSON.stringify(sent)}`);
  if (posts.some((p) => p.path === '/api/counts')) problems.push('the counts were asked again after a vote');
  await page.waitForFunction(() => window.__challenges === 2, null, { timeout: 10000 })
    .catch(() => problems.push('no new token is prepared after a vote'));
  if (turnstileLoads.length !== 1) problems.push(`Turnstile loaded ${turnstileLoads.length} times`);
  console.log(`vote: shown ${shownMs} ms after the click, confirmed after ${confirmedMs} ms (API: 800 ms)`);
  const stored = await page.evaluate(() => localStorage.getItem('oda-votes'));
  if (!stored?.includes(popularId)) problems.push('the vote is not remembered by this browser');
  const cookies = await page.context().cookies();
  if (cookies.length) problems.push(`cookies were set: ${cookies.map((c) => c.name).join(', ')}`);

  // Taken back with the second token: each token serves once
  control.voteMs = 0;
  await page.click(button);
  if (await page.$eval(button, (b) => b.getAttribute('aria-pressed')) !== 'false') problems.push('a second click does not take the vote back at once');
  await page.waitForFunction((b) => !document.querySelector(b).dataset.odaPending, button, { timeout: 10000 }).catch(() => {});
  const back = posts.filter((p) => p.path.endsWith('/vote')).at(-1)?.body;
  if (back?.vote !== false) problems.push('taking the vote back did not send vote: false');
  if (back?.token !== 'token-vote-1x00000000000000000000AA-2') problems.push(`taking the vote back sent the token ${back?.token}`);

  // A token older than its validity is not sent: a new challenge answers
  await page.waitForFunction(() => window.__challenges === 3, null, { timeout: 10000 }).catch(() => problems.push('no token prepared after the second vote'));
  await page.waitForTimeout(100);
  await page.clock.fastForward('04:40');
  await page.click(button);
  await page.waitForFunction((b) => !document.querySelector(b).dataset.odaPending, button, { timeout: 10000 }).catch(() => {});
  const fresh = posts.filter((p) => p.path.endsWith('/vote')).at(-1)?.body;
  if (fresh?.token !== 'token-vote-1x00000000000000000000AA-4') problems.push(`after 4 min 40 s the vote sent the token ${fresh?.token}, not a new one`);

  // A failed vote: shown at the click, then back as before, with a discreet note
  const before = await page.$eval(button, (b) => ({ pressed: b.getAttribute('aria-pressed'), text: b.textContent.trim() }));
  control.failVotes = true;
  control.voteMs = 300;
  await page.click(button);
  const optimistic = await page.$eval(button, (b) => b.getAttribute('aria-pressed'));
  if (optimistic === before.pressed) problems.push('a vote that will fail is not shown at the click');
  await page.waitForSelector(`[data-oda-vote-note="${popularId}"]`, { timeout: 10000 }).catch(() => problems.push('no note after a failed vote'));
  const reverted = await page.$eval(button, (b) => ({ pressed: b.getAttribute('aria-pressed'), text: b.textContent.trim() }));
  if (JSON.stringify(reverted) !== JSON.stringify(before)) problems.push(`after a failed vote the button is ${JSON.stringify(reverted)}, not ${JSON.stringify(before)}`);
  control.failVotes = false;
  control.voteMs = 0;
  if (await challenges() < 4) problems.push('fewer challenges than votes');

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
