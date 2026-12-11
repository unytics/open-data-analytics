// Light and dark: every page of the site is light by default, for everyone, whatever the browser prefers
// (<html data-theme="light">, written by the build), and the button [data-oda-theme-toggle] of the header switches the
// page to dark; theme.js keeps the choice for the other pages, and the Host gives it to the frame of the artifact
// (setState({ theme })). Used by render.mjs (each artifact) and check_site.mjs (the gallery and a source page), in a
// browser that prefers dark: the page must first be light, its background and its first card (in the frame of the
// artifact, when there is one) both; after a click on the button, both dark.

// The backgrounds of the page and of its first card (`cards`: a score-card, a chart, a table...), each 'light' or
// 'dark'. Any CSS colour (color-mix(), oklab()...) is resolved by painting it on a canvas; a transparent body shows
// the root.
export const THEME_CHECK = (cards) => {
  const selector = cards || 'score-card, bar-chart, line-chart, area-chart, data-table, pie-chart, scatter-chart, value-filter, period-filter';
  const canvas = document.createElement('canvas');
  canvas.width = canvas.height = 1;
  const g = canvas.getContext('2d', { willReadFrequently: true });
  const rgba = (color) => { g.clearRect(0, 0, 1, 1); g.fillStyle = 'rgba(0,0,0,0)'; g.fillStyle = color; g.fillRect(0, 0, 1, 1); return [...g.getImageData(0, 0, 1, 1).data]; };
  const luminance = ([r, gr, b]) => (0.2126 * r + 0.7152 * gr + 0.0722 * b) / 255;
  const background = (el) => { const c = rgba(getComputedStyle(el).backgroundColor); return c[3] === 0 ? null : c; };
  const tone = (c) => (c ? (luminance(c) < 0.5 ? 'dark' : 'light') : null);
  const card = [...document.querySelectorAll(selector)].map(background).find(Boolean);
  return {
    theme: document.documentElement.getAttribute('data-theme'),
    page: tone(background(document.body) || background(document.documentElement)),
    card: tone(card),
  };
};

// The frame of embedDashboard that holds the artifact (the Host writes two nested frames: the inner one is marked
// <meta name="bi-components" content="embedded">), or null
export async function dashboardFrame(page) {
  for (const frame of page.frames()) {
    if (frame === page.mainFrame()) continue;
    try {
      if (await frame.evaluate(() => Boolean(document.querySelector('meta[name="bi-components"][content="embedded"]')))) return frame;
    } catch { /* a frame being replaced */ }
  }
  return null;
}

// The page, and the components of the frame of the artifact when there is one
export async function seeTheme(page, cards) {
  const seen = await page.evaluate(THEME_CHECK, cards);
  const frame = cards ? null : await dashboardFrame(page);
  if (frame) {
    const inner = await frame.evaluate(THEME_CHECK, undefined);
    seen.card = inner.card;
  }
  return seen;
}

export function themeProblems(seen, expected, where = '') {
  const problems = [];
  const at = where ? `${where}: ` : '';
  if (seen.page !== expected) problems.push(`${at}${expected} theme expected, the page background is ${seen.page || 'not painted'}`);
  if (seen.card && seen.card !== expected) problems.push(`${at}${expected} theme expected, the components are ${seen.card}`);
  return problems;
}

// In a page of a browser that prefers dark: light first, then dark after a click on the switch.
export async function checkThemeSwitch(page, cards, where = '') {
  const problems = themeProblems(await seeTheme(page, cards), 'light', `${where} (browser in dark mode, before the switch)`);
  const toggle = page.locator('[data-oda-theme-toggle]').first();
  if (!(await toggle.count())) return [...problems, `${where}: no light/dark button`];
  await toggle.click();
  await page.waitForTimeout(600);
  problems.push(...themeProblems(await seeTheme(page, cards), 'dark', `${where} (after the switch)`));
  return problems;
}
