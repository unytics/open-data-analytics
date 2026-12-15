// Browser test of the community features of the gallery (votes, Popular / Recent, reports, hidden artifacts), on a site
// built WITH a Turnstile site key (any value; CI uses the test key of Cloudflare):
//
//   ODA_TURNSTILE_SITE_KEY=1x00000000000000000000AA python scripts/build_site.py --out _site_community
//   node scripts/check_community.mjs --site _site_community
//
// The API (/api/) and Turnstile (challenges.cloudflare.com) are simulated by the browser (routes of Playwright); the
// script of Turnstile is served under its real address, so the Content-Security-Policy of the site is tested too.
// The server is the single source of truth of the votes, and these checks hold the page to it:
// - at load, the buttons show the counts of /api/counts and are pressed for its `mine`, nothing else;
// - a click makes the button busy (disabled, « … ») and sends the POST at once, with the token prepared at load and
//   keepalive; then the button shows the answer of the server (`voted`, `votes`), even when it is not the count the
//   page had plus one; a failure shows the last answer of the server again, with a note;
// - a reload shows exactly what the server holds then (a vote sent or not, the server changed in between or not):
//   no vote is replayed, nothing is guessed;
// - no vote state in localStorage, and the keys of earlier versions are removed at load.
// Also: the controls are hidden until /api/counts answers; a reported artifact leaves the gallery and its page shows a
// banner; Popular sorts by votes; Turnstile is rendered once per page, a token serves once and is renewed before it
// expires; a report sends a reason; and when the API does not answer, nothing is shown and nothing fails.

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

// A widget runs a challenge at its render and at each reset; it answers after window.__challengeMs (10 ms by default),
// with a new token each time (numbered across the widgets of the page)
const FAKE_TURNSTILE = `window.turnstile = { n: 0, widgets: {},
  run(id) { const o = this.widgets[id]; if (!o) return; const n = window.__challenges = (window.__challenges || 0) + 1;
    setTimeout(() => this.widgets[id] && o.callback('token-' + o.action + '-' + o.sitekey + '-' + n + (window.__tokenTag || '')), window.__challengeMs ?? 10); },
  render(el, o) { const id = 'w' + (++this.n); this.widgets[id] = o; window.__renders = (window.__renders || 0) + 1; this.run(id); return id; },
  reset(id) { this.run(id); },
  remove(id) { delete this.widgets[id]; } };`;

// Every POST of the page, with its keepalive flag, kept across reloads (localStorage)
const RECORD_POSTS = () => {
  const original = window.fetch;
  window.fetch = function (input, init) {
    if (init?.method === 'POST') {
      const list = JSON.parse(localStorage.getItem('test-posts') || '[]');
      list.push({ url: String(input), keepalive: Boolean(init.keepalive), body: JSON.parse(init.body || '{}') });
      localStorage.setItem('test-posts', JSON.stringify(list));
    }
    return original.apply(this, arguments);
  };
};

// The API: the votes of one reader (this browser context; one vote per artifact, sent twice changes nothing), counted at
// receipt; /api/counts answers the counts and `mine`. control.voteMs: delay of the answer to a vote; control.failVotes:
// votes answered 503; control.others: votes of other readers counted with the next vote (the answer then differs from
// what the page could guess); open({ voted }): the artifacts this reader had voted for before the test
async function open({ api = true, challengeMs = null, voted = [] } = {}) {
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 } });
  // A page given challengeMs tells its tokens apart from those of the page before it (a tag per page)
  if (challengeMs !== null) await ctx.addInitScript((ms) => { window.__challengeMs = ms; window.__tokenTag = `-${Math.random().toString(36).slice(2)}`; }, challengeMs);
  await ctx.addInitScript(RECORD_POSTS);
  const posts = [];
  const control = { voteMs: 0, failVotes: false, others: 0 };
  const state = structuredClone(COUNTS || {});
  const voters = new Set(voted);
  const turnstileLoads = [];
  const server = { state, voters, counts: 0 };
  await ctx.route('https://plausible.io/**', (route) => route.fulfill({ status: 202, contentType: 'text/javascript', body: '' }));
  await ctx.route('https://challenges.cloudflare.com/**', (route) => { turnstileLoads.push(route.request().url()); route.fulfill({ contentType: 'text/javascript', body: FAKE_TURNSTILE }); });
  await ctx.route(`${base}/api/**`, async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    if (!api) return route.fulfill({ status: 503, contentType: 'application/json', body: '{"error":"off"}' });
    if (path === '/api/counts') {
      server.counts += 1;
      return route.fulfill({ contentType: 'application/json', headers: { 'cache-control': 'no-store' },
        body: JSON.stringify({ artifacts: state, mine: [...voters].filter((id) => state[id]), threshold: 3 }) });
    }
    const body = JSON.parse(request.postData() || '{}');
    posts.push({ path, body });
    if (path.endsWith('/vote')) {
      const id = path.split('/')[3];
      if (control.failVotes) {
        if (control.voteMs) await new Promise((ok) => setTimeout(ok, control.voteMs));
        return route.fulfill({ status: 503, contentType: 'application/json', body: '{"error":"off"}' });
      }
      if (body.vote !== voters.has(id)) {
        if (body.vote) voters.add(id); else voters.delete(id);
        state[id] = { ...state[id], votes: state[id].votes + (body.vote ? 1 : -1) };
      }
      state[id] = { ...state[id], votes: state[id].votes + control.others };
      control.others = 0;
      const votes = state[id].votes;
      if (control.voteMs) await new Promise((ok) => setTimeout(ok, control.voteMs));
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify({ voted: voters.has(id), votes }) }).catch(() => {});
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
  return { page, posts, turnstileLoads, control, server };
}

// What a vote button shows
const look = (page, selector) => page.$eval(selector, (b) => ({
  pressed: b.getAttribute('aria-pressed'), text: b.textContent.trim(), disabled: b.disabled, busy: b.getAttribute('aria-busy') === 'true' }));
const same = (a, b) => a.pressed === b.pressed && a.text === b.text;
// The vote state kept by the page in localStorage: none is allowed (test-posts is the record of this test)
const voteKeys = (page) => page.evaluate(() => Object.keys(localStorage).filter((k) => k !== 'test-posts' && /vote/i.test(k)));
const idle = (page, selector) => page.waitForFunction((b) => !document.querySelector(b).disabled, selector, { timeout: 10000 });

// The order of the gallery as built (most recent first); the counts make the last one the most popular (7 votes, the
// others 0 to 3 whatever the number of artifacts) and hide the first
let COUNTS = null;
const built = await (async () => {
  const { page } = await open({ api: false });
  await page.goto(`${base}/`, { waitUntil: 'load' });
  const ids = await page.$$eval('[data-oda-cards] .card', (els) => els.map((e) => e.dataset.id));
  await page.context().close();
  return ids;
})();
if (built.length < 3) problems.push(`the gallery has ${built.length} cards: at least 3 are needed for this test`);
const [hiddenId, , popularId] = [built[0], built[1], built[built.length - 1]];
COUNTS = Object.fromEntries(built.map((id, i) => [id, { votes: i % 4, reports: 0, hidden: false }]));
COUNTS[hiddenId] = { votes: 1, reports: 3, hidden: true };
COUNTS[popularId] = { votes: 7, reports: 0, hidden: false };

// 1. The API answers: load, sorting, votes, failure, reports
{
  const { page, posts, turnstileLoads, control, server } = await open({ voted: [built[2]] });
  await page.clock.install();
  await page.goto(`${base}/`, { waitUntil: 'load' });
  await page.waitForSelector('[data-oda-vote]:not([hidden])', { state: 'attached', timeout: 10000 }).catch(() => problems.push('no vote button shown on the gallery'));
  const state = await page.evaluate(() => ({
    shown: [...document.querySelectorAll('[data-oda-cards] .card')].filter((c) => !c.hidden).map((c) => c.dataset.id),
    count: document.querySelector('[data-oda-count]').textContent,
    sorts: !document.querySelector('[data-oda-sorts]').hidden,
    note: !document.querySelector('[data-oda-community-note]').hidden,
    votes: Object.fromEntries([...document.querySelectorAll('[data-oda-vote]')].map((b) => [b.dataset.odaVote, [b.textContent.trim(), b.getAttribute('aria-pressed')]])),
  }));
  if (state.shown.includes(hiddenId)) problems.push(`the reported artifact ${hiddenId} is still in the gallery`);
  if (state.shown.length !== built.length - 1) problems.push(`${state.shown.length} cards shown for ${built.length - 1}`);
  if (!state.count.startsWith(String(built.length - 1))) problems.push(`the count says "${state.count}"`);
  if (!state.sorts) problems.push('no Popular / Recent buttons');
  if (!state.note) problems.push('no sentence about the community on the gallery');
  // Load: every button shows the count of the server, pressed exactly for `mine`
  for (const id of built.filter((i) => i !== hiddenId)) {
    const expected = [String(COUNTS[id].votes), id === built[2] ? 'true' : 'false'];
    if (state.votes[id]?.join() !== expected.join()) problems.push(`at load the button of ${id} is ${state.votes[id]}, not ${expected} (server)`);
  }
  if ((await voteKeys(page)).length) problems.push(`vote state in localStorage: ${await voteKeys(page)}`);
  // Turnstile is loaded and rendered at the display of the page, and its token is ready before any interaction
  await page.waitForFunction(() => window.odaHost.tokenReady('vote'), null, { timeout: 10000 })
    .catch(() => problems.push('no token of the challenge is ready at the display of the gallery'));
  if (turnstileLoads.length !== 1) problems.push(`Turnstile loaded ${turnstileLoads.length} times at the display of the page, not once`);
  if (await page.evaluate(() => [window.__renders, window.__challenges].join()) !== '1,1') problems.push('not one widget and one challenge at the display of the page');

  await page.click('[data-oda-sort="popular"]');
  const popular = await page.$$eval('[data-oda-cards] .card:not([hidden])', (els) => els.map((e) => e.dataset.id));
  if (popular[0] !== popularId) problems.push(`Popular: first card ${popular[0]}, not ${popularId}`);
  // The whole order: by votes, then most recent first (the order of the build), the hidden one left out
  const expected = built.filter((id) => id !== hiddenId).sort((a, b) => COUNTS[b].votes - COUNTS[a].votes);
  if (popular.join() !== expected.join()) problems.push(`Popular: ${popular.join()}, not ${expected.join()}`);
  await page.click('[data-oda-sort="recent"]');
  const recent = await page.$$eval('[data-oda-cards] .card', (els) => els.map((e) => e.dataset.id));
  if (recent.join() !== built.join()) problems.push(`Recent does not give back the order of the build: ${recent.join()}`);

  // Sorting and pointing change nothing to the challenge: one token, still unused
  const button = `[data-oda-vote="${popularId}"]`;
  const challenges = () => page.evaluate(() => window.__challenges || 0);
  await page.hover(button);
  if (await challenges() !== 1) problems.push(`${await challenges()} challenges before the first vote, not 1`);

  // A vote, while the server takes 800 ms and two other readers vote too: busy at the click (disabled, « … », still
  // not pressed: nothing is guessed), the POST leaves at once with the token prepared at load; then the button shows
  // the answer of the server (pressed, 10), not the count of the page plus one
  control.voteMs = 800;
  control.others = 2;
  const clicked = Date.now();
  await page.click(button);
  const atClick = await look(page, button);
  if (!atClick.disabled || !atClick.busy || atClick.text !== '…' || atClick.pressed !== 'false') problems.push(`at the click the button is ${JSON.stringify(atClick)}, not busy`);
  await page.waitForFunction(() => JSON.parse(localStorage.getItem('test-posts') || '[]').length === 1, null, { timeout: 1000 })
    .catch(() => problems.push('the POST does not leave at the click'));
  const sentMs = Date.now() - clicked;
  await idle(page, button).catch(() => problems.push('the vote is never answered'));
  const answeredMs = Date.now() - clicked;
  const after = await look(page, button);
  if (after.pressed !== 'true' || after.text !== '10' || after.disabled) problems.push(`after the answer the button is ${JSON.stringify(after)}, not the server's (pressed, 10)`);
  const sent = posts.filter((p) => p.path === `/api/artifacts/${popularId}/vote`);
  if (sent.length !== 1 || sent[0].body.vote !== true || sent[0].body.token !== 'token-vote-1x00000000000000000000AA-1') problems.push(`the vote sent ${JSON.stringify(sent)}`);
  const sentFrom = await page.evaluate(() => JSON.parse(localStorage.getItem('test-posts') || '[]'));
  if (!sentFrom.length || !sentFrom.every((p) => p.keepalive)) problems.push(`a vote is sent without keepalive: ${JSON.stringify(sentFrom)}`);
  if (server.counts !== 1) problems.push(`/api/counts asked ${server.counts} times: once, at load`);
  await page.waitForFunction(() => window.__challenges === 2, null, { timeout: 10000 })
    .catch(() => problems.push('no new token is prepared after a vote'));
  if (turnstileLoads.length !== 1) problems.push(`Turnstile loaded ${turnstileLoads.length} times`);
  console.log(`vote: POST sent ${sentMs} ms after the click, answer shown after ${answeredMs} ms (API: 800 ms)`);
  if ((await voteKeys(page)).length) problems.push(`vote state in localStorage after a vote: ${await voteKeys(page)}`);
  const cookies = await page.context().cookies();
  if (cookies.length) problems.push(`cookies were set: ${cookies.map((c) => c.name).join(', ')}`);

  // Taken back with the second token: each token serves once; the server answers 9
  control.voteMs = 0;
  await page.click(button);
  await idle(page, button).catch(() => {});
  const back = posts.filter((p) => p.path.endsWith('/vote')).at(-1)?.body;
  if (back?.vote !== false) problems.push('taking the vote back did not send vote: false');
  if (back?.token !== 'token-vote-1x00000000000000000000AA-2') problems.push(`taking the vote back sent the token ${back?.token}`);
  const taken = await look(page, button);
  if (taken.pressed !== 'false' || taken.text !== '9') problems.push(`after taking the vote back the button is ${JSON.stringify(taken)}, not (not pressed, 9)`);

  // The token is renewed before it expires (300 s), without any action of the reader; an old one is never sent
  await page.waitForFunction(() => window.__challenges === 3, null, { timeout: 10000 }).catch(() => problems.push('no token prepared after the second vote'));
  await page.waitForTimeout(100);
  await page.clock.fastForward('04:31');
  await page.waitForFunction(() => window.__challenges === 4 && window.odaHost.tokenReady('vote'), null, { timeout: 10000 })
    .catch(() => problems.push('the token is not renewed before it expires'));
  await page.clock.fastForward('00:09');
  await page.click(button);
  await idle(page, button).catch(() => {});
  const fresh = posts.filter((p) => p.path.endsWith('/vote')).at(-1)?.body;
  if (fresh?.token !== 'token-vote-1x00000000000000000000AA-4') problems.push(`after 4 min 40 s the vote sent the token ${fresh?.token}, not a new one`);

  // A failed vote: busy, then the last answer of the server again, with a short note
  const before = await look(page, button);
  control.failVotes = true;
  control.voteMs = 300;
  await page.click(button);
  const busy = await look(page, button);
  if (!busy.disabled || busy.text !== '…' || busy.pressed !== before.pressed) problems.push(`a vote that will fail is ${JSON.stringify(busy)} at the click, not busy`);
  await page.waitForSelector(`[data-oda-vote-note="${popularId}"]`, { timeout: 10000 }).catch(() => problems.push('no note after a failed vote'));
  await idle(page, button).catch(() => {});
  const reverted = await look(page, button);
  if (!same(reverted, before) || reverted.disabled) problems.push(`after a failed vote the button is ${JSON.stringify(reverted)}, not ${JSON.stringify(before)}`);
  control.failVotes = false;
  control.voteMs = 0;
  if (await challenges() < 4) problems.push('fewer challenges than votes');
  // One token per vote: never the same twice
  const tokens = posts.filter((p) => p.path.endsWith('/vote')).map((p) => p.body.token);
  if (new Set(tokens).size !== tokens.length) problems.push(`a token was sent twice: ${tokens.join(', ')}`);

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
  const page2 = await look(page, '.oda-actions [data-oda-vote]');
  const truth = { pressed: server.voters.has(popularId) ? 'true' : 'false', text: String(server.state[popularId].votes) };
  if (!same(page2, truth)) problems.push(`on its page the button of ${popularId} is ${JSON.stringify(page2)}, not the server's ${JSON.stringify(truth)}`);
  await page.context().close();
}

// 3. A vote, then a reload at once: the next page shows exactly what the server holds, and sends nothing by itself.
// (a) the token is ready at the click: the POST leaves with keepalive, the server counts it; (b) the challenge is still
// running at the click (2 s): no POST leaves, the server holds no vote; (c) the server changes between the vote and
// the reload (the vote taken back elsewhere, other readers): the page shows the server, not what it sent
for (const [label, challengeMs, change] of [['token ready', 10, false], ['challenge running', 2000, false], ['server changed', 10, true]]) {
  const { page, posts, control, server } = await open({ challengeMs });
  control.voteMs = 1500;  // the page is reloaded before the server answers
  const id = built[1];
  const button = `.oda-actions [data-oda-vote="${id}"]`;
  await page.goto(`${base}/artifacts/${id}/`, { waitUntil: 'load' });
  await page.waitForSelector(`${button}:not([hidden])`, { timeout: 10000 }).catch(() => problems.push(`${label}: no vote button`));
  if (challengeMs < 1000) await page.waitForFunction(() => window.odaHost.tokenReady('vote'), null, { timeout: 10000 }).catch(() => problems.push(`${label}: no token at the display`));
  await page.click(button);
  if (challengeMs < 1000) await page.waitForFunction(() => JSON.parse(localStorage.getItem('test-posts') || '[]').length === 1, null, { timeout: 2000 }).catch(() => {});
  const posted = await page.evaluate(() => JSON.parse(localStorage.getItem('test-posts') || '[]').length);
  if (change) {
    await new Promise((ok) => setTimeout(ok, 200));
    server.voters.delete(id);
    server.state[id] = { ...server.state[id], votes: 42 };
  }
  await page.reload({ waitUntil: 'load' });
  await page.waitForSelector(`${button}:not([hidden])`, { timeout: 10000 }).catch(() => problems.push(`${label}: no vote button after the reload`));
  await page.waitForTimeout(challengeMs + 500);  // time for anything the page would send by itself
  const shown = await look(page, button);
  const truth = { pressed: server.voters.has(id) ? 'true' : 'false', text: String(server.state[id].votes) };
  if (!same(shown, truth) || shown.disabled) problems.push(`${label}: after the reload the button is ${JSON.stringify(shown)}, not the server's ${JSON.stringify(truth)}`);
  const expectedTruth = change ? { pressed: 'false', text: '42' } : challengeMs < 1000 ? { pressed: 'true', text: String(COUNTS[id].votes + 1) } : { pressed: 'false', text: String(COUNTS[id].votes) };
  if (!same(truth, expectedTruth)) problems.push(`${label}: the server holds ${JSON.stringify(truth)}, not ${JSON.stringify(expectedTruth)}`);
  const recorded = await page.evaluate(() => JSON.parse(localStorage.getItem('test-posts') || '[]'));
  const sent = posts.filter((p) => p.path === `/api/artifacts/${id}/vote`);
  if (recorded.length !== posted || sent.length !== posted) problems.push(`${label}: ${recorded.length} vote(s) sent, ${sent.length} received, ${posted} before the reload: the next page sent a vote by itself`);
  if (posted !== (challengeMs < 1000 ? 1 : 0)) problems.push(`${label}: ${posted} POST(s) before the reload`);
  if (!recorded.every((p) => p.keepalive)) problems.push(`${label}: a vote sent without keepalive`);
  if ((await voteKeys(page)).length) problems.push(`${label}: vote state in localStorage: ${await voteKeys(page)}`);
  console.log(`vote then reload (${label}): ${sent.length} POST(s), shown ${shown.text} ${shown.pressed === 'true' ? 'pressed' : 'not pressed'} = server`);
  await page.context().close();
}

// 4. The vote state of earlier versions in localStorage is removed at load, never shown nor sent
{
  const { page, posts } = await open();
  const id = built[1];
  await page.goto(`${base}/404.html`, { waitUntil: 'load' }).catch(() => {});
  await page.evaluate((aid) => {
    localStorage.setItem('oda-votes', JSON.stringify([aid]));
    localStorage.setItem('oda-vote-counts', JSON.stringify({ [aid]: [99, Date.now()] }));
    localStorage.setItem('oda-vote-pending', JSON.stringify({ [aid]: [true, 99, Date.now()] }));
  }, id);
  await page.goto(`${base}/artifacts/${id}/`, { waitUntil: 'load' });
  const button = `.oda-actions [data-oda-vote="${id}"]`;
  await page.waitForSelector(`${button}:not([hidden])`, { timeout: 10000 }).catch(() => problems.push('old keys: no vote button'));
  await page.waitForTimeout(500);
  const shown = await look(page, button);
  if (shown.pressed !== 'false' || shown.text !== String(COUNTS[id].votes)) problems.push(`old keys: the button is ${JSON.stringify(shown)}, not the server's`);
  if ((await voteKeys(page)).length) problems.push(`old keys not removed: ${await voteKeys(page)}`);
  if (posts.some((p) => p.path.endsWith('/vote'))) problems.push('old keys: a vote was sent again');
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
  // Not networkidle: an artifact page also loads its dashboard (its live data, then modules the frame loads lazily,
  // as ssf.js for a format like "#,##0"), which has nothing to do with this check. Playwright's networkidle never
  // fires when a frame that was already idle starts a new request (its idle timer is not restarted), so a page whose
  // data comes in more than 500 ms after its frame went idle timed out. What decides the controls is the answer of
  // /api/counts (503 here): wait for it, then as long as on the gallery above.
  const counts = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/counts');
  await page.goto(`${base}/artifacts/${hiddenId}/`, { waitUntil: 'load' });
  await counts;
  await page.waitForTimeout(300);
  if (!(await page.isHidden('[data-oda-report]'))) problems.push('API off: the Report button is shown');
  if (turnstileLoads.length) problems.push('API off: Turnstile was loaded');
  await page.context().close();
}

await browser.close();
server.close();
for (const p of problems) console.log(`FAIL ${p}`);
console.log(`community checked: ${built.length} cards, ${problems.length} problem(s)`);
process.exit(problems.length ? 1 : 0);
