// The Host of the site (written to _site/assets/host.js by scripts/build_site.py, which fills in the address of
// bi-components-host.js of BI_COMPONENTS_VERSION). Every page of the site loads it: the gallery, the sources and the
// page of each artifact.
//
// - Each artifact (artifacts/<id>/dashboard.html, a fragment) is shown by embedDashboard in a sandboxed frame of
//   BI Components: an opaque origin, no network (connect-src 'none'), no access to this page. Its inline scripts run
//   there. Its <source-table> and <source-view> stay here: createDuckDBEngine runs DuckDB-WASM in this page, loads the
//   tables, and answers the queries of the frame (safe SQL on the tables of the artifact only: validateTableSpec).
// - Navigation without reload (history.pushState): a click on a link of the site fetches the next page and swaps its
//   content (#oda-main, #oda-after, and the footer, in the language of the page). DuckDB-WASM, the tables already loaded and the embedded dashboard (#oda-stage) stay: the
//   next artifact is loaded by dashboard.load (which, since BI Components 1.18.0, puts it in a new frame). Every page still exists as a file, for direct links,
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
    return;
  }
  const prompt = event.target.closest?.('[data-oda-copy-prompt]');
  if (prompt) await copyPrompt(prompt);
});

// The copy button of an example prompt (prompt_box of build_site.py): copies the text of [data-oda-prompt], without
// the decorative quotes around it, then shows "Copied" for a moment and says it to screen readers.
async function copyPrompt(button) {
  const text = button.closest('.prompt')?.querySelector('[data-oda-prompt]')?.textContent.replace(/\s+/g, ' ').trim();
  if (!text) return;
  let done = false;
  try {
    await navigator.clipboard.writeText(text);
    done = true;
  } catch {
    done = copyWithSelection(text);
  }
  const label = button.dataset.label || button.getAttribute('aria-label');
  button.dataset.label = label;
  clearTimeout(button.copiedTimer);
  if (done) button.setAttribute('data-copied', '');
  button.setAttribute('aria-label', done ? 'Copied' : 'Copy failed: select the text');
  announce(done ? 'Prompt copied to the clipboard' : 'Copy failed: select the text of the prompt');
  button.copiedTimer = setTimeout(() => {
    button.removeAttribute('data-copied');
    button.setAttribute('aria-label', label);
  }, 2000);
}

// Without the Clipboard API (an old browser, a page not served over https): a hidden read-only text area, selected
// with setSelectionRange (iOS Safari), its font at 16px so that iOS does not zoom.
function copyWithSelection(text) {
  const area = document.createElement('textarea');
  area.value = text;
  area.setAttribute('readonly', '');
  area.style.cssText = 'position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;font-size:16px;border:0;padding:0';
  document.body.append(area);
  const focused = document.activeElement;
  area.focus();
  area.select();
  area.setSelectionRange(0, text.length);
  let done = false;
  try { done = document.execCommand('copy'); } catch { done = false; }
  area.remove();
  focused?.focus?.();
  return done;
}

function announce(message) {
  let status = document.getElementById('oda-copy-status');
  if (!status) {
    status = document.createElement('span');
    status.id = 'oda-copy-status';
    status.className = 'sr-only';
    status.setAttribute('role', 'status');
    document.body.append(status);
  }
  status.textContent = '';
  setTimeout(() => { status.textContent = message; }, 50);
}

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
// fingerprint, never the address. An artifact that readers reported (hidden in the counts) leaves the gallery; its page
// stays, with a banner.
//
// The server is the single source of truth of the votes: the buttons and their counts show the last answer of the
// server, nothing else: /api/counts at load (the counts, and `mine`: the dashboards this reader voted for, from their
// fingerprint), then the answer of each vote ({voted, votes}, committed by the server). This browser keeps no vote state
// of its own (no localStorage: the keys of earlier versions are removed at load), shows nothing before the server
// answers, and never sends a vote again by itself. At the click the button is busy (disabled, « … ») and the POST
// leaves at once with the token prepared at load; on its answer the button shows `voted` and `votes`; on a failure it
// shows the last answer of the server again, with a short note. The POST is sent with keepalive (the browser finishes
// it after the page is gone): a reload right after the click shows what the server holds then.
// The challenge (Turnstile, managed mode, appearance interaction-only: nothing is shown unless Cloudflare asks for a
// checkbox) takes 2 to 3 s (script, then challenge): its widget is rendered as soon as /api/counts answers on a page
// with vote buttons, and kept (navigation without reload included), so that one valid unused token is ready before
// any click: a token serves once, a new one is asked for right after use, and one is renewed before its 300 s
// (TOKEN_TTL_MS). Reports, rarer, get their own widget when the reader opens the Report box.

const TURNSTILE_JS = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit';
const TOKEN_TTL_MS = 270 * 1000;       // a token of Turnstile is valid 300 s: renewed before, a margin for the POST
// The vote state that earlier versions kept in this browser: removed at load, never read
for (const key of ['oda-votes', 'oda-vote-counts', 'oda-vote-pending']) try { localStorage.removeItem(key); } catch { /* none */ }
const siteKey = () => document.querySelector('meta[name="oda-turnstile"]')?.content || '';
let counts = null;                     // {id: {votes, reports, hidden}}: the last answer of the server
let mine = new Set();                  // the dashboards this reader voted for, as the server last said
let countsLoad = null;
let sortBy = 'recent';
let turnstileLoad = null;
const busy = new Set();                // the artifacts whose vote is being sent

function loadCounts() {
  countsLoad ??= fetch('/api/counts', { headers: { accept: 'application/json' }, cache: 'no-store' })
    .then((response) => (response.ok ? response.json() : null))
    .then((data) => {
      counts = data && typeof data.artifacts === 'object' ? data.artifacts : null;
      mine = new Set(Array.isArray(data?.mine) ? data.mine : []);
      return counts;
    })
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

function showVotes(id) {
  for (const button of document.querySelectorAll('[data-oda-vote]')) {
    const aid = button.dataset.odaVote;
    if (id && aid !== id) continue;
    const pressed = mine.has(aid);
    const sending = busy.has(aid);
    button.querySelector('[data-oda-votes]').textContent = sending ? '…' : String(counts?.[aid]?.votes || 0);
    button.setAttribute('aria-pressed', pressed ? 'true' : 'false');
    button.disabled = sending;
    if (sending) button.setAttribute('aria-busy', 'true'); else button.removeAttribute('aria-busy');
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

// At the click: busy, the POST leaves at once (with the token prepared at load), then the answer of the server is shown;
// on a failure, its last answer again, with a note
async function vote(button) {
  const id = button.dataset.odaVote;
  if (busy.has(id) || !counts) return;
  const on = !mine.has(id);
  busy.add(id);
  showVotes(id);
  try {
    const token = await takeToken('vote');
    const data = await post(id, 'vote', { token, vote: on });
    if (typeof data.voted !== 'boolean' || typeof data.votes !== 'number') throw new Error('unexpected answer');
    counts = { ...counts, [id]: { ...(counts[id] || {}), votes: data.votes } };
    if (data.voted) mine.add(id); else mine.delete(id);
  } catch (error) {
    note(id, `Your vote could not be saved: ${error.message}`);
    console.warn(`[open-data-analytics] vote: ${error.message}`);
  } finally {
    busy.delete(id);
    showVotes(id);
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
  get mine() { return [...mine]; },
  tokenReady: (action) => Boolean(widgets.get(action)?.token),
};
render();
