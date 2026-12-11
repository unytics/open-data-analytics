// Tests of scripts/render.mjs and of the sandbox, on the fixtures of tests/fixtures/artifacts (never published):
//
//   node --test tests/render.test.mjs        (after npm ci and npx playwright install chromium)
//
// - render.mjs fails on an artifact whose query the Host refuses (a function outside the safe list), on a table the
//   artifact does not declare, and on a script that throws, and says which component and the exact error, in its
//   output and in the Markdown of $GITHUB_STEP_SUMMARY;
// - a script of an artifact runs (inline), but in its sandboxed frame: no network, no access to the page of the site.
import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync, spawnSync } from 'node:child_process';
import { createServer } from 'node:http';
import { mkdtempSync, readFileSync, rmSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve, dirname, extname } from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const WORK = mkdtempSync(join(tmpdir(), 'oda-render-'));
const SITE = join(WORK, 'site');

before(() => {
  execFileSync(process.env.PYTHON || 'python', ['scripts/build_site.py', '--artifacts', 'tests/fixtures/artifacts', '--out', SITE], { cwd: ROOT, stdio: 'inherit' });
});
after(() => rmSync(WORK, { recursive: true, force: true }));

function render(id) {
  const summary = join(WORK, `${id}.md`);
  const run = spawnSync(process.execPath, ['scripts/render.mjs', '--site', SITE, '--only', id, '--retries', '0', '--no-download', '--timeout', '60'],
    { cwd: ROOT, encoding: 'utf8', env: { ...process.env, GITHUB_STEP_SUMMARY: summary } });
  let markdown = '';
  try { markdown = readFileSync(summary, 'utf8'); } catch { /* none */ }
  return { status: run.status, out: run.stdout + run.stderr, markdown };
}

test('a query refused by the Host (a function outside the safe list) fails, with the component and the error', () => {
  const { status, out, markdown } = render('refused-function');
  assert.equal(status, 1, out);
  assert.match(out, /FAIL refused-function/);
  assert.match(out, /<score-card> "Refused function" ended in state error: Forbidden function "md5" in expression: max\(md5\(country\)\)/);
  assert.match(out, /Host: query refused: table co2, measure max\(md5\(country\)\)/);
  assert.match(markdown, /refused-function/);
  assert.match(markdown, /Forbidden function "md5"/);
});

test('a table the artifact does not declare fails, with the component and the error', () => {
  const { status, out, markdown } = render('unknown-table');
  assert.equal(status, 1, out);
  assert.match(out, /<score-card> "Unknown table" ended in state error: Table "nope" is not available: the dashboard declares "co2"/);
  assert.match(markdown, /Table "nope" is not available/);
});

test('a script of the artifact that throws fails', () => {
  const { status, out } = render('script-error');
  assert.equal(status, 1, out);
  assert.match(out, /boom from the artifact/);
});

const TYPES = { '.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.parquet': 'application/octet-stream' };

test('a script of an artifact runs in its sandbox: no network, no access to the page of the site', async () => {
  const server = createServer((req, res) => {
    try {
      let file = join(SITE, decodeURIComponent(new URL(req.url, 'http://x').pathname));
      if (statSync(file).isDirectory()) file = join(file, 'index.html');
      res.writeHead(200, { 'content-type': TYPES[extname(file)] || 'application/octet-stream' });
      res.end(readFileSync(file));
    } catch { res.writeHead(404); res.end(); }
  });
  await new Promise((ok) => server.listen(0, '127.0.0.1', ok));
  const proxy = process.env.HTTPS_PROXY || process.env.https_proxy;
  const browser = await chromium.launch(proxy ? { proxy: { server: proxy, bypass: '127.0.0.1,localhost' } } : {});
  try {
    const page = await browser.newPage();
    const requests = [];
    page.on('request', (r) => requests.push(r.url()));
    await page.goto(`http://127.0.0.1:${server.address().port}/artifacts/sandbox-probe/`);
    let probe = null;
    for (let i = 0; i < 120 && !probe; i++) {
      for (const frame of page.frames()) {
        const text = await frame.evaluate(() => document.getElementById('probe')?.textContent).catch(() => null);
        if (text && text !== 'running') probe = JSON.parse(text);
      }
      if (!probe) await page.waitForTimeout(250);
    }
    assert.ok(probe, 'the inline script of the artifact did not run');
    assert.equal(probe.inline, true);
    assert.equal(probe.fetch, 'blocked', 'fetch to another site');
    assert.equal(probe.fetchSite, 'blocked', 'fetch to the site itself');
    assert.equal(probe.parent, 'blocked', 'window.parent.document');
    assert.equal(probe.top, 'blocked', 'window.top.location');
    assert.equal(probe.storage, 'blocked', 'localStorage of an opaque origin');
    assert.ok(!requests.some((url) => url.startsWith('https://example.org')), 'a request left the frame');
    // The page of the site is untouched, and the component of the artifact still got its figure through the Host
    assert.equal(await page.evaluate(() => typeof window.odaHost), 'object');
  } finally {
    await browser.close();
    server.close();
  }
});

// The key figures (scripts/key_figures.mjs): read from the frame of an artifact rendered without error, written into
// its page in place of the text version of the build; an artifact that fails keeps its text version, without figures.
test('the key figures of an artifact rendered without error are written into its page, as text', () => {
  const page = join(SITE, 'artifacts', 'key-figures', 'index.html');
  const before = readFileSync(page, 'utf8');
  assert.match(before, /<!--oda-figures \{"lang": "en", "sources": \[\{"title": "Our World in Data, CO₂ emissions", "mirror_refreshed": "\d{4}-\d{2}-\d{2}"\}\]\}-->/);
  assert.match(before, /<!--oda-text--><details>/);
  const { status, out } = render('key-figures');
  assert.equal(status, 0, out);
  assert.match(out, /key figures: 1 values, 1 charts, 1 tables/);
  const html = readFileSync(page, 'utf8');
  const section = html.slice(html.indexOf('<section class="oda-figures"'), html.indexOf('</section>', html.indexOf('<section class="oda-figures"')));
  assert.ok(section.length > 0, 'no key figures section');
  assert.ok(html.indexOf('id="oda-after"') < html.indexOf('<section class="oda-figures"'), 'the section is in #oda-after, under the frame');
  assert.ok(html.indexOf('<section class="oda-figures"') < html.indexOf('<section class="oda-footer"'));
  assert.match(section, /<h2 id="oda-figures-title">Key figures<\/h2>/);
  assert.match(section, /As of \d{1,2} [A-Z][a-z]+ \d{4}: values computed from the data when this page was built/);
  assert.match(section, /Data: Our World in Data, CO₂ emissions: Parquet mirror refreshed on \d{1,2} [A-Z][a-z]+ \d{4}\./);
  // The values the components showed (owid-co2.parquet, 2020): the inline value of the heading, the score card,
  // the summary of the chart, the rows of the table, in the order of the page
  assert.match(section, /<p class="oda-finding">France emitted 281 Mt of CO₂ in 2020<\/p>/);
  assert.match(section, /<p>A paragraph of the fixture &lt;b&gt; with markup in its text\.<\/p>/);
  assert.match(section, /<dt>France, 2020 \(Mt\)<\/dt><dd>281<\/dd>/);
  assert.match(section, /<h3>By country<\/h3>/);
  assert.match(section, /<li>Bar chart: Four countries in 2020 \(Mt\)[^<]*highest 647 \(Germany\)[^<]*<\/li>/);
  assert.doesNotMatch(section, /total/);
  assert.match(section, /<h3>The four<\/h3><div class="scroll"><table><thead><tr><th>country<\/th><th>CO2<\/th><\/tr><\/thead><tbody><tr><td>Germany<\/td><td>647<\/td><\/tr><tr><td>Italy<\/td><td>301<\/td><\/tr><tr><td>France<\/td><td>281<\/td><\/tr><tr><td>Spain<\/td><td>209<\/td><\/tr><\/tbody><\/table><\/div>/);
  // One text of the dashboard: the text version of the build is gone, and nothing of the fragment's SQL
  assert.doesNotMatch(html, /oda-text|<!--oda-figures/);
  assert.doesNotMatch(section, /select |source-view/);
});

test('an artifact that fails keeps its text version, without figures', () => {
  const { status } = render('refused-function');
  assert.equal(status, 1);
  const html = readFileSync(join(SITE, 'artifacts', 'refused-function', 'index.html'), 'utf8');
  assert.doesNotMatch(html, /class="oda-figures"/);
  assert.match(html, /<!--oda-text--><details><summary>Text version<\/summary>/);
});

test('key figures: only what the frame gave, escaped, in the language of the page', async () => {
  const { keyFiguresHtml, injectKeyFigures, pageInfo } = await import('../scripts/key_figures.mjs');
  assert.equal(keyFiguresHtml([{ kind: 'text', text: 'Only words' }], { lang: 'en' }), null, 'no figure: no section');
  const section = keyFiguresHtml([{ kind: 'finding', text: 'A <finding>' }, { kind: 'kpi', label: 'Tués', value: '3 515' }],
    { lang: 'fr', date: new Date('2026-12-11T12:00:00Z'), sources: [{ title: 'BAAC', mirror_refreshed: null }] });
  assert.match(section, /^<section class="oda-figures" id="key-figures" lang="fr"/);
  assert.match(section, /<h2 id="oda-figures-title">Chiffres clés<\/h2>/);
  assert.match(section, /Au 11 décembre 2026 : valeurs calculées/);
  assert.match(section, /Données : BAAC : fichier de l'éditeur lu le 11 décembre 2026\./);
  assert.match(section, /<p class="oda-finding">A &lt;finding&gt;<\/p>/);
  assert.match(section, /<dt>Tués<\/dt><dd>3 515<\/dd>/);
  const page = '<div id="oda-after"><!--oda-figures {"lang": "fr", "sources": []}-->\n<section class="oda-footer"><!--oda-text--><details>x</details><!--/oda-text-->\n</section></div>';
  assert.deepEqual(pageInfo(page), { lang: 'fr', sources: [] });
  assert.equal(injectKeyFigures(page, '<section>K</section>'), '<div id="oda-after"><section>K</section>\n<section class="oda-footer"></section></div>');
  assert.equal(injectKeyFigures('<p>no place</p>', '<section>K</section>'), null);
});
