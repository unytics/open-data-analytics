# Open Data Analytics

A gallery of dashboards on open data, published at **https://opendata.unytics.io**.

Each dashboard is one static HTML page written with [BI Components](https://unytics.io/bi-components/)
([GitHub](https://github.com/unytics/bi-components)): HTML tags such as `<bar-chart>` or `<score-card>`, a
`<source-table>` pointing at a public file, and nothing else. The visitor's browser downloads the data and
computes every figure with DuckDB-WASM; there is no server and no database. Git is the only database: the
catalog of sources, the dashboards and the small Parquet mirrors all live in this repository.

## Structure

```
artifacts/<id>/index.html      the dashboard: HTML + BI Components tags
artifacts/<id>/meta.yaml       id, title, description, lang, sources, created, tags
artifacts/<id>/thumbnail.png   600x375 capture (made by scripts/render.mjs)
sources/<id>.yaml              one open dataset: publisher, licence, attribution, URL, columns, mirror
data/<source-id>.parquet       small mirror of a source, only when browsers cannot read the original
scripts/validate.py            schema of meta.yaml and sources, HTML allowlist of the artifacts
scripts/build_site.py          builds _site/: gallery, source pages, artifacts with their CSP and footer
scripts/render.mjs             renders each artifact in Chromium, fails on any error, captures thumbnails
scripts/check_site.mjs         smoke test of the built gallery, search and source pages
scripts/refresh_mirrors.py     rebuilds data/ from original_url + mirror_sql with DuckDB (run by hand)
tests/                         pytest: allowlist, schemas, build
.github/workflows/             ci.yml (job "ci", the required check), deploy.yml (GitHub Pages)
```

### Languages

The gallery, the catalog of sources and the documentation are in English. A dashboard is written in the
language of the audience of its data: French public data (fuel prices, éCO2mix, road accidents, DVF) in
French, international data (USGS, Eurostat, Our World in Data) in English. `meta.yaml` declares it in `lang`
(`en` or `fr`), and `<html lang>` must match; the gallery shows it on each card.

### Mirrors

A dashboard reads the original file directly whenever the publisher sends it with CORS and it is
reasonably light: fuel prices, éCO2mix, USGS, Eurostat and the road accident CSVs. A source gets a mirror only
when that is impossible: `data/<source-id>.parquet`, produced by `mirror_sql` from `original_url`, kept small
(a few hundred KB, 5 MB at most) by keeping only useful columns and rows. Today there are two: DVF (no CORS
header, gzipped) and Our World in Data CO₂ (34 MB of CSV, 0.7 MB mirrored). The site serves them from its own
origin (GitHub Pages sends `Access-Control-Allow-Origin: *`); a page addresses one as
`../../data/<source-id>.parquet`.

To keep the Git history small, mirrors are refreshed by hand only (`python scripts/refresh_mirrors.py`,
which rewrites a file only when its rows changed) and no workflow commits data. Hosting the mirrors outside
Git, in an object storage bucket (Cloudflare R2) with scheduled refreshes, will come later.

### Thumbnails

`scripts/render.mjs` captures each artifact at 1200x750 and reduces it to 600x375 (about 50-70 KB).
The committed `thumbnail.png` comes from the pull request that adds or changes the artifact (run the script
locally; CI also uploads them as a workflow artifact). The deploy workflow captures them again from the live
data into the published site only: no workflow pushes to `main`. When an artifact fails to render at deploy
time (an upstream source down), the committed thumbnail is kept and the deployment goes on; pull requests are
strict.

## Add an artifact

1. Make sure every source exists in `sources/` (see below).
2. Create `artifacts/<id>/` (lowercase, dashes) with `index.html` and `meta.yaml`:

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

   `index.html` starts from an existing artifact. It loads exactly
   `https://cdn.jsdelivr.net/npm/bi-components@1.12.0/dist/bi-components.js` (and optionally `layout.css` of the
   same version), and reads data with `<source-table>` whose `url` is the mirror or the `original_url` of a
   source listed in `meta.yaml`, always with an explicit `format=`.
3. Check it:

   ```sh
   pip install -r requirements.txt && npm ci && npx playwright install chromium
   python scripts/validate.py && python -m pytest -q
   python scripts/build_site.py && node scripts/render.mjs --only my-dashboard
   npx pagefind --site _site && node scripts/check_site.mjs
   python -m http.server -d _site 8000   # then open http://localhost:8000
   ```

   `render.mjs` writes `artifacts/my-dashboard/thumbnail.png`: commit it with the artifact.
4. Open a pull request. The `ci` check must pass; a maintainer reviews and merges.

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

Artifacts will soon arrive from a public MCP server, so an artifact is treated as untrusted HTML. They are
enforced by `scripts/validate.py` (tested in `tests/test_validate.py`) and by the build:

- **Tags**: an allowlist of plain HTML for text and layout (headings, paragraphs, lists, tables, `div`,
  `span`, `a`, `details`...) and the BI Components tags. No `iframe`, `object`, `embed`, `form`, `input`,
  `img`, `svg`, `base`, `template`; no `<source-api>`, `<source-cube>`, `<source-supabase>`.
- **Script**: exactly one, `https://cdn.jsdelivr.net/npm/bi-components@<exact version>/dist/bi-components.js`,
  with no inline code. No `on*` attribute, no `javascript:`, `data:` or `vbscript:` URL.
- **Attributes**: those of HTML listed in the validator, and for BI Components those of its manifest for that
  version (`scripts/bi-components.tags.json`): a misspelt attribute, which the library would ignore silently,
  is an error. Sizes need a unit.
- **CSS**: `<style>` and `style=""` without `@import` or `url()`.
- **Data**: `<source-table url>` is the mirror or the `original_url` of a source of `meta.yaml`, with an
  explicit `format=` that matches it; `measures-file` is refused. Every source listed must be read.
- **Content-Security-Policy**: injected by the build as the first element of `<head>` of every artifact
  (an artifact may not carry its own `http-equiv`):

  ```
  default-src 'none'; script-src https://cdn.jsdelivr.net 'wasm-unsafe-eval'; worker-src blob:;
  connect-src 'self' https://cdn.jsdelivr.net https://extensions.duckdb.org <hosts of the originals it reads>;
  style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; font-src https://cdn.jsdelivr.net;
  img-src 'self' data: blob:; base-uri 'none'; form-action 'none'
  ```

  DuckDB-WASM runs in a worker created from a `blob:` URL, compiles its WebAssembly (`wasm-unsafe-eval`),
  loads its `.wasm` from jsDelivr and the Parquet extension from extensions.duckdb.org. `render.mjs` renders
  every artifact under this policy and fails on any violation.
- **Footer**: the build appends to every artifact its description, its sources with their attribution and
  licence, and links to the gallery and to the page source.
- **Review**: every change goes through a pull request, the `ci` check and a human review. Licences such as
  DVF's forbid re-identification: no artifact may list addresses, parcels or individual records.

## Roadmap

- **Public MCP server** (Cloud Run): `search_sources` over this catalog, `query` (DuckDB on the server, read
  only, sources from the catalog, limits on time, memory and rows) to explore the data from Claude,
  `run_queries` so that a dashboard drawn in a conversation runs there, and `save_artifact`, which opens a
  pull request here with `artifacts/<id>/index.html` and `meta.yaml`; CI then validates and renders it.
- **Daily Claude tasks**: for live sources, propose a new artifact (as a pull request) when a finding changes,
  with a cap on pull requests per day.
- **Mirrors outside Git**: a public R2 bucket with CORS, refreshed on a schedule, so that dated mirrors can
  be added for every source without growing the repository.
- More sources and dashboards; BI Components fixes upstream (format from Content-Type, gzip, visible error when
  DuckDB cannot start, time zones), then a version bump here.

## Licence

Code: MIT (see [LICENSE](LICENSE)). Data: each source keeps its own licence, stated in `sources/<id>.yaml`
and on every page that uses it.
