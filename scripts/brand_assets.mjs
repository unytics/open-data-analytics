// The favicons and the image for social networks of the site, made from static/favicon.svg and a real dashboard.
//
//   node scripts/brand_assets.mjs [--site-url https://opendata.unytics.io] [--artifact renewables-europe] [--out static]
//
// static/favicon.svg is the source: the logo of Open Data Analytics on unytics.io (the amber hexagon, #f59e0b, of
// .opendata-color, with three white bars, a little wider here to stay readable at 16 px). This script writes, next
// to it (build_site.py copies static/ to the root of the site):
// - favicon.ico: 16, 32 and 48 px (PNG inside the ICO), for browsers and tools that ask for /favicon.ico;
// - apple-touch-icon.png: 180 px, the logo on white (iOS rounds the corners and does not like transparency);
// - og-image.png: 1200x630, under 300 KB, for og:image and twitter:image: the logo and name, the headline of the
//   home page, one line, unytics.io and BI Components, and a capture of a dashboard of the published site (--artifact), as a
//   reader sees it, taken from its sandboxed frame once every component has settled.
// Run it by hand when the logo or the look of the site changes, and commit the files; neither CI nor deploy runs it.

import { chromium } from 'playwright';
import { readFile, writeFile } from 'node:fs/promises';
import { join, resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { dashboardFrame } from './theme_check.mjs';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const args = process.argv.slice(2);
const opt = (name, dflt) => { const i = args.indexOf(name); return i >= 0 ? args[i + 1] : dflt; };
const SITE_URL = opt('--site-url', 'https://opendata.unytics.io').replace(/\/$/, '');
const ARTIFACT = opt('--artifact', 'renewables-europe');
const OUT = resolve(ROOT, opt('--out', 'static'));
const MAX_OG = 300_000;
const HEADLINE = 'Open data, analyzed from your Claude or ChatGPT'; // HEADLINE of build_site.py

// The colours of BI Components on the site (BASE_CSS of build_site.py) and the version of its font
const INK = '#0f172a', MUTED = '#475569', ACCENT = '#0e7490', TINT = '#ecf8fb', RULE = '#e2e8f0';
const catalog = await readFile(join(ROOT, 'scripts', 'catalog.py'), 'utf-8');
const VERSION = catalog.match(/BI_COMPONENTS_VERSION = "([^"]+)"/)[1];
const INTER = `https://cdn.jsdelivr.net/npm/bi-components@${VERSION}/dist/inter.woff2`;

const svg = await readFile(join(OUT, 'favicon.svg'), 'utf-8');
const svgUrl = 'data:image/svg+xml;base64,' + Buffer.from(svg).toString('base64');

async function png(browser, html, width, height, transparent = false) {
  const page = await browser.newPage({ viewport: { width, height }, deviceScaleFactor: 1 });
  await page.setContent(`<!DOCTYPE html><html><head><style>html,body{margin:0;width:${width}px;height:${height}px;overflow:hidden;background:${transparent ? 'transparent' : '#fff'}}</style></head><body>${html}</body></html>`);
  await page.evaluate(() => Promise.all([...document.images].map((i) => i.decode())).then(() => document.fonts.ready));
  const out = await page.screenshot({ type: 'png', omitBackground: transparent });
  await page.close();
  return out;
}

// An ICO whose images are PNG (every browser since 2010 reads them)
function ico(images) {
  const header = Buffer.alloc(6 + 16 * images.length);
  header.writeUInt16LE(0, 0); header.writeUInt16LE(1, 2); header.writeUInt16LE(images.length, 4);
  let offset = header.length;
  images.forEach(({ size, data }, i) => {
    const e = 6 + 16 * i;
    header.writeUInt8(size >= 256 ? 0 : size, e); header.writeUInt8(size >= 256 ? 0 : size, e + 1);
    header.writeUInt16LE(1, e + 4); header.writeUInt16LE(32, e + 6);
    header.writeUInt32LE(data.length, e + 8); header.writeUInt32LE(offset, e + 12);
    offset += data.length;
  });
  return Buffer.concat([header, ...images.map((i) => i.data)]);
}

// The frame of the artifact on the published site, once its components have settled
async function capture(browser) {
  const ctx = await browser.newContext({ viewport: { width: 1180, height: 1000 }, deviceScaleFactor: 1, locale: 'en-US', timezoneId: 'Europe/Paris', colorScheme: 'light' });
  await ctx.route('https://plausible.io/**', (route) => route.fulfill({ status: 202, contentType: 'text/javascript', body: '' }));
  const page = await ctx.newPage();
  await page.goto(`${SITE_URL}/artifacts/${ARTIFACT}/`, { waitUntil: 'domcontentloaded' });
  const t0 = Date.now();
  for (;;) {
    if (Date.now() - t0 > 90_000) throw new Error(`${ARTIFACT}: the dashboard did not settle in 90 s`);
    const frame = await dashboardFrame(page);
    const states = frame ? await frame.evaluate(() => [...document.querySelectorAll('[data-state]')].map((e) => e.dataset.state)).catch(() => []) : [];
    if (states.length && states.every((s) => s === 'ready' || s === 'idle' || s === 'done' || !['loading', 'waiting'].includes(s))) {
      if (states.some((s) => s === 'error' || s === 'empty')) throw new Error(`${ARTIFACT}: a component ended in error or empty`);
      break;
    }
    await page.waitForTimeout(250);
  }
  await page.waitForTimeout(2000); // the charts finish their animation
  const box = await page.locator('#oda-stage').boundingBox();
  const shot = await page.screenshot({ type: 'png', fullPage: true, clip: { x: Math.round(box.x), y: Math.round(box.y), width: Math.round(box.width), height: 780 } });
  await ctx.close();
  return shot;
}

function socialCard(shotUrl) {
  return `<style>
@font-face{font-family:Inter;src:url("${INTER}") format("woff2");font-weight:100 900}
.card{position:relative;width:1200px;height:630px;overflow:hidden;font-family:Inter,system-ui,sans-serif;color:${INK};background:${TINT}}
.left{position:absolute;left:64px;top:0;bottom:0;width:470px;display:flex;flex-direction:column;justify-content:center;gap:0}
.brand{display:flex;align-items:center;gap:14px;font-size:24px;font-weight:700;letter-spacing:-.01em;margin-bottom:28px}
.logo{width:56px;height:56px}
h1{font-size:56px;line-height:1.04;letter-spacing:-.03em;font-weight:780;margin:0 0 22px}
p{font-size:24px;line-height:1.38;color:${MUTED};margin:0}
.foot{position:absolute;left:64px;bottom:44px;font-size:19px;color:${MUTED};display:flex;gap:10px;align-items:center}
.foot b{color:${ACCENT};font-weight:650}
.shot{position:absolute;left:590px;top:72px;width:700px;border-radius:14px;overflow:hidden;background:#fff;border:1px solid ${RULE};box-shadow:0 24px 60px -18px rgba(15,23,42,.35),0 2px 6px rgba(15,23,42,.08)}
.shot .bar{height:30px;display:flex;gap:7px;align-items:center;padding:0 14px;border-bottom:1px solid ${RULE};background:#f8fafc}
.shot .bar i{width:10px;height:10px;border-radius:50%;background:#cbd5e1}
.shot .bar span{margin-left:12px;font-size:13px;color:${MUTED}}
.shot img{display:block;width:700px}
.stripe{position:absolute;left:0;top:0;width:100%;height:8px;background:${ACCENT}}
</style>
<div class="card">
<div class="stripe"></div>
<div class="left">
<div class="brand"><img class="logo" src="${svgUrl}" alt="">Open Data Analytics</div>
<h1>${HEADLINE}</h1>
<p>Public data, live dashboards, reviewed and shared with everyone.</p>
</div>
<div class="foot"><span>opendata.unytics.io</span><span>·</span><span>Made with <b>BI Components</b></span></div>
<div class="shot"><div class="bar"><i></i><i></i><i></i><span>opendata.unytics.io/artifacts/${ARTIFACT}/</span></div><img src="${shotUrl}" alt=""></div>
</div>`;
}

const browser = await chromium.launch();
try {
  const icons = [];
  for (const size of [16, 32, 48]) {
    icons.push({ size, data: await png(browser, `<img src="${svgUrl}" width="${size}" height="${size}" style="display:block">`, size, size, true) });
  }
  await writeFile(join(OUT, 'favicon.ico'), ico(icons));
  await writeFile(join(OUT, 'apple-touch-icon.png'),
    await png(browser, `<img src="${svgUrl}" width="140" height="140" style="display:block;margin:20px">`, 180, 180));

  const shot = await capture(browser);
  const og = await png(browser, socialCard('data:image/png;base64,' + shot.toString('base64')), 1200, 630);
  if (og.length > MAX_OG) throw new Error(`og-image.png is ${Math.round(og.length / 1000)} KB, over ${MAX_OG / 1000} KB`);
  await writeFile(join(OUT, 'og-image.png'), og);
  console.log(`wrote ${OUT}: favicon.ico (16, 32, 48), apple-touch-icon.png (180), og-image.png (1200x630, ${Math.round(og.length / 1000)} KB, ${ARTIFACT})`);
} finally {
  await browser.close();
}
