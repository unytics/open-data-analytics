# Open Data Analytics

A gallery of dashboards on open data, published at **https://opendata.unytics.io**.

Each dashboard is an HTML fragment written with [BI Components](https://unytics.io/bi-components/)
([GitHub](https://github.com/unytics/bi-components)): HTML tags such as `<bar-chart>` or `<score-card>` and a
`<source-table>` pointing at a public file. The site is one Host page that shows each dashboard in a sandboxed frame;
the visitor's browser downloads the data and computes every figure with DuckDB-WASM. Git is the only database of the
content: the catalog of sources, the dashboards and the small Parquet mirrors all live in this repository. Only the
votes and reports of readers live outside it, in Firestore (see [Community](#community-votes-sorting-reports)).

An MCP server, **https://opendata.unytics.io/mcp**, lets Claude (or any MCP client) search the catalog, analyse
open data with DuckDB, draw a live dashboard in the conversation, and propose it to the gallery as a pull request
(see [The MCP server](#the-mcp-server)).

## Structure

```
artifacts/<id>/dashboard.html  the dashboard, a fragment: HTML, BI Components tags, <source-table>, inline style/script
artifacts/<id>/meta.yaml       id, title, description, lang, sources, created, tags
artifacts/<id>/thumbnail.png   600x375 capture (made by scripts/render.mjs)
sources/<id>.yaml              one open dataset: publisher, licence, attribution, URL, columns, mirror
data/<source-id>.parquet       small mirror of a source, only when browsers cannot read the original
scripts/catalog.py             the catalog, and BI_COMPONENTS_VERSION: the one version of BI Components
scripts/validate.py            schema of meta.yaml and sources, shape, size and data of the fragments
                               (check_artifact, shared with the MCP server)
scripts/build_site.py          builds _site/: the Host on every page, gallery, source pages, artifact pages,
                               pages to download, CSP, theme, footer
pagefind.yml                   one search index for English and French pages (force_language)
scripts/host.js                the Host: embedDashboard + createDuckDBEngine, navigation without reload, theme
scripts/render.mjs             renders each artifact in its frame, fails on any error (frame, Host, console),
                               captures thumbnails, writes the key figures into the pages (key_figures.mjs),
                               writes a summary of the failures to $GITHUB_STEP_SUMMARY
scripts/check_site.mjs         smoke test: gallery, filters, search, source pages, navigation without reload,
                               width on a phone, light/dark
scripts/theme_check.mjs        the light/dark checks of render.mjs and check_site.mjs
scripts/refresh_mirrors.py     rebuilds data/ from original_url + mirror_sql with DuckDB (run by hand)
scripts/bump_bi_components.py  moves the gallery to another version of BI Components, in one command
scripts/brand_assets.mjs       favicons, og-image.png and the hero captures (hero-*.webp|jpg) in static/, from its logos
                               and a capture of a dashboard of the published site (run by hand)
static/                        favicons, logo, image for social networks, hero captures, copied to the root of the site
static/use-in-claude/          captures of the guide /use-in-claude/ (see "The guide to the connector" below)
tests/                         pytest: rules, schemas, build; worker.test.mjs: routing of the Worker;
                               render.test.mjs: render.mjs fails on broken fixtures, the sandbox holds
mcp/                           the MCP server (Python, FastMCP), its Dockerfile and its tests
cloudflare/                    the Worker that serves the MCP server at opendata.unytics.io/mcp and its API at
                               /api/ (deployed by Terraform, in unytics/terraform)
scripts/check_community.mjs    votes, sorting, reports of the gallery in a browser (API and Turnstile simulated)
.claude/skills/review-dashboard-prs/  the skill of the daily review of dashboard pull requests (see "Review of the
                               dashboard pull requests"), with its helpers pr_facts.py, query.py, wait.py
.claude/skills/weekly-analysis/  the skill of the weekly analysis (see "Weekly analysis"): one timely dashboard a
                               week, unattended, with its helper oda_local.py (the connector's tools, run locally)
.github/workflows/             ci.yml (job "ci", the required check), deploy.yml (GitHub Pages),
                               deploy-mcp.yml (Cloud Run)
```

### Languages

The gallery, the catalog of sources and the documentation are in English. A dashboard is written in the
language of the audience of its data: French public data (fuel prices, éCO2mix, road accidents, DVF) in
French, international data (USGS, Eurostat, Our World in Data) in English. `meta.yaml` declares it in `lang`
(`en` or `fr`): the page of the dashboard, its frame (numbers, dates) and its page to download use it; the gallery
shows it on each card.

### Mirrors

A dashboard reads the original file directly whenever the publisher sends it with CORS and it is
reasonably light: fuel prices, éCO2mix, USGS, Eurostat and the road accident CSVs. A source gets a mirror only
when that is impossible: `data/<source-id>.parquet`, produced by `mirror_sql` from `original_url`, kept small
(a few hundred KB, 5 MB at most) by keeping only useful columns and rows. Today there are two: DVF (no CORS
header, gzipped) and Our World in Data CO₂ (34 MB of CSV, 0.7 MB mirrored). The site serves them from its own
origin (GitHub Pages sends `Access-Control-Allow-Origin: *`); a page addresses one as
`../../data/<source-id>.parquet` (relative to `/artifacts/<id>/`; the page to download reads
`https://opendata.unytics.io/data/<source-id>.parquet`).

To keep the Git history small, mirrors are refreshed by hand only (`python scripts/refresh_mirrors.py`,
which rewrites a file only when its rows changed) and no workflow commits data. Hosting the mirrors outside
Git, in an object storage bucket (Cloudflare R2) with scheduled refreshes, will come later.

### The Host

Every page of the site (gallery, sources, dashboards) loads the same Host, `assets/host.js` (from `scripts/host.js`):

- **A sandboxed frame per dashboard.** The Host fetches `/artifacts/<id>/dashboard.html` and shows it with
  `embedDashboard` of BI Components: an `<iframe sandbox="allow-scripts">` with an opaque origin and its own policy
  (`connect-src 'none'`). Scripts of the dashboard run there, with no network and no access to the page. The
  `<source-table>` and `<source-view>` never reach the frame: `createDuckDBEngine` loads them in the Host with
  DuckDB-WASM and answers the queries of the frame, refusing anything but safe SQL on the tables of that dashboard
  (`validateTableSpec`).
- **Navigation without reload.** A click on a link of the site fetches the next page and swaps its content
  (`history.pushState`). DuckDB-WASM starts once, a table already loaded with the same file is kept (least recently
  used dropped past 256 MB), and the next dashboard is loaded by the same embedded dashboard (`dashboard.load`, which puts it in a new frame). On the gallery,
  the engine starts early, and pointing at a card loads the tables of its dashboard. Every page still exists as a file:
  `/artifacts/<id>/` holds the title, description, sources and attributions, the text of the dashboard and a
  "Download the HTML" link. The figures of a dashboard are computed in its frame, out of reach of search engines:
  `render.mjs` reads them from the frame once it rendered without error (`scripts/key_figures.mjs`: headings and
  paragraphs with their inline values, label and value of each score card, the summary each chart gives to screen
  readers without its totals, the first 10 rows of each table) and writes them under the frame as a "Key figures" /
  "Chiffres clés" section, dated (frozen at build time, filters at their default; the date of the data of each
  source: the refresh of its mirror, or the day its original file was read). It replaces the "Text version" block the
  build writes from the source of the fragment (no figures), which an artifact that fails to render keeps: nothing
  is made up. Pagefind runs after `render.mjs` and indexes them.
- **The page to download**, `/artifacts/<id>/<id>.html`: a whole page of its own (`bi-components.js` deferred in
  `<head>`, then the fragment and the attributions), which works anywhere, opened from disk too.
- **The gallery** (`/`): what the site holds, with no technical detail, a hero at the top (call to action "Analyze open
  data from Claude", leading to the guide `/use-in-claude/`), then a catalogue: the
  Pagefind search, filters by topic and language (topics come from the tags of `meta.yaml`, `TOPICS` in
  `build_site.py`; `host.js` hides the other cards, nothing is fetched), compact rows of dashboards, and "Use it in
  Claude" in three short steps (the address of the connector, its Copy button, a link "Step-by-step guide"). Pagefind builds one index for both languages (`pagefind.yml`), so a search from any page
  finds the French and English dashboards; the page of an artifact puts its text in a `<section>` (Pagefind skips
  `<footer>`).
- **Vision** (`/vision/`): why the gallery exists and the real path, in four steps and a diagram, from a
  conversation in Claude to a dashboard published for everyone (connector, `save_artifact`, review, merge); in the
  header, the footer and the hero.
- **How it works** (`/how-it-works/`): the technical side kept off the gallery (computed in the browser with
  DuckDB-WASM, one HTML file per dashboard written with BI Components, the sandbox, the sources, the path from Claude
  to a pull request labelled `artifact`); linked from the hero and the footer.
- **The guide to the connector** (`/use-in-claude/`, `use_in_claude` of `build_site.py`): add the connector in
  Claude (the steps, who may add it on each plan, how to turn it on in a conversation, links to the Claude Help Center
  rather than a copy of it), four example prompts with a copy button (`GUIDE_PROMPTS`: a starter on `owid_co2`, a news
  and a sports story put in perspective with an open dataset found on the web, a tour of the catalog and its
  dashboards; they name the connector or the gallery's data and stop at the dashboard), the tools of
  the server, a copyable prompt to check the dashboard and propose it (`PROMOTE_PROMPT`), what `save_artifact` really does
  (pull request labelled `artifact`, `ci`, review, publication; no GitHub account; what is public), one line on
  ChatGPT, a short FAQ. Linked from the header ("Use in Claude"), the hero, "Use it in Claude" of the gallery, Vision
  and How it works. Captures, in `static/use-in-claude/` (copied to `/use-in-claude/`):
  - `dashboard-{light,dark}-{720,1440}.webp`: a real dashboard of the site (`GUIDE_DASHBOARD`), made with
    `node scripts/brand_assets.mjs --artifact co2-emissions-world --only hero --out <tmp>` (copy to `<tmp>` the
    `favicon.svg` and `logo.svg` of `static/` first) then renamed `hero-*` to `dashboard-*`;
  - `add-connector.png`, `conversation.png`, `pull-request.png`: real captures of Claude (the dialog to add the
    connector, a conversation with a dashboard) and of a pull request opened by `save_artifact`, taken by a maintainer.
    Each is shown, at its place in the guide, only when its file exists (PNG; its size is read for the `<img>`):
    commit one and the next build shows it. Never a drawing that imitates the interface of Claude.
- **Hero** of the home page: the logo of Open Data Analytics (`static/logo.svg`, the amber hexagon of unytics.io and
  of `og-image.png`), the headline, one short line, "Analyze open data from Claude" (to the guide
  `/use-in-claude/`) and "Our vision", "How it works", and a capture of a real dashboard (`HERO_SHOT` of `build_site.py`),
  light and dark, WebP 720/1440 with a JPEG fallback, linked to its page; made by `scripts/brand_assets.mjs --only hero`.
- **Favicons and sharing**: every page of the Host has the favicons of `static/` (the cyan mark of the header,
  `favicon.svg`), `theme-color` (the cyan of BI Components), Open Graph and a `summary_large_image` Twitter card with
  absolute addresses. The page of an artifact shares its own title, description and thumbnail; the other pages share
  `og-image.png` (made by `scripts/brand_assets.mjs` from a real dashboard). `host.js` swaps these tags on navigation.
- **Search engines and assistants**: every page but the 404 has a canonical link (absolute, https, with the final slash
  of the sitemap) and `lang` of its content (`lang` of `meta.yaml` for a dashboard, so `fr` and `og:locale` `fr_FR` for
  a French one; the header, in English, says `lang="en"`). Structured data (schema.org JSON-LD, `structured_data` of
  `build_site.py`): the home page is a `WebSite` published by the `Organization` Unytics; a source page is a `Dataset`
  (licence, creator, files as `DataDownload`, columns, coverage from the optional `temporal_coverage` and
  `spatial_coverage` of its YAML), for Google Dataset Search; the page of a dashboard is a `CreativeWork` based on
  those Datasets, with its language, dates and thumbnail; both have a `BreadcrumbList`. No `SearchAction`: the search
  has no address of its own. `/llms.txt` (llmstxt.org) lists the connector, the pages about the gallery, every
  dashboard and every source with its licence; it is not in the sitemap (not a page).
- **Footer**: © Unytics (link to unytics.io), "Made with BI Components" / "Fait avec BI Components" in the language of
  the page (link to unytics.io/bi-components), and the GitHub repository.
- **Audience**: Plausible (script `pa-…js` + `plausible.init()`, the site unytics.io shared with BI Components, filtered by hostname), in the
  `<head>` of the Host pages only, never in a frame nor in a page to download. Only the deploy build writes it
  (`ODA_ANALYTICS=1` in `deploy.yml`); Plausible follows `pushState` by itself. Tests answer plausible.io empty.
- No service worker and no Parquet conversion of live sources: measured, the gain was nil.

### Light and dark

Every page of the site is light by default for everyone, whatever the browser prefers: the build writes
`<html data-theme="light">`. The button of the header switches to dark and back; `assets/theme.js` keeps the choice in
`localStorage` for the whole gallery and applies it before the first paint, and the Host gives it to the frame
(`theme` at start, then `setState({ theme })`, without reloading it). The Host forces no background colour. A
dashboard never paints `html`, `body` or `:root` (no `color` or `background`): `validate.py` refuses it. Text colours
are relative to the theme (`color-mix(in srgb, CanvasText 65%, transparent)`, `var(--bic-...)`). `render.mjs` and
`check_site.mjs` check, in a browser that prefers dark, that a page is light, turns dark (page and components of the
frame) after a click, and stays dark on the next page.

### Thumbnails

`scripts/render.mjs` captures the frame of each artifact (1200 px wide, 16:10) and reduces it to 600x375 (about
50-70 KB).
The committed `thumbnail.png` comes from the pull request that adds or changes the artifact (run the script
locally; CI also uploads them as a workflow artifact). The deploy workflow captures them again from the live
data into the published site only: no workflow pushes to `main`. When an artifact fails to render at deploy
time (an upstream source down), the committed thumbnail is kept and the deployment goes on; pull requests are
strict.

## Add an artifact

1. Make sure every source exists in `sources/` (see below).
2. Create `artifacts/<id>/` (lowercase, dashes) with `dashboard.html` and `meta.yaml`:

   ```yaml
   id: my-dashboard
   title: "A title that says what the dashboard shows"
   description: >-
     Two or three sentences: what it shows, from which data.
   lang: en
   sources: [owid-co2]
   created: 2026-12-11
   tags: [climate]
   ```

   `dashboard.html` starts from an existing artifact. It is a fragment: the content only (headings, text,
   BI Components tags, an optional `<style>` or inline `<script>`), no `<!DOCTYPE>`, `<html>`, `<head>`, `<body>` and
   no script file: the site loads BI Components itself. It reads data with `<source-table>` whose `url` is the mirror
   or the `original_url` of a source listed in `meta.yaml`, always with an explicit `format=`. Its measures are safe
   SQL (the Host refuses anything else): conditions in `case when` (`max(case when year = 2025 then co2 end)`), no
   `filter (where ...)`, no `where=`, no sub-query; a subset of rows, a join or a window goes in a `<source-view>`.
3. Check it:

   ```sh
   pip install -r requirements.txt -r mcp/requirements.txt && npm ci && npx playwright install chromium
   python scripts/validate.py && python -m pytest -q && python -m pytest -q mcp/tests
   python scripts/build_site.py && node scripts/render.mjs --only my-dashboard
   node --test tests/render.test.mjs && npx pagefind --site _site && node scripts/check_site.mjs
   python -m http.server -d _site 8000   # then open http://localhost:8000
   ```

   `render.mjs` writes `artifacts/my-dashboard/thumbnail.png`: commit it with the artifact.
4. Open a pull request. The `ci` check must pass; a maintainer reviews and merges (dashboard pull requests opened by
   `save_artifact`: see below).

## Review of the dashboard pull requests

Pull requests labelled `artifact` (opened by `save_artifact`) are reviewed and merged automatically, by a daily
scheduled Claude Code session that runs the skill
[`.claude/skills/review-dashboard-prs/SKILL.md`](.claude/skills/review-dashboard-prs/SKILL.md), oldest first. For each
one it treats the pull request as untrusted, gathers the facts (`scripts/pr_facts.py`: the `ci` check, the preview
comment and its thumbnail, which it looks at, the new sources and the size of their originals), reviews security
(only `artifacts/<id>/`, new `sources/<id>.yaml` and its own mirrors in `data/`; no script beyond layout, no external
resource, no personal data, an open licence correctly attributed) and relevance (a finding in the h1, something the
gallery does not have yet, 2 or 3 figures recomputed with DuckDB by `scripts/query.py`, language and title). A new
source that needs a mirror gets one on the branch of the pull request when its licence allows it, aggregated to what
the page uses so that it fits the limit of every mirror (`MAX_MIRROR_BYTES` of `scripts/validate.py`); when even a
sensible aggregate does not fit, the pull request is declined with the sizes and the limit. A dashboard without
`thumbnail.png` gets the capture of its `ci` run committed before the merge. Then one
comment (verdict, checks, reasons) and: merge (squash) when everything is green, then a check that the page is live;
changes needed (left open, with the list); or declined (closed). The run ends with a summary in French for the owner:
the verdict of each pull request and what is left for them to do.

The session needs a GitHub credential on this repository that can read checks and workflow runs, comment, label,
push to `artifact/*` branches, merge and close pull requests (Contents, Pull requests and Issues: read and write),
and network access to GitHub, `opendata.unytics.io`, the package registries and the hosts of the sources it reviews.

## Add a source

Create `sources/<id>.yaml`:

```yaml
title: Human title of the dataset
description: What one row is, what the columns mean, known pitfalls.
publisher: Who publishes it
homepage: https://... (the dataset page)
original_url: https://... (the file itself)
format: parquet | csv | tsv | json | csv.gz
cors: true            # does the original send Access-Control-Allow-Origin?
size: 2.1 MB, about 10,000 rows
licence: Licence Ouverte 2.0 (Etalab)
licence_url: https://...
attribution: "The exact credit line the licence asks for"
update_frequency: yearly
temporal_coverage: "2025"   # optional, ISO 8601: "2025", "2004/.." (open-ended); left out for a rolling feed
spatial_coverage: France    # optional: the place the data covers
tags: [energy]
columns:
  - {name: col, type: DOUBLE, description: What it is}
# when a mirror is needed:
mirror: data/<id>.parquet
mirror_sql: |
  select ... from read_csv('{input}', header = true) where ... order by ...
mirror_refreshed: 2026-12-11
notes: Anything an author must know (time zones, codes to decode, conditions of use).
```

Then `python scripts/refresh_mirrors.py <id>` writes the mirror. Only open data whose licence allows reuse
and redistribution of the mirror belongs here; the attribution is shown on every page that uses the source.

## Security rules of the gallery

Artifacts arrive from a public MCP server (save_artifact), so an artifact is treated as untrusted code. The browser
isolates it; the CI checks what the browser cannot:

- **Sandbox**: each artifact runs in the frame of `embedDashboard` (`sandbox="allow-scripts"`, opaque origin, its own
  policy with `connect-src 'none'` and `frame-src 'none'`, WebRTC and nested frames removed). Any HTML and inline
  script is allowed: it cannot fetch anything, nor read the page, its storage or its cookies.
  `tests/render.test.mjs` checks it from a script of a fixture (fetch fails, `window.parent.document` throws, inline
  script runs).
- **Queries**: the frame only asks the Host; the Host answers on the tables of that artifact only, with safe SQL
  (`validateTableSpec`: known columns, a list of safe functions, no statement, no sub-query, no raw `where`).
- **Data** (`validate.py`): `<source-table url>` is the mirror or the `original_url` of a source of `meta.yaml`, with an
  explicit `format=` that matches it; `measures-file` and `<source-api>`, `<source-cube>`, `<source-supabase>` are
  refused. Every source listed must be read; its licence and attribution are in the catalog.
- **Shape** (`validate.py`): a fragment (no document tags, no script file), 200 KB at most; meta.yaml schema;
  thumbnail a PNG under 300 KB.
- **Rendering** (`render.mjs`): every artifact must render without a component in error (the message gives the title
  of the component and the exact error), a problem of the Host (table, refused query, script error) or an error in the
  console of any frame or worker; the failures are summarised in the job summary.
- **Content-Security-Policy** of the Host pages, the same on every page, injected first in `<head>`:

  ```
  default-src 'none'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://plausible.io 'wasm-unsafe-eval';
  worker-src 'self' blob:; connect-src 'self' https://cdn.jsdelivr.net https://extensions.duckdb.org https://plausible.io
  <hosts of the originals of the catalog>; style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net;
  font-src https://cdn.jsdelivr.net data:; img-src 'self' data: blob:; base-uri 'none'; form-action 'none'
  ```

  `'unsafe-inline'` is for the frames: a frame written inline (`srcdoc`) inherits the policy of its parent, and the
  scripts of an artifact are inline; the frame adds its own policy (no network) on top.
- **Review**: every change goes through a pull request and the `ci` check; dashboard pull requests are reviewed by
  the daily skill (see "Review of the dashboard pull requests"), every other change by a person. Licences such as
  DVF's forbid re-identification: no artifact may list addresses, parcels or individual records.

## BI Components version

The gallery and the MCP server use one exact version of BI Components, `BI_COMPONENTS_VERSION` in
`scripts/catalog.py` (today 1.16.0): the Host of the site (`bi-components-host.js`, whose frames load the
`bi-components.js` next to it), the pages to download and the reference the server gives models read it. Artifacts
name no version. To move to another version, in one pull request:

```sh
python scripts/bump_bi_components.py 1.17.0   # checks the files on jsDelivr, then rewrites the constant
# then mcp/requirements.txt: bi-components[mcp,yaml,sqlglot]==1.17.0 (the Python package, same version)
```

then run the checks of "Add an artifact" and read the changelog of BI Components.

## The MCP server

`mcp/` is a public MCP server (streamable HTTP, no authentication) at **https://opendata.unytics.io/mcp**.

```
Claude ── https://opendata.unytics.io/mcp ── Cloudflare Worker (cloudflare/worker.js) ── Cloud Run: opendata-mcp
                     every other path ─────── GitHub Pages (the gallery)                    │ DuckDB, the catalog
                                                                                            └─ GitHub API: pull requests
```

The Worker forwards `/mcp` and every path under it to Cloud Run as it is (method, headers, body, streamed answers,
never cached); every other address of opendata.unytics.io is the static site. The image holds the catalog
(`sources/`, `data/`, `artifacts/`) and the rules of the gallery (`scripts/validate.py`, `scripts/catalog.py`): it
is redeployed after each merge that changes them.

### Tools

| Tool | What it does |
|---|---|
| `search_sources(text)` | Searches the catalog: id, table name (`owid-co2` → table `owid_co2`), columns, licence, attribution, the dashboards that use it. |
| `query(sql)` | One DuckDB `SELECT` on the server, over the tables of the catalog (by table name) and over public https files (`read_csv_auto('https://...')`, `read_parquet`, `read_json_auto`). Gives at most 500 rows to the model. |
| `bi_components_reference()` | The reference of the BI Components tags for this server (from the Python package of the same version), the rules of a page of the gallery, a page to start from, and the tables with their columns. A tool, not a resource: clients do not all read resources, and it is too long for the instructions of the server. |
| `run_queries(queries)` | The query contract of BI Components (`claude-mcp` connector; contract 2 since 1.19.0: each query and answer says `contract: 2`, an answer describes its rows in `columns`, a query of another contract or of none is refused): a dashboard drawn as a Claude artifact, with no source tag, calls it to compute its figures on the catalog. The tool of the Python package (`bi_components.mcp.create_mcp_server`, `tools=[]`: `run_queries` only), on the DuckDB of the catalog (`DashboardEngine` of `mcp/oda_mcp/engine.py`), with its `ToolLimits`; checked with `sanitize_spec`, `compile_sql` and views (`ViewRegistry`). Open data: no rights (`caller=lambda request: Caller(rights=None)`). |
| `add_source(source)` | Registers an open dataset found on the web as a **pending source**, usable at once by `query`, `run_queries` (the dashboards of Claude artifacts) and `search_sources` (`status: pending`) under its table name: checks its YAML with the rules of `sources/<id>.yaml` (`check_source` of `scripts/validate.py`), reads the file through `fetch.py` and checks the columns it declares, opens a pull request with `sources/<id>.yaml` (branch `artifact/source-<id>-<hash7>`, labels `artifact`, `source`, and `needs-mirror` when browsers cannot read it), and keeps it in Firestore (`pending_sources/{id}`, `mcp/oda_mcp/pending.py`). Merged and deployed, the source of the catalog takes over under the same name; its pull request closed, or 30 days without merge, the pending source is removed. 100 pending at most; 5 per day per address, 30 per day for everyone. A dashboard on it, proposed with `save_artifact`, carries the source in its own pull request (the review then closes the source's one). |
| `save_artifact(...)` | Takes the whole page Claude wrote, extracts its fragment (the content of `<body>`, the `<style>` and inline scripts of `<head>`; no script file), adds the `<source-table>` elements of the catalog, checks it with the rules of the gallery (`check_artifact` of `scripts/validate.py`, and `Artifact(html).validate` of BI Components), creates the branch `artifact/<id>-<hash7>`, commits `dashboard.html`, `meta.yaml` and any new `sources/<id>.yaml`, and opens a pull request. It never merges. Answers the address of the pull request and the future address of the page. |

The server is the FastMCP that `create_mcp_server` of BI Components returns, with the five other tools added to it
(`mcp/oda_mcp/server.py`). The server presents itself as **Open Data Analytics** (`serverInfo`: name `open-data-analytics`, title, version,
description, `websiteUrl` https://opendata.unytics.io, and `icons`: `favicon.svg` and `apple-touch-icon.png` of the
site). Its instructions (`mcp/oda_mcp/texts.py`) give the model the whole path: the catalog first, then the internet
for an open dataset; analyse with `query`; answer in the conversation itself; build a live dashboard as a Claude
artifact written with BI Components (`bi_components_reference`, then `run_queries` from the artifact); propose it with
`save_artifact` only when the person asks or agrees, after saying it will be public, and give them the pull request
and the future address of the page.

New sources: `add_source` registers one at once (pending, above), and `save_artifact` accepts them too (`new_sources`,
the YAML of `sources/<id>.yaml`; the dashboard then cannot run in Claude before the merge). One that browsers cannot
read as it is (no CORS header, `csv.gz`, or over 25 MB) is accepted but marked: label `needs-mirror`, `[needs
mirror]` in the title, the reason in the body. `ci` stays red for a source without CORS or in csv.gz until a
maintainer adds its mirror (`needs mirror:` errors of `validate.py`); a heavy one renders, slowly, and the label
asks for a mirror. Mirrors outside Git come later (roadmap).

### Guards

- **External URLs**: https only, port 443, no user in the URL, no `localhost` or metadata host; every address the
  name resolves to must be public (no private, loopback, link-local, reserved or multicast address: SSRF); the
  connection goes to the address that was checked (no DNS rebinding); every redirect is checked again (5 at most).
  200 MB at most per file (Content-Length, then counted while downloading), 60 s per download, a cache of 1 GiB
  with a 10-minute lifetime, 40 downloads per hour per address.
- **DuckDB**: one `SELECT`-like statement (no `ATTACH`, `COPY`, `INSTALL`, `SET`, `PRAGMA`, no second statement);
  no access to the local disk except the files the server downloaded itself (`allowed_paths`, then
  `enable_external_access=false` and `lock_configuration`); no extension loading; 1 GB of memory, 2 threads, no
  temporary directory; 30 s per query (interrupted); 500 rows and 100,000 characters per result for `query`,
  2,000 rows per answer of `run_queries`. Server paths never appear in an answer. No network either: DuckDB reads
  only the files `fetch.py` downloaded (no `httpfs`; a URL built by the query, `'https:/' || '/...'`, is refused),
  so the metadata server, and the token of the runtime account it gives, are out of its reach; no environment
  variable (`getenv` does not exist in the library), no setting, no secret manager. The expressions of `run_queries`
  also go through the allowlist of functions of BI Components. Every one of these is tested
  (`mcp/tests/test_sandbox.py`).
- **The process** (`mcp/oda_mcp/hardening.py`): its writable memory is capped (`ODA_PROCESS_MEMORY`, 3000 MB on Cloud
  Run gen2, RLIMIT_DATA, which gen1 does not enforce on mmap): `memory_limit` bounds the buffers of DuckDB only, and a value built by one expression
  (`repeat('x', 1500000000)`) is allocated outside of them; past the cap that query gets "Out of Memory" and the
  instance goes on. The secrets (GitHub token, Turnstile, origin) are read once into the settings, then removed from
  the environment. The container runs as `nobody`.
- **Calls** per client address (the one Cloudflare saw), per instance: `query` 20 per minute, `run_queries` 120,
  `search_sources` 60, `save_artifact` 5 per hour and 50 per day for everyone together, `add_source` 5 per day and 30
  per day for everyone together. Counted by a middleware of
  FastMCP before the tool runs (`RateLimits` of `mcp/oda_mcp/limits.py`).
- **GitHub**: a token limited to this repository (contents and pull requests), read from Secret Manager, never
  logged or returned; `save_artifact` writes only to `artifact/*` branches and opens pull requests: no code path
  merges or writes to `main`. `GitHubWriter.from_app` (a GitHub App instead of a token) is the planned
  replacement (not implemented yet).

### Add the connector in Claude

Settings → Connectors → Add custom connector: name **Open Data Analytics**, URL `https://opendata.unytics.io/mcp`
(no authentication). Then ask a question on open data and name the connector, or Claude may just search the web.
Claude can already answer many questions with web search; the connector adds computations with DuckDB on the full
files of the catalog, live feeds read when asked, a dashboard that stays live in a Claude artifact, and proposals to
the gallery. For example:

- Start here: "With Open Data Analytics, how have CO₂ emissions per person changed since 1990 in the ten countries
  that emit the most? Make a dashboard." (`search_sources`, `query` on `owid_co2`, `bi_components_reference`; the
  artifact calls `run_queries`)
- "Pick a story from the news of the past few weeks about energy, climate, prices or transport. Search the web for an
  open dataset from an official publisher that covers at least five years, analyse it with the Open Data Analytics
  connector, and make a dashboard that shows where this event sits in the long-run trend." (`search_sources`, then
  `query` on the URL of the file, `bi_components_reference`)
- "Pick a sports story from the past few weeks: a competition, a record, a season. Search the web for an open dataset
  from an official body or a well-maintained open project covering several seasons, analyse it with the Open Data
  Analytics connector, and make a dashboard that puts the story in perspective. Compare teams or countries rather than
  individual athletes." (the same)
- "With Open Data Analytics, show me what datasets you have and the dashboards already built on them, pick the one you
  find most interesting and make a dashboard of its most surprising finding." (`search_sources` lists the gallery
  dashboards of each source)

The examples stop at the dashboard: iterate on it in the conversation first, then publish it with "Check this
dashboard against the Open Data Analytics gallery rules, tell me what you would change, then propose it to the
gallery." (`save_artifact`, once you agree)

For a live dashboard the artifact declares the capability the reference describes, with the connector's name. Other
MCP clients use the same URL (streamable HTTP).

Claude shows the name typed when the connector was added (rename it there to change it), not the one of the server.
For the logo of a custom connector it does not read the server's `icons` today
([anthropics/claude-ai-mcp#152](https://github.com/anthropics/claude-ai-mcp/issues/152)): it shows the favicon Google's
favicon service has for the registrable domain of the URL
([#838](https://github.com/anthropics/claude-ai-mcp/issues/838)), here unytics.io, not opendata.unytics.io. The
server's `icons` serve the clients that read them.

### Run it locally

```sh
pip install -r mcp/requirements.txt
cd mcp && PUBLIC_URL=http://localhost:8080/mcp uvicorn oda_mcp.server:app --port 8080   # http://localhost:8080/mcp
# GITHUB_TOKEN_ODA=... enables save_artifact (pull requests on GITHUB_REPOSITORY_ODA, unytics/open-data-analytics)
python -m pytest -q mcp/tests          # tools, SSRF, contract, save_artifact on a fake GitHub, end to end
docker build -f mcp/Dockerfile -t opendata-mcp .   # from the root of the repository
```

### Deployment

The infrastructure is managed by Terraform, in [unytics/terraform](https://github.com/unytics/terraform): no
manual step on Google Cloud, Cloudflare or GitHub.

- **Google Cloud** (project unytics, europe-west1): the Cloud Run service `opendata-mcp` (its limits and its public
  access), its runtime account `opendata-mcp` (whose only role is reading the secret below), the Artifact Registry
  repository `opendata`, the secret `opendata-mcp-github-token` in Secret Manager (the GitHub token of `save_artifact`;
  its value is set in Secret Manager, never in GitHub), and the deployment account `opendata-deployer`, which the
  workflows of this repository impersonate through Workload Identity Federation (no key).
- **Google Cloud**, community features: the Firestore database `opendata` (native mode, europe-west1; the runtime
  account may read and write it, and no other database) and the secret `opendata-mcp-turnstile-secret` (the
  Turnstile secret key, read by the runtime account only).
- **Only through Cloudflare**: the service is public at its own address (`*.run.app`) too, where a client could write
  `CF-Connecting-IP` itself (the rate limits and the fingerprint of the votes read it). Terraform generates a secret,
  `opendata-mcp-origin-auth` in Secret Manager (read by the runtime account only), which is also the secret
  `ORIGIN_AUTH` of the Worker: the Worker sends it in the header `X-Origin-Auth` of every request it forwards, and the
  server, given it as `ORIGIN_AUTH`, refuses (403) any request without it, except its health checks
  (`mcp/oda_mcp/origin.py`). Without `ORIGIN_AUTH` (locally, in the tests) nothing is checked.
- **Cloudflare**: the DNS record of opendata.unytics.io (proxied, SSL full), the Worker `opendata-mcp-router` and its
  routes `opendata.unytics.io/mcp*` and `opendata.unytics.io/api/*`, the Turnstile widget of the gallery (managed
  mode, this hostname only). Its source is `cloudflare/worker.js` of this repository at the commit pinned in
  unytics/terraform: to publish a change of the Worker, change that pinned commit there. No Cloudflare token here.
- **GitHub**: the four secrets `GCP_PROJECT_ID`, `GCP_REGION`, `GCP_DEPLOYER_SERVICE_ACCOUNT`,
  `GCP_WORKLOAD_IDENTITY_PROVIDER`, the secret `TURNSTILE_SITE_KEY` (a public value: the site key, read by the build
  of the site; it exists only once the database and the secret key are ready), the secret `ORIGIN_AUTH_SECRET` (the
  name of the secret in Secret Manager, not its value; it exists only once the Worker sends the header), the labels `artifact` and `needs-mirror`, the ruleset of `main` (pull request
  and status check **`ci`** required, no force push, no deletion) and GitHub Pages (custom domain).

What this repository deploys:

- `deploy.yml`: the gallery on GitHub Pages.
- `deploy-mcp.yml` (after a merge that touches `mcp/`, the catalog or the rules, and by hand): builds
  `mcp/Dockerfile`, pushes it to Artifact Registry (`europe-west1-docker.pkg.dev/<project>/opendata/opendata-mcp`),
  deploys a new revision of the Cloud Run service `opendata-mcp` as `opendata-mcp` (0 to 2 instances, 2 CPU,
  4 GiB: DuckDB 1 GB plus the download cache, which Cloud Run keeps in memory; 300 s timeout;
  `PUBLIC_URL=https://opendata.unytics.io/mcp`; `GITHUB_TOKEN_ODA` from the secret `opendata-mcp-github-token`; once
  `TURNSTILE_SITE_KEY` exists, `TURNSTILE_SECRET` from `opendata-mcp-turnstile-secret` and
  `ODA_FIRESTORE_DATABASE=opendata`; once `ORIGIN_AUTH_SECRET` exists, `ORIGIN_AUTH` from that secret), then
  runs a smoke test (`.github/workflows/mcp_smoke.py`: health, initialize, the five tools, a query) through
  opendata.unytics.io, and checks at the address of Cloud Run that the health answers and, with `ORIGIN_AUTH`, that
  the MCP endpoint refuses a call that does not come from the Worker. It fails at its
  first step, with the names of the missing secrets, when the `GCP_*` secrets are not set. It never runs on a pull
  request: `ci` does not depend on it.

## Community: votes, sorting, reports

Readers vote for the dashboards they find useful, sort the gallery by **Popular** or **Recent**, and **report** a
dashboard that looks wrong. The community ranks and flags; publication itself does not change: every dashboard is
still a pull request that goes through the review.

### How it works

- **Site** (`scripts/build_site.py`, `scripts/host.js`): a vote button with its count on each card and artifact page,
  the Popular / Recent buttons of the gallery, a discreet Report button (a reason from a short list) on each artifact
  page. They are written only when the build has the site key of the Turnstile widget (`ODA_TURNSTILE_SITE_KEY`,
  from the secret `TURNSTILE_SITE_KEY` set by Terraform), hidden, and shown only once `GET /api/counts` answers: if
  the API does not answer, the gallery is exactly as without them. The challenge (Cloudflare Turnstile, managed mode:
  a checkbox only when Cloudflare asks for one) is rendered as soon as `/api/counts` answers on a page with vote
  buttons, and kept: a token is ready before any click (a challenge takes 2 to 3 s), one valid unused token at all
  times (a token serves once, a new one is asked for right after use, and one is renewed before its 300 s). The
  Report box gets its own widget when the reader opens it. **The server is the single source of truth**: the
  buttons and their counts always show its last answer, `/api/counts` at load (with `mine`, the dashboards this
  reader voted for), then the answer of the vote (`{voted, votes}`, committed by the server); the browser keeps no
  vote state (no `localStorage`; the keys of earlier versions are removed at load), never guesses a count and never
  sends a vote again by itself. At the click the button is busy (disabled, « … ») and the POST leaves at once with
  the token prepared at load, with `keepalive` (the browser finishes it if the page is reloaded or left); on a
  failure the button shows the last answer of the server again, with a short note. The CSP allows `https://challenges.cloudflare.com` (script and frame);
  `/api/` is the site itself.
- **API** (`mcp/oda_mcp/api.py`, on the Cloud Run service of the MCP server, behind the same Worker):
  `GET /api/counts` (votes, reports and `hidden` of every published artifact, and `mine`: those the caller voted for,
  from their fingerprint, without a challenge; read from Firestore at each request, the counts and one `batchGet` of
  the caller's vote documents at the same time, with a `Server-Timing` header; never cached by Cloudflare: the
  Worker fetches every `/api/` request with `cache: 'no-store'`, whatever the cache rules of the zone; sent to
  browsers with `Cache-Control: no-store`, which the Browser Cache TTL of the zone, 2 h, never raises), `POST /api/artifacts/{id}/vote` (`{token, vote: true|false}`; `false`
  takes the vote back), `POST /api/artifacts/{id}/report` (`{token, reason}`, reasons `wrong-data`, `licence`,
  `personal-data`, `offensive`, `spam`, `other`). Every POST needs the answer of the challenge (`token`), checked
  with Cloudflare (siteverify, hostname and action) before anything is written; POSTs are never cached. Limits per
  address (10 a minute) and for everyone (300 a minute); CORS: `https://opendata.unytics.io` only, a POST from
  another origin is refused. Without the Turnstile secret key or the database, `/api/` answers 503. A vote costs one
  call to siteverify and one Firestore commit, on HTTPS connections kept open between requests
  (`mcp/oda_mcp/keepalive.py`), with the access token of the metadata server kept until it expires; its answer has a
  `Server-Timing` header (`verify`, `store`, `total`, in ms), also written to the logs.
- **ArtifactStore** (`mcp/oda_mcp/store.py`): one interface with neutral names, built on the ArtifactStore of BI
  Components (`bi_components.store`): the versions are an ArtifactStore of the library (`FileSystemArtifactStore` in
  a temporary folder for the memory backend, `FirestoreArtifactStore` of `firestore.py` on the same documents as
  before), their status, content and pull request in the metadata of each version. The interface:
  `save_version(id?, content) -> (id, n)`, `list_versions(id)`, `get(id, n?)`, `promote(id, n) -> pull request`,
  `mark(id, n, published|rejected, commit_sha?)`, `vote(id, fingerprint)`, `report(id, fingerprint, reason)`,
  `counts()`, `voted({id: fingerprint})`. Model: an *Artifact* (id, owner?, title, published version, counters, moderation) has immutable
  *Versions* (n, content or a reference, author?, date, status draft → proposed → published | rejected, pull request,
  commit). Votes and reports belong to the artifact. One source of truth per state: drafts and proposals in the
  database, published content in Git (the version keeps its commit). `CompositeStore` puts the records in a
  `Records` backend (`FirestoreRecords`, `mcp/oda_mcp/firestore.py`, REST API of Firestore; `MemoryRecords` for the
  tests and for a server without database) and proposes content through `GitHubPublisher` (GitHubWriter: a pull
  request, never a merge). `save_artifact` is `save_version` then `promote`: the same pull request as before
  (labels `artifact`, `needs-mirror`); if the database cannot be reached, the version is kept in memory and the pull
  request is opened anyway. `mark` is implemented but not called yet: a workflow on the merge of an `artifact` pull
  request would call it with the merge commit.

### Data stored, privacy

Firestore database `opendata` (project unytics, europe-west1):

```
artifacts/{id}                         id, title, versions, votes, reports, moderation, published_version
artifacts/{id}/versions/{n}            status, content (drafts, proposals), pull request, commit, date
artifacts/{id}/votes/{fingerprint}     date
artifacts/{id}/reports/{fingerprint}   reason, date
```

- A reader is a **fingerprint**: an HMAC-SHA256 of their address, their user agent and the id of the artifact, keyed
  with a secret of the server (derived from the Turnstile secret key). **No address, no user agent** is stored or
  logged; the fingerprint of one artifact cannot be linked to that of another. The address is only sent to
  Cloudflare with the challenge (siteverify), as Turnstile expects.
- **No cookie**, and no vote state in the browser: which dashboards a reader voted for comes from the server
  (`mine` of `/api/counts`, by fingerprint).
- One vote and one report per fingerprint: the document id is the fingerprint, created with the precondition that it
  does not exist, in the same atomic commit as the counter. A rotation of the Turnstile secret key gives new
  fingerprints (readers may then vote once more).

### Moderation

An artifact with **3 reports** or more is `hidden` in `/api/counts`: it leaves the gallery (its page stays, with a
banner) until a maintainer decides, in the Firestore console (database `opendata`, document `artifacts/<id>`):

- keep it: set the field `moderation` to `"kept"` (string): shown again, whatever the reports;
- take it down for good: `moderation: "hidden"`, then remove the dashboard from the gallery with a pull request;
- start again from zero: delete the documents of `artifacts/<id>/reports` and set `reports` to 0.

Counts are never kept, neither by Cloudflare, nor by browsers, nor by the server (read from Firestore at each
request): a reader who reloads the page after a vote sees what the database holds.

## Weekly analysis

A weekly scheduled Claude Code session on this repository runs the skill
[`.claude/skills/weekly-analysis/SKILL.md`](.claude/skills/weekly-analysis/SKILL.md): a data journalist working
unattended. It picks one news topic of the past 7 days, worldwide, that open data can illuminate with figures nobody
published in that form (factual and non-partisan; never elections, armed-conflict casualties or individual people; in
doubt, no topic), finds data of an official publisher (a direct public https file, no login, an open licence, its URL
and attribution recorded), analyses it (DESCRIBE, coverage, aggregates, one headline figure cross-checked against a
published official figure) and writes a dashboard: the h1 states the finding, score cards first, 3 to 5 sections with
an h2 finding each, a source and licence note.

It does not call the connector to publish: its helper `scripts/oda_local.py` runs the connector's tools from the code
of the repository (`reference`, `search`, `query`, and `build`, which runs `_save` of `mcp/oda_mcp/server.py`, the body
of `save_artifact`, with a local stand-in for GitHub and the database). So the files (`artifacts/<id>/dashboard.html`,
`meta.yaml`, new `sources/<id>.yaml`), the checks (`check_artifact` of `scripts/validate.py`, the new sources, CORS and
size of the originals, `Artifact.validate` of BI Components) and the branch name (`artifact/<id>-<sha7>`) are those of
`save_artifact`. A source that needs a mirror gets it on the branch, as the review does (`refresh_mirrors.py`, within
`MAX_MIRROR_BYTES`). Then the local checks (`validate.py`, pytest, the page's figures recomputed by `query.py` of the
review skill, `render.mjs` and its thumbnail when Chromium is there), the pull request opened with git and `gh api`
(label `artifact`; its body gives the topic, the question, the 3 key figures with their sources, the choices and the
caveats), and an **independent review**: a separate subagent that gets only the pull request number and the path of
the review skill, and merges, asks for changes or declines. Changes asked are fixed once, then reviewed once more by
a fresh subagent; otherwise the pull request stays open for the daily review. After a merge it checks that the page
is live with its data. At most one pull request per run, none when no topic or dataset passes. It ends with a report
in French (topic, the 3 figures and their sources, the verdict, the URL, what the owner has to do).

What `save_artifact` writes outside Git: a version record in Firestore (`ArtifactStore.save_version`, then `promote`
marks it `proposed`; `mark` is not called on a merge). Nothing of the gallery reads it: the list of dashboards
(`published()` of `/api/`) is `artifacts/` of the image of the server, redeployed by `deploy-mcp.yml` on every merge
that changes `artifacts/`; the counts of a dashboard nobody voted for are 0, and its document in Firestore is created
by its first vote or report; moderation is set by hand on that document. A dashboard committed by git (this skill,
or by hand) therefore needs nothing more.

The session needs: a GitHub credential on this repository with Contents, Pull requests and Issues in read and write
(push to `artifact/*` branches, open, label, comment, merge and close pull requests) and read access to checks and
workflow runs; web search and fetch; network access to GitHub, `opendata.unytics.io`, the package registries (pip,
npm, Playwright's Chromium) and the hosts of the publishers it reads; the tool that starts a subagent.

## Maintainers

Everything above is managed by Terraform in unytics/terraform: a change of the infrastructure (a role, a limit of
the service, the route, the version of the Worker) is a pull request there. What stays by hand:

1. **GitHub token of `save_artifact`**: a fine-grained personal access token on `unytics/open-data-analytics` only,
   with Contents: read and write, and Pull requests: read and write, stored as a new version of the secret
   `opendata-mcp-github-token` (Secret Manager, project unytics), then a deployment (**Actions → deploy-mcp → Run
   workflow**) so that the service reads it. There is no `OPENDATA_GITHUB_TOKEN` secret in GitHub any more.
2. **Claude**: add the connector (see [Add the connector in Claude](#add-the-connector-in-claude)) and try a
   question, a dashboard, then a `save_artifact` (a pull request appears, labelled `artifact`).
3. **Weekly analysis**: a scheduled Claude Code session on this repository, once a week, that runs the skill
   `weekly-analysis` (see [Weekly analysis](#weekly-analysis)), with the permissions listed there. It opens at most
   one pull request a week and has it reviewed by an independent subagent; its last message, in French, says what is
   left to do.
4. **Daily review**: a scheduled Claude Code session on this repository that runs the skill `review-dashboard-prs`
   (see [Review of the dashboard pull requests](#review-of-the-dashboard-pull-requests)), with the GitHub
   permissions listed there; its last message, a summary in French, says what is left to do by hand.

## Roadmap

- **Mirrors outside Git**: a public Cloudflare R2 bucket with CORS, refreshed on a schedule, so that a source
  marked `needs-mirror` gets its mirror without a commit, and dated mirrors do not grow the repository.
- **A GitHub App** for `save_artifact` (`GitHubWriter.from_app`) instead of a personal token: short-lived tokens,
  pull requests by a bot.
- **Directories**: list the connector in the Claude and ChatGPT directories of MCP servers.
- More sources and dashboards; BI Components fixes upstream (gzip, time zones), then a version bump here.

## Licence

Code: MIT (see [LICENSE](LICENSE)). Data: each source keeps its own licence, stated in `sources/<id>.yaml`
and on every page that uses it.
