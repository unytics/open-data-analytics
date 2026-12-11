// The Host of the site (written to _site/assets/host.js by scripts/build_site.py, which fills in the address of
// bi-components-host.js of BI_COMPONENTS_VERSION). Every page of the site loads it: the gallery, the sources and the
// page of each artifact.
//
// - Each artifact (artifacts/<id>/dashboard.html, a fragment) is shown by embedDashboard in a sandboxed frame of
//   BI Components: an opaque origin, no network (connect-src 'none'), no access to this page. Its inline scripts run
//   there. Its <source-table> and <source-view> stay here: createDuckDBEngine runs DuckDB-WASM in this page, loads the
//   tables, and answers the queries of the frame (safe SQL on the tables of the artifact only: validateTableSpec).
// - Navigation without reload (history.pushState): a click on a link of the site fetches the next page and swaps its
//   content (#oda-main, #oda-after, and the footer, in the language of the page). DuckDB-WASM, the tables already loaded and the frame (#oda-stage) stay: the next
//   artifact is loaded in the same frame (dashboard.load). Every page still exists as a file, for direct links,
//   search engines and Pagefind.
// - Light by default; the button of the header (theme.js) switches data-theme on <html>, given to the frame with
//   setState({ theme }), without reloading it.
// - What goes wrong (a table that cannot be loaded, a query refused, a script of the artifact that throws) is written
//   to the console, and kept in window.odaHost.problems: scripts/render.mjs fails on it.
// - Community (only when the page has the site key of Turnstile, <meta name="oda-turnstile">): votes, Popular / Recent
//   sorting and reports, through /api/ of the server (mcp/oda_mcp/api.py). See "Community" at the end of this file.
import { embedDashboard, createDuckDBEngine } from '__BI_COMPONENTS_HOST__';

const root = document.documentElement;
const theme = () => (root.getAttribute('data-theme') === 'dark' ? 'dark' : 'light');
const events = [];
const problems = [];
const fragments = new Map();
let engine = null;
let dashboard = null;
let dashboardLang = null;
let shown = null;

function report(kind, message) {
  const text = String(message || '').slice(0, 1000);
  problems.push({ kind, message: text, artifact: shown });
  console.error(`[open-data-analytics] ${kind}${shown ? ` in ${shown}` : ''}: ${text}`);
}

function getEngine() {
  engine ??= createDuckDBEngine();
  return engine;
}

function fragment(id) {
  const url = new URL(`/artifacts/${id}/dashboard.html`, location.href).href;
  if (!fragments.has(url)) {
    fragments.set(url, fetch(url).then((response) => {
      if (!response.ok) throw new Error(`${url}: HTTP ${response.status}`);
      return response.text();
    }).catch((error) => { fragments.delete(url); throw error; }));
  }
  return fragments.get(url);
}

function onEvent(event) {
  events.push(event);
  if (events.length > 500) events.shift();
  if (event.type === 'query_refused') {
    const what = [event.table && `table ${event.table}`, event.measures?.length && `measure ${event.measures.join(', ')}`,
      event.dimensions?.length && `by ${event.dimensions.join(', ')}`].filter(Boolean).join(', ');
    report('query refused', `${what ? `${what}: ` : ''}${event.error}`);
  }
}

async function showArtifact(marker) {
  const stage = document.getElementById('oda-stage');
  const { odaArtifact: id, lang = 'en', title = '' } = marker.dataset;
  const base = new URL(`/artifacts/${id}/`, location.href).href;
  let html;
  try {
    html = await fragment(id);
  } catch (error) {
    report('artifact', error.message);
    return;
  }
  if (document.querySelector('[data-oda-artifact]') !== marker) return;  // the reader went elsewhere meanwhile
  shown = id;
  stage.hidden = false;
  const tables = getEngine();
  // First the tables of the artifact (those already loaded with the same file are kept), then the frame
  tables.load(html, { base, lang }).then((result) => {
    for (const error of result?.errors || []) report('table', `<source-table name="${error.name}">: ${error.message}`);
  }, (error) => report('DuckDB', error?.message || error));
  if (dashboard && dashboardLang !== lang) {
    dashboard.destroy();  // numbers, dates and messages follow the language of the frame
    dashboard = null;
  }
  if (dashboard) {
    dashboard.load(html);
  } else {
    dashboard = embedDashboard(stage, {
      html,
      resolveQuery: tables.resolveQuery,
      theme: theme(),
      lang,
      title,
      autoHeight: true,
      onEvent,
      onRuntimeError: (error) => report('script error', `${error.message}${error.line ? ` (line ${error.line})` : ''}`),
    });
    dashboardLang = lang;
  }
  if (dashboard.iframe) dashboard.iframe.title = title;
}

// Starts the engine early on the gallery, and loads the tables of an artifact when the reader points at its card
function warm() {
  const idle = window.requestIdleCallback || ((callback) => setTimeout(callback, 200));
  idle(() => getEngine());
  const seen = new Set();
  const preload = (event) => {
    const link = event.target.closest?.('a[href^="/artifacts/"]');
    const id = link?.getAttribute('href').split('/')[2];
    if (!id || seen.has(id) || shown || !document.querySelector('.card')) return;
    seen.add(id);
    const lang = link.closest('.card')?.dataset.lang || 'en';
    fragment(id).then((html) => {
      if (!shown) getEngine().load(html, { base: new URL(`/artifacts/${id}/`, location.href).href, lang }).catch(() => {});
    }, () => {});
  };
  document.getElementById('oda-main')?.addEventListener('pointerover', preload);
  document.getElementById('oda-main')?.addEventListener('focusin', preload);
}

let pagefind = null;
function mountSearch(element) {
  pagefind ??= new Promise((resolve, reject) => {
    const css = document.createElement('link');
    css.rel = 'stylesheet';
    css.href = '/pagefind/pagefind-ui.css';
    document.head.append(css);
    const script = document.createElement('script');
    script.src = '/pagefind/pagefind-ui.js';
    script.onload = resolve;
    script.onerror = () => { pagefind = null; reject(new Error('no search index')); };
    document.head.append(script);
  });
  pagefind.then(() => {
    if (!element.isConnected || element.childElementCount || !window.PagefindUI) return;
    new window.PagefindUI({ element, showSubResults: false, showImages: true, resetStyles: false,
      translations: { placeholder: 'Search dashboards and sources' } });
  }, () => {});
}

function render() {
  const marker = document.querySelector('[data-oda-artifact]');
  if (marker) {
    showArtifact(marker);
  } else {
    shown = null;
    document.getElementById('oda-stage').hidden = true;
  }
  const search = document.getElementById('search');
  if (search) mountSearch(search);
  if (document.querySelector('.card')) warm();
  showCommunity();
}

// --- Filters of the gallery and the address of the connector --------------------------------------------------

// Topic and language buttons ([data-oda-filter], one choice per group, "" for all) hide the cards that do not match;
// nothing is fetched. Delegated on the document: the buttons come and go with the navigation without reload.
function applyFilters() {
  const chosen = {};
  for (const button of document.querySelectorAll('[data-oda-filter][aria-pressed="true"]')) chosen[button.dataset.odaFilter] = button.dataset.value;
  let shownCards = 0;
  for (const card of document.querySelectorAll('[data-oda-cards] .card')) {
    const ok = (!chosen.topic || (card.dataset.topics || '').split(' ').includes(chosen.topic))
      && (!chosen.lang || card.dataset.lang === chosen.lang)
      && card.dataset.odaHidden !== 'true';  // reported by readers, until a maintainer decides (Community)
    card.hidden = !ok;
    if (ok) shownCards += 1;
  }
  const count = document.querySelector('[data-oda-count]');
  if (count) count.textContent = `${shownCards} dashboard${shownCards === 1 ? '' : 's'}`;
  const empty = document.querySelector('[data-oda-empty]');
  if (empty) empty.hidden = shownCards > 0;
}

document.addEventListener('click', async (event) => {
  const filter = event.target.closest?.('[data-oda-filter]');
  if (filter) {
    for (const button of document.querySelectorAll(`[data-oda-filter="${filter.dataset.odaFilter}"]`)) {
      button.setAttribute('aria-pressed', button === filter ? 'true' : 'false');
    }
    applyFilters();
    return;
  }
  const copy = event.target.closest?.('[data-oda-copy]');
  if (copy) {
    const input = document.getElementById(copy.dataset.odaCopy);
    if (!input) return;
    input.select();
    let done = false;
    try { await navigator.clipboard.writeText(input.value); done = true; } catch { done = document.execCommand?.('copy') || false; }
    copy.textContent = done ? 'Copied' : 'Select and copy';
    setTimeout(() => { copy.textContent = 'Copy'; }, 2000);
  }
});

// --- Navigation without reload -----------------------------------------------------------------------------------

function internal(link) {
  if (!link || (link.target && link.target !== '_self') || link.hasAttribute('download')) return null;
  const url = new URL(link.href, location.href);
  if (url.origin !== location.origin || !/(\/|\.html)$/.test(url.pathname)) return null;
  if (/^\/(pagefind|data|assets)\//.test(url.pathname)) return null;
  return url;
}

async function navigate(url, push) {
  let doc;
  try {
    const response = await fetch(url.href, { headers: { accept: 'text/html' } });
    if (!response.ok || !(response.headers.get('content-type') || '').includes('text/html')) throw new Error();
    doc = new DOMParser().parseFromString(await response.text(), 'text/html');
    if (!['oda-main', 'oda-after', 'oda-site-footer'].every((id) => doc.getElementById(id))) throw new Error();
  } catch {
    location.href = url.href;  // not a page of the Host: an ordinary visit
    return;
  }
  if (push) history.pushState({}, '', url.href);
  document.title = doc.title;
  root.lang = doc.documentElement.lang || 'en';
  for (const id of ['oda-main', 'oda-after', 'oda-site-footer']) document.getElementById(id).replaceWith(doc.getElementById(id));
  // The sections of the header, with the current one (aria-current) of the new page
  const sections = doc.querySelector('header.site nav');
  if (sections) document.querySelector('header.site nav')?.replaceWith(sections);
  // The description, canonical link, Open Graph and Twitter tags and structured data (JSON-LD) of the new page (for
  // the share buttons of the browser and extensions)
  const SOCIAL = 'meta[name="description"], link[rel="canonical"], meta[property^="og:"], meta[name^="twitter:"], script[type="application/ld+json"]';
  document.head.querySelectorAll(SOCIAL).forEach((m) => m.remove());
  const csp = document.head.querySelector('meta[http-equiv="Content-Security-Policy"]');
  const anchor = document.head.querySelector('meta[name="theme-color"]') || csp;
  anchor.after(...[...doc.head.querySelectorAll(SOCIAL)].map((m) => document.importNode(m, true)));
  if (url.hash) document.getElementById(decodeURIComponent(url.hash.slice(1)))?.scrollIntoView();
  else if (push) window.scrollTo(0, 0);
  render();
}

document.addEventListener('click', (event) => {
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const url = internal(event.target.closest?.('a[href]'));
  if (!url || (url.pathname === location.pathname && url.hash)) return;
  event.preventDefault();
  navigate(url, true);
});
addEventListener('popstate', () => navigate(new URL(location.href), false));

// The theme of the reader, given to the frame without reloading it
new MutationObserver(() => dashboard?.setState({ theme: { mode: theme() } }))
  .observe(root, { attributes: true, attributeFilter: ['data-theme'] });

// --- Community: votes, Popular / Recent, reports -----------------------------------------------------------------
//
// Only when the page has the site key of the Turnstile widget (<meta name="oda-turnstile">, written by the build when
// it has the key). Every control is written hidden and shown only once GET /api/counts answers: if the API does not
// answer (not deployed yet, down), nothing is shown and nothing else changes. No cookie: the server keeps a salted
// fingerprint, never the address; this browser remembers its own votes in localStorage (oda-votes), only to show the
// pressed state of the buttons. An artifact that readers reported (hidden in the counts) leaves the gallery; its page
// stays, with a banner.
//
// A vote is instant: the button and its count change at the click (optimistic), then the POST confirms them, or they
// come back with a discreet note if it fails. Its answer carries the new count: /api/counts is not asked again.
// The challenge (Turnstile, managed mode, appearance interaction-only: nothing is shown unless Cloudflare asks for a
// checkbox) takes 2 to 3 s (script, then challenge): its widget is rendered as soon as /api/counts answers on a page
// with vote buttons, and kept (navigation without reload included), so that one valid unused token is ready before
// any click: a token serves once, a new one is asked for right after use, and one is renewed before its 300 s
// (TOKEN_TTL_MS). Reports, rarer, get their own widget when the reader opens the Report box.
// A vote survives a reload or a navigation right after the click: its POST is sent with keepalive (the browser
// finishes it after the page is gone) as soon as a token is ready, and the vote waiting for its confirmation is kept
// in localStorage (oda-vote-pending): the next page shows it and sends it again (the server keeps one vote per
// reader: sending it twice changes nothing).

const TURNSTILE_JS = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';
const VOTES_KEY = 'oda-votes';
const RECENT_KEY = 'oda-vote-counts';  // the counts this browser's votes were answered with, with their time
const RECENT_MS = 3 * 60 * 1000;       // a safety net: /api/counts is never cached at the edge, a few seconds per server instance
const TOKEN_TTL_MS = 270 * 1000;       // a token of Turnstile is valid 300 s: renewed before, a margin for the POST
const PENDING_KEY = 'oda-vote-pending'; // the votes clicked and not confirmed yet: {id: [wanted, shown count, time]}
const PENDING_MS = 10 * 60 * 1000;     // older ones are dropped
const siteKey = () => document.querySelector('meta[name="oda-turnstile"]')?.content || '';
let counts = null;
let countsLoad = null;
let sortBy = 'recent';
let turnstileLoad = null;

function myVotes() {
  try { return new Set(JSON.parse(localStorage.getItem(VOTES_KEY) || '[]')); } catch { return new Set(); }
}

function remember(id, on, votes) {
  const mine = myVotes();
  if (on) mine.add(id); else mine.delete(id);
  try {
    localStorage.setItem(VOTES_KEY, JSON.stringify([...mine]));
    const recent = JSON.parse(localStorage.getItem(RECENT_KEY) || '{}');
    recent[id] = [votes, Date.now()];
    for (const [key, [, at]] of Object.entries(recent)) if (Date.now() - at > RECENT_MS) delete recent[key];
    localStorage.setItem(RECENT_KEY, JSON.stringify(recent));
  } catch { /* private mode: the state is not kept */ }
}

// The count of a vote of this browser answered less than RECENT_MS ago wins over /api/counts, which may predate it
function withRecentVotes(data) {
  try {
    for (const [id, [votes, at]] of Object.entries(JSON.parse(localStorage.getItem(RECENT_KEY) || '{}'))) {
      if (Date.now() - at < RECENT_MS && data[id]) data[id] = { ...data[id], votes };
    }
  } catch { /* nothing kept */ }
  return data;
}

function pendingVotes() {
  try {
    const pending = JSON.parse(localStorage.getItem(PENDING_KEY) || '{}');
    for (const [id, [, , at]] of Object.entries(pending)) if (!(Date.now() - at < PENDING_MS)) delete pending[id];
    return pending;
  } catch { return {}; }
}

function setPending(id, entry) {
  try {
    const pending = pendingVotes();
    if (entry) pending[id] = entry; else delete pending[id];
    if (Object.keys(pending).length) localStorage.setItem(PENDING_KEY, JSON.stringify(pending));
    else localStorage.removeItem(PENDING_KEY);
  } catch { /* private mode: the vote is not kept across a reload */ }
}

function loadCounts() {
  countsLoad ??= fetch('/api/counts', { headers: { accept: 'application/json' } })
    .then((response) => (response.ok ? response.json() : null))
    .then((data) => { counts = data && typeof data.artifacts === 'object' ? withRecentVotes(data.artifacts) : null; return counts; })
    .catch(() => null);
  return countsLoad;
}

function sortCards() {
  const list = document.querySelector('[data-oda-cards]');
  if (!list) return;
  const votes = (card) => counts?.[card.dataset.id]?.votes || 0;
  const recent = (a, b) => (b.dataset.created || '').localeCompare(a.dataset.created || '') || (b.dataset.id || '').localeCompare(a.dataset.id || '');
  const cards = [...list.querySelectorAll('.card')];
  cards.sort(sortBy === 'popular' ? (a, b) => votes(b) - votes(a) || recent(a, b) : recent);
  list.append(...cards);
}

// The votes in flight, by artifact: what the server confirmed (confirmed, votes) and what the reader wants (wanted)
const voting = new Map();

function shownVote(id, mine) {
  const s = voting.get(id);
  if (!s) return { pressed: mine.has(id), n: counts?.[id]?.votes || 0 };
  return { pressed: s.wanted, n: Math.max(0, s.votes + (s.wanted === s.confirmed ? 0 : s.wanted ? 1 : -1)) };
}

function showVotes(id) {
  const mine = myVotes();
  for (const button of document.querySelectorAll('[data-oda-vote]')) {
    if (id && button.dataset.odaVote !== id) continue;
    const { pressed, n } = shownVote(button.dataset.odaVote, mine);
    button.querySelector('[data-oda-votes]').textContent = String(n);
    button.setAttribute('aria-pressed', pressed ? 'true' : 'false');
    button.title = pressed ? 'You voted for this dashboard (click again to take it back)' : 'Vote for this dashboard';
    button.hidden = false;
  }
}

function showCommunity() {
  if (!siteKey() || !document.querySelector('[data-oda-vote], [data-oda-report], [data-oda-sorts]')) return;
  loadCounts().then((data) => {
    if (!data) return;  // the API does not answer: no button, nothing else changes
    showVotes();
    for (const card of document.querySelectorAll('[data-oda-cards] .card')) card.dataset.odaHidden = data[card.dataset.id]?.hidden ? 'true' : 'false';
    for (const element of document.querySelectorAll('[data-oda-sorts], [data-oda-report], [data-oda-community-note]')) element.hidden = false;
    const marker = document.querySelector('[data-oda-artifact]');
    const banner = document.querySelector('[data-oda-hidden-banner]');
    if (banner && marker) banner.hidden = !data[marker.dataset.odaArtifact]?.hidden;
    for (const button of document.querySelectorAll('[data-oda-sort]')) button.setAttribute('aria-pressed', button.dataset.odaSort === sortBy ? 'true' : 'false');
    sortCards();
    if (document.querySelector('[data-oda-cards]')) applyFilters();
    if (document.querySelector('[data-oda-vote]')) tokenWidget('vote');
    resumeVotes(data);
  });
}

function loadTurnstile() {
  turnstileLoad ??= new Promise((resolve, reject) => {
    const script = document.createElement('script');
    script.src = TURNSTILE_JS;
    script.async = true;
    script.onload = () => (window.turnstile ? resolve(window.turnstile) : reject(new Error('The challenge could not be loaded.')));
    script.onerror = () => { turnstileLoad = null; script.remove(); reject(new Error('The challenge could not be loaded.')); };
    document.head.append(script);
  });
  return turnstileLoad;
}

// One Turnstile widget by action (vote, report), rendered once and kept, in a box shown only if Cloudflare asks for a
// checkbox. It holds at most one token; the takers waiting for one get the next ones, in order.
const widgets = new Map();

function tokenWidget(action) {
  let w = widgets.get(action);
  if (w) return w;
  w = { id: null, token: null, at: 0, timer: null, waiters: [] };
  widgets.set(action, w);
  loadTurnstile().then((turnstile) => {
    const box = document.createElement('div');
    box.className = 'challenge';
    box.dataset.odaChallenge = action;
    document.body.append(box);
    try {
      w.id = turnstile.render(box, {
        sitekey: siteKey(), action, theme: theme(), appearance: 'interaction-only', 'refresh-expired': 'auto',
        callback: (token) => tokenReady(w, token),
        'before-interactive-callback': () => box.classList.add('interactive'),
        'after-interactive-callback': () => box.classList.remove('interactive'),
        'expired-callback': () => { w.token = null; },
        'error-callback': () => { tokenFailed(w, new Error('The challenge failed: reload the page and try again.')); return true; },
      });
    } catch (error) {
      tokenFailed(w, error);
    }
  }, (error) => {
    widgets.delete(action);  // loaded again at the next vote
    tokenFailed(w, error);
  });
  return w;
}

function tokenReady(w, token) {
  w.token = token;
  w.at = Date.now();
  clearTimeout(w.timer);
  w.timer = setTimeout(() => renewToken(w), TOKEN_TTL_MS);  // never left to expire unused
  const waiter = w.waiters.shift();
  if (waiter) waiter.resolve(useToken(w));
}

function tokenFailed(w, error) {
  w.token = null;
  for (const waiter of w.waiters.splice(0)) waiter.reject(error);
}

// A new challenge; the token held, if any, is dropped
function renewToken(w) {
  clearTimeout(w.timer);
  w.token = null;
  if (w.id !== null) try { window.turnstile.reset(w.id); } catch { /* removed */ }
}

// The token held, used once: the next one is asked for at once
function useToken(w) {
  const { token } = w;
  renewToken(w);
  return token;
}

// A fresh token for `action`: the one ready, else the next one
function takeToken(action) {
  const w = tokenWidget(action);
  if (w.token && Date.now() - w.at < TOKEN_TTL_MS) return Promise.resolve(useToken(w));
  if (w.token) renewToken(w);  // too old (the timers of a tab in the background run late)
  return new Promise((resolve, reject) => w.waiters.push({ resolve, reject }));
}

async function post(id, what, body) {
  const response = await fetch(`/api/artifacts/${encodeURIComponent(id)}/${what}`, {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
    keepalive: true,  // finished by the browser even if the reader reloads or leaves the page right after the click
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

// A discreet note next to the buttons of an artifact, for a few seconds
function note(id, text) {
  for (const button of document.querySelectorAll('[data-oda-vote]')) {
    if (button.dataset.odaVote !== id) continue;
    button.title = text;
    const span = document.createElement('span');
    span.className = 'vote-note';
    span.setAttribute('role', 'status');
    span.dataset.odaVoteNote = id;
    span.textContent = text;
    button.after(span);
    setTimeout(() => span.remove(), 6000);
  }
}

// At the click: the button changes at once; the votes of this artifact are then sent, one at a time, until the server
// agrees with what the reader wants (a second click while the first is sent takes the vote back)
function vote(button) {
  const id = button.dataset.odaVote;
  let s = voting.get(id);
  if (!s) {
    const confirmed = myVotes().has(id);
    s = { confirmed, votes: counts?.[id]?.votes || 0, wanted: confirmed, running: false };
    voting.set(id, s);
  }
  s.wanted = !s.wanted;
  showVotes(id);
  setPending(id, [s.wanted, shownVote(id, myVotes()).n, Date.now()]);  // until the server confirms what is wanted
  if (!s.running) send(id, s);
}

// The votes a previous page clicked and could not confirm (reloaded or left right after the click): shown as clicked,
// and sent again (what the server holds is unknown: their POST may have arrived or not)
function resumeVotes(data) {
  for (const [id, [wanted, shown]] of Object.entries(pendingVotes())) {
    if (voting.has(id)) continue;
    if (!data[id]) { setPending(id, null); continue; }
    const s = { confirmed: null, votes: Math.max(0, shown - (wanted ? 1 : -1)), wanted, running: false };
    voting.set(id, s);
    showVotes(id);
    send(id, s);
  }
}

async function send(id, s) {
  s.running = true;
  for (const b of document.querySelectorAll(`[data-oda-vote="${CSS.escape(id)}"]`)) b.dataset.odaPending = 'true';
  try {
    for (let round = 0; s.wanted !== s.confirmed && round < 4; round += 1) {
      const on = s.wanted;
      const token = await takeToken('vote');
      const data = await post(id, 'vote', { token, vote: on });
      s.confirmed = data.voted;
      s.votes = data.votes;
      counts = { ...(counts || {}), [id]: { ...(counts?.[id] || {}), votes: data.votes } };
      remember(id, data.voted, data.votes);
    }
    s.wanted = s.confirmed;
    setPending(id, null);
    showVotes(id);
  } catch (error) {
    if (s.confirmed === null) Object.assign(s, { confirmed: myVotes().has(id), votes: counts?.[id]?.votes || 0 });
    s.wanted = s.confirmed;
    setPending(id, null);
    showVotes(id);
    note(id, `Your vote could not be saved: ${error.message}`);
    console.warn(`[open-data-analytics] vote: ${error.message}`);
  } finally {
    s.running = false;
    for (const b of document.querySelectorAll(`[data-oda-vote="${CSS.escape(id)}"]`)) delete b.dataset.odaPending;
  }
}

async function sendReport(send) {
  const box = send.closest('[data-oda-report]');
  const status = box.querySelector('[data-oda-report-status]');
  send.disabled = true;
  status.textContent = '';
  try {
    const token = await takeToken('report');
    await post(box.dataset.odaReport, 'report', { token, reason: box.querySelector('select').value });
    status.textContent = 'Thank you: a maintainer will look at it.';
  } catch (error) {
    status.textContent = error.message;
    send.disabled = false;
  }
}

// Reports: their challenge starts when the reader opens the Report box
document.addEventListener('toggle', (event) => {
  if (siteKey() && event.target.matches?.('[data-oda-report]') && event.target.open) tokenWidget('report');
}, true);

document.addEventListener('click', (event) => {
  const sort = event.target.closest?.('[data-oda-sort]');
  if (sort) {
    sortBy = sort.dataset.odaSort;
    for (const button of document.querySelectorAll('[data-oda-sort]')) button.setAttribute('aria-pressed', button === sort ? 'true' : 'false');
    sortCards();
    return;
  }
  const button = event.target.closest?.('[data-oda-vote]');
  if (button) {
    event.preventDefault();
    vote(button);
    return;
  }
  const send = event.target.closest?.('[data-oda-report-send]');
  if (send) sendReport(send);
});

window.odaHost = {
  events,
  problems,
  navigate: (href) => navigate(new URL(href, location.href), true),
  get engine() { return engine; },
  get dashboard() { return dashboard; },
  get shown() { return shown; },
  get counts() { return counts; },
  tokenReady: (action) => Boolean(widgets.get(action)?.token),
};
render();
