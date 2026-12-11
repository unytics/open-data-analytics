// The favicons, the image for social networks and the capture of the hero of the home page, made from the logos of
// static/ and a real dashboard of the published site.
//
//   node scripts/brand_assets.mjs [--site-url https://opendata.unytics.io] [--artifact renewables-europe] [--out static]
//                                 [--only icons,og,hero]
//
// Two logos, both in static/ (build_site.py copies static/ to the root of the site):
// - favicon.svg: the mark of the header of the site (MARK of build_site.py: the cyan of BI Components, #0e7490, a
//   rounded square with three white bars), source of favicon.ico (16, 32 and 48 px, PNG inside the ICO) and
//   apple-touch-icon.png (180 px, on white: iOS rounds the corners and does not like transparency);
// - logo.svg: the logo of Open Data Analytics on unytics.io (the amber hexagon, #f59e0b, of .opendata-color, with three
//   white bars), on the image for social networks and in the hero of the home page.
// This script writes, next to them:
// - icons: favicon.ico and apple-touch-icon.png;
// - og: og-image.png, 1200x630, under 300 KB, for og:image and twitter:image: the logo and name, the headline of the
//   home page, one line, unytics.io and BI Components, and a capture of a dashboard of the published site (--artifact);
// - hero: hero-light-720.webp, hero-light-1440.webp, hero-light.jpg and the same in dark: the capture of the same
//   dashboard, light and dark, for the hero of the home page (HERO_SHOT of build_site.py: same sizes, 1440x940).
// Each capture is the frame of the artifact as a reader sees it, once every component has settled. Run it by hand
// when a logo or the look of the site changes (--only to remake a part), and commit the files; neither CI nor deploy
// runs it.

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
const ONLY = new Set(opt('--only', 'icons,og,hero').split(','));
const HERO_W = 1440, HERO_H = 940; // HERO_SHOT of build_site.py
const MAX_HERO = 250_000;
const HEADLINE = 'Analyze open data from your Claude or ChatGPT'; // HEADLINE of build_site.py
const KEEP = 'Claude or ChatGPT'; // on one line (KEEP of build_site.py)

// The colours of BI Components on the site (BASE_CSS of build_site.py) and the version of its font
const INK = '#0f172a', MUTED = '#475569', ACCENT = '#0e7490', TINT = '#ecf8fb', RULE = '#e2e8f0';
const catalog = await readFile(join(ROOT, 'scripts', 'catalog.py'), 'utf-8');
const VERSION = catalog.match(/BI_COMPONENTS_VERSION = "([^"]+)"/)[1];
const INTER = `https://cdn.jsdelivr.net/npm/bi-components@${VERSION}/dist/inter.woff2`;

const dataUrl = async (name) => 'data:image/svg+xml;base64,' + (await readFile(join(OUT, name))).toString('base64');
const svgUrl = await dataUrl('favicon.svg');
const logoUrl = await dataUrl('logo.svg');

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

// The frame of the artifact on the published site, once its components have settled, in the theme given (the choice
// of the reader, kept by theme.js in localStorage). `clip`: 'stage' (the stage, as on the image for social networks)
// or 'frame' (the frame alone, for the hero), `height` in CSS pixels.
async function capture(browser, { theme = 'light', clip = 'stage', width = 1180, height = 780, scale = 1 } = {}) {
  const ctx = await browser.newContext({ viewport: { width, height: 1000 }, deviceScaleFactor: scale, locale: 'en-US', timezoneId: 'Europe/Paris', colorScheme: theme });
  await ctx.route('https://plausible.io/**', (route) => route.fulfill({ status: 202, contentType: 'text/javascript', body: '' }));
  await ctx.addInitScript((t) => { try { localStorage.setItem('oda-theme', t); } catch {} }, theme);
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
  const box = await page.locator(clip === 'frame' ? '#oda-stage iframe' : '#oda-stage').boundingBox();
  const shot = await page.screenshot({ type: 'png', fullPage: true, clip: { x: Math.round(box.x), y: Math.round(box.y), width: Math.round(box.width), height } });
  await ctx.close();
  return shot;
}

// A PNG resized to `width` x `height` (cover, from the top) and encoded by Chromium: image/webp or image/jpeg
async function encode(browser, pngData, type, width, height, quality) {
  const page = await browser.newPage();
  const b64 = await page.evaluate(async ({ src, type, width, height, quality }) => {
    const img = new Image();
    img.src = src;
    await img.decode();
    const canvas = document.createElement('canvas');
    canvas.width = width; canvas.height = height;
    const g = canvas.getContext('2d');
    g.imageSmoothingQuality = 'high';
    const sh = Math.min(img.naturalHeight, img.naturalWidth * height / width);
    g.drawImage(img, 0, 0, img.naturalWidth, sh, 0, 0, width, height);
    const url = canvas.toDataURL(type, quality);
    if (!url.startsWith(`data:${type}`)) throw new Error(`${type} is not supported by this Chromium`);
    return url.split(',')[1];
  }, { src: 'data:image/png;base64,' + pngData.toString('base64'), type, width, height, quality });
  await page.close();
  return Buffer.from(b64, 'base64');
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
<div class="brand"><img class="logo" src="${logoUrl}" alt="">Open Data Analytics</div>
<h1>${HEADLINE.replace(KEEP, `<span style="white-space:nowrap">${KEEP}</span>`)}</h1>
<p>Public data, live dashboards, reviewed and shared with everyone.</p>
</div>
<div class="foot"><span>opendata.unytics.io</span><span>·</span><span>Made with <b>BI Components</b></span></div>
<div class="shot"><div class="bar"><i></i><i></i><i></i><span>opendata.unytics.io/artifacts/${ARTIFACT}/</span></div><img src="${shotUrl}" alt=""></div>
</div>`;
}

const browser = await chromium.launch();
const written = [];
try {
  if (ONLY.has('icons')) {
    const icons = [];
    for (const size of [16, 32, 48]) {
      icons.push({ size, data: await png(browser, `<img src="${svgUrl}" width="${size}" height="${size}" style="display:block">`, size, size, true) });
    }
    await writeFile(join(OUT, 'favicon.ico'), ico(icons));
    await writeFile(join(OUT, 'apple-touch-icon.png'),
      await png(browser, `<img src="${svgUrl}" width="140" height="140" style="display:block;margin:20px">`, 180, 180));
    written.push('favicon.ico (16, 32, 48)', 'apple-touch-icon.png (180)');
  }
  if (ONLY.has('og')) {
    const shot = await capture(browser);
    const og = await png(browser, socialCard('data:image/png;base64,' + shot.toString('base64')), 1200, 630);
    if (og.length > MAX_OG) throw new Error(`og-image.png is ${Math.round(og.length / 1000)} KB, over ${MAX_OG / 1000} KB`);
    await writeFile(join(OUT, 'og-image.png'), og);
    written.push(`og-image.png (1200x630, ${Math.round(og.length / 1000)} KB)`);
  }
  if (ONLY.has('hero')) {
    for (const theme of ['light', 'dark']) {
      // The frame 1120 px wide at 2x, cut at HERO_W x HERO_H
      const shot = await capture(browser, { theme, clip: 'frame', width: 1200, height: Math.round(1120 * HERO_H / HERO_W), scale: 2 });
      for (const [name, type, w, q] of [[`hero-${theme}-1440.webp`, 'image/webp', HERO_W, 0.8], [`hero-${theme}-720.webp`, 'image/webp', HERO_W / 2, 0.82],
        [`hero-${theme}.jpg`, 'image/jpeg', HERO_W / 2, 0.82]]) {
        const data = await encode(browser, shot, type, w, Math.round(w * HERO_H / HERO_W), q);
        if (data.length > MAX_HERO) throw new Error(`${name} is ${Math.round(data.length / 1000)} KB, over ${MAX_HERO / 1000} KB`);
        await writeFile(join(OUT, name), data);
        written.push(`${name} (${Math.round(data.length / 1000)} KB)`);
      }
    }
  }
  console.log(`wrote ${OUT} (${ARTIFACT}): ${written.join(', ')}`);
} finally {
  await browser.close();
}
