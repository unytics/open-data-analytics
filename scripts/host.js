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
      && (!chosen.lang || card.dataset.lang === chosen.lang);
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

window.odaHost = {
  events,
  problems,
  navigate: (href) => navigate(new URL(href, location.href), true),
  get engine() { return engine; },
  get dashboard() { return dashboard; },
  get shown() { return shown; },
};
render();
