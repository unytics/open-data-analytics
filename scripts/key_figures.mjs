// Key figures of an artifact, as text in its page (scripts/render.mjs), for search engines, Pagefind, assistants
// and readers without JavaScript: the figures of a dashboard are computed in its sandboxed frame, so the page of the
// site holds none of them until this step writes them.
//
// - EXTRACT runs in the frame of the artifact, once every component is settled without error (render.mjs): in the
//   order of the page, its headings and paragraphs (with the values of their <inline-value>), the label and value of
//   each <score-card>, the title and the summary the chart gives to screen readers (aria-label), and the first rows
//   of each table. Only what the components show: nothing is computed here.
// - keyFiguresHtml writes the section "Key figures" / "Chiffres clés" in the language of the page, with the date the
//   values were computed (they are frozen at build time; the dashboard above stays live) and, per source, the date of
//   its data when the build knows it (the refresh of a mirror).
// - injectKeyFigures puts it in the page in place of the text version the build wrote (scripts/build_site.py, between
//   <!--oda-text--> and <!--/oda-text-->, from the source of the fragment): one text of the dashboard, never two. An
//   artifact that fails to render keeps that text version, without figures: nothing is ever made up.

export const MAX_ROWS = 10;
const MAX_TEXT = 600;

// Runs in the frame (page.evaluate): no closure, no import.
export function EXTRACT(maxRows) {
  const SKIP = new Set(['STYLE', 'SCRIPT', 'TEMPLATE', 'SOURCE-TABLE', 'SOURCE-VIEW', 'NOSCRIPT', 'PRE']);
  const BLOCKS = { H1: 'finding', H2: 'heading', H3: 'heading', H4: 'heading', P: 'text', LI: 'text', FIGCAPTION: 'text' };
  const clean = (s) => String(s || '').replace(/\s+/g, ' ').trim();
  const isFilter = (el) => /-filter$/.test(el.localName) || el.localName === 'filter-bar';
  function textOf(node) {
    if (node.nodeType === Node.TEXT_NODE) return node.data;
    if (node.nodeType !== Node.ELEMENT_NODE || SKIP.has(node.tagName) || isFilter(node)) return '';
    if (node.localName === 'inline-value') return (node.shadowRoot?.querySelector('[part="content"]') || node.shadowRoot || node).textContent || '';
    if (node.shadowRoot && node.localName.includes('-')) return '';
    return [...node.childNodes].map(textOf).join('');
  }
  const title = (el, root) => clean(root.querySelector('[part="title"]:not([hidden])')?.textContent) || clean(el.getAttribute('title'));
  const out = [];
  function walk(el) {
    for (const child of el.children) {
      if (SKIP.has(child.tagName) || isFilter(child) || child.hidden) continue;
      const root = child.shadowRoot;
      if (child.localName === 'score-card' && root) {
        const label = clean(root.querySelector('[part="label"]')?.textContent) || clean(child.getAttribute('title'));
        const value = clean(root.querySelector('[part="value"]')?.textContent);
        if (label && /\d/.test(value)) out.push({ kind: 'kpi', label, value });
      } else if (root && root.querySelector('table')) {
        const table = root.querySelector('table');
        const columns = [...table.querySelectorAll('thead th')].map((th) => clean(th.textContent).replace(/\s*[▲▼]$/, ''));
        const rows = [...table.querySelectorAll('tbody tr')].slice(0, maxRows)
          .map((tr) => [...tr.querySelectorAll('td, th')].map((td) => clean(td.textContent)));
        if (rows.length) out.push({ kind: 'table', title: title(child, root), columns, rows });
      } else if (root && root.querySelector('[role="img"][aria-label]')) {
        // The summary BI Components gives to screen readers, without its totals: the sum of a rate or an average means nothing
        const summary = clean(root.querySelector('[role="img"][aria-label]').getAttribute('aria-label'))
          .replace(/,\s*total\s.*?(?=\.(?:\s|$))/g, '');
        out.push({ kind: 'chart', title: title(child, root), summary });
      } else if (root && child.localName.includes('-') && child.localName !== 'inline-value') {
        const t = title(child, root);
        if (t) out.push({ kind: 'chart', title: t, summary: '' });
      } else if (BLOCKS[child.tagName]) {
        const text = clean(textOf(child));
        if (text) out.push({ kind: BLOCKS[child.tagName], text });
      } else {
        walk(child);
      }
    }
  }
  walk(document.body);
  return out;
}

const ESC = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#x27;' };
const e = (s) => String(s).slice(0, MAX_TEXT).replace(/[&<>"']/g, (c) => ESC[c]);

const LABELS = {
  en: {
    title: 'Key figures',
    asof: (date) => `As of ${date}: values computed from the data when this page was built, with the filters at their default; the dashboard above recomputes them live.`,
    mirror: (name, date) => `${name}: Parquet mirror refreshed on ${date}`,
    live: (name, date) => `${name}: read from the publisher's file on ${date}`,
    data: 'Data',
    charts: 'Charts',
  },
  fr: {
    title: 'Chiffres clés',
    asof: (date) => `Au ${date} : valeurs calculées sur les données à la publication de cette page, filtres par défaut ; le tableau de bord ci-dessus les recalcule en direct.`,
    mirror: (name, date) => `${name} : miroir Parquet actualisé le ${date}`,
    live: (name, date) => `${name} : fichier de l'éditeur lu le ${date}`,
    data: 'Données',
    charts: 'Graphiques',
  },
};

export function formatDate(date, lang) {
  const d = typeof date === 'string' ? new Date(`${date}T12:00:00Z`) : date;
  return new Intl.DateTimeFormat(lang === 'fr' ? 'fr-FR' : 'en-GB', { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'Europe/Paris' }).format(d);
}

// The section, or null when the frame gave no figure (no KPI, chart or table): then the page keeps its text version.
export function keyFiguresHtml(items, { lang = 'en', date = new Date(), sources = [] } = {}) {
  const t = LABELS[lang] || LABELS.en;
  if (!items.some((i) => ['kpi', 'chart', 'table'].includes(i.kind))) return null;
  const day = formatDate(date, lang);
  const parts = [];
  let kpis = [];
  let charts = [];
  const flush = () => {
    if (kpis.length) parts.push(`<dl class="oda-kpis">${kpis.map((k) => `<div><dt>${e(k.label)}</dt><dd>${e(k.value)}</dd></div>`).join('')}</dl>`);
    if (charts.length) parts.push(`<ul class="oda-charts" aria-label="${e(t.charts)}">${charts.map((c) => `<li>${c.summary ? e(c.summary) : `<strong>${e(c.title)}</strong>`}</li>`).join('')}</ul>`);
    kpis = [];
    charts = [];
  };
  for (const item of items) {
    if (item.kind === 'kpi') { if (charts.length) flush(); kpis.push(item); continue; }
    if (item.kind === 'chart') { if (kpis.length) flush(); charts.push(item); continue; }
    flush();
    if (item.kind === 'finding') parts.push(`<p class="oda-finding">${e(item.text)}</p>`);
    else if (item.kind === 'heading') parts.push(`<h3>${e(item.text)}</h3>`);
    else if (item.kind === 'text') parts.push(`<p>${e(item.text)}</p>`);
    else if (item.kind === 'table') {
      const head = item.columns.length ? `<thead><tr>${item.columns.map((c) => `<th>${e(c)}</th>`).join('')}</tr></thead>` : '';
      const body = item.rows.map((r) => `<tr>${r.map((c) => `<td>${e(c)}</td>`).join('')}</tr>`).join('');
      parts.push(`${item.title ? `<h3>${e(item.title)}</h3>` : ''}<div class="scroll"><table>${head}<tbody>${body}</tbody></table></div>`);
    }
  }
  flush();
  const data = sources.map((s) => (s.mirror_refreshed ? t.mirror(e(s.title), formatDate(s.mirror_refreshed, lang)) : t.live(e(s.title), day)));
  return `<section class="oda-figures" id="key-figures" lang="${e(lang)}" aria-labelledby="oda-figures-title" data-oda-figures="${e(day)}">
<h2 id="oda-figures-title">${t.title}</h2>
<p class="oda-asof">${e(t.asof(day))}${data.length ? `<br>${t.data}${lang === 'fr' ? ' : ' : ': '}${data.join(lang === 'fr' ? ' ; ' : '; ')}.` : ''}</p>
${parts.join('\n')}
</section>`;
}

const PLACEHOLDER = /<!--oda-figures (\{.*?\})-->/s;
const TEXT = /<!--oda-text-->[\s\S]*?<!--\/oda-text-->\n?/;

// What the build says of the page: its language and its sources ({title, mirror_refreshed}), or null.
export function pageInfo(page) {
  const match = page.match(PLACEHOLDER);
  if (!match) return null;
  try { return JSON.parse(match[1]); } catch { return null; }
}

// The page with its key figures in place of its text version, or null when the page has no place for them.
export function injectKeyFigures(page, section) {
  if (!PLACEHOLDER.test(page) || !TEXT.test(page)) return null;
  return page.replace(PLACEHOLDER, () => section).replace(TEXT, '');
}
