# Open Data Analytics

A gallery of dashboards on open data, published at **https://opendata.unytics.io**.

Each dashboard is one static HTML page written with [BI Components](https://unytics.io/bi-components/)
([GitHub](https://github.com/unytics/bi-components)): HTML tags such as `<bar-chart>` or `<score-card>`, a
`<source-table>` pointing at a public file, and nothing else. The visitor's browser downloads the data and
computes every figure with DuckDB-WASM; the gallery has no server and no database. Git is the only database:
the catalog of sources, the dashboards and the small Parquet mirrors all live in this repository.

An MCP server, **https://opendata.unytics.io/mcp**, lets Claude (or any MCP client) search the catalog, analyse
open data with DuckDB, draw a live dashboard in the conversation, and propose it to the gallery as a pull request
(see [The MCP server](#the-mcp-server)).

## Structure

```
artifacts/<id>/index.html      the dashboard: HTML + BI Components tags
artifacts/<id>/meta.yaml       id, title, description, lang, sources, created, tags
artifacts/<id>/thumbnail.png   600x375 capture (made by scripts/render.mjs)
sources/<id>.yaml              one open dataset: publisher, licence, attribution, URL, columns, mirror
data/<source-id>.parquet       small mirror of a source, only when browsers cannot read the original
scripts/catalog.py             the catalog, and BI_COMPONENTS_VERSION: the one version of BI Components
scripts/validate.py            schema of meta.yaml and sources, HTML allowlist of the artifacts (check_artifact,
                               shared with the MCP server)
scripts/build_site.py          builds _site/: gallery, source pages, artifacts with their CSP, footer and theme
scripts/render.mjs             renders each artifact in Chromium, fails on any error, captures thumbnails
scripts/check_site.mjs         smoke test of the built gallery, search, source pages and light/dark switch
scripts/theme_check.mjs        the light/dark checks of render.mjs and check_site.mjs
scripts/refresh_mirrors.py     rebuilds data/ from original_url + mirror_sql with DuckDB (run by hand)
scripts/bump_bi_components.py  moves the gallery to another version of BI Components, in one command
tests/                         pytest: allowlist, schemas, build; worker.test.mjs: routing of the Worker
mcp/                           the MCP server (Python, FastMCP), its Dockerfile and its tests
cloudflare/                    the Worker that serves the MCP server at opendata.unytics.io/mcp
prompts/daily-artifact.md      the prompt of a daily task that proposes one new dashboard
.github/workflows/             ci.yml (job "ci", the required check), deploy.yml (GitHub Pages),
                               deploy-mcp.yml (Cloud Run), deploy-worker.yml (Cloudflare)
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

### Light and dark

Every page of the site, the dashboards included, is light by default for everyone, whatever the browser prefers:
the build writes `<html data-theme="light">`. A button, in the header of the gallery and in the footer of every
dashboard, switches to dark and back; `assets/theme.js` (served by the site, the only script of the site's own
origin that a dashboard loads: `'self'` in its `script-src`) keeps the choice in `localStorage` for the whole
gallery and applies it before the first paint. BI Components follow `data-theme` (Canvas, CanvasText). So a page
never paints `html`, `body` or `:root` (no `color`, `background`, `font-family`; Inter comes with the library) and
never sets `data-theme` itself: `validate.py` refuses both. Text colours are relative to the theme
(`color-mix(in srgb, CanvasText 65%, transparent)`, `var(--bic-...)`). `render.mjs` and `check_site.mjs` check, in
a browser that prefers dark, that a page is light, turns dark (page and components) after a click, and stays dark
on the next page.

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
   `https://cdn.jsdelivr.net/npm/bi-components@1.13.0/dist/bi-components.js`, which adds its stylesheet
   (`layout.css`) and the font Inter itself: no `<link>` is needed (one to `layout.css` of the same version is
   still accepted). It reads data with `<source-table>` whose `url` is the mirror or the `original_url` of a
   source listed in `meta.yaml`, always with an explicit `format=` (BI Components 1.13 can guess it, the gallery
   keeps it explicit). Its `<style>` sets typography only (see [Light and dark](#light-and-dark)).
3. Check it:

   ```sh
   pip install -r requirements.txt -r mcp/requirements.txt && npm ci && npx playwright install chromium
   python scripts/validate.py && python -m pytest -q && python -m pytest -q mcp/tests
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

Artifacts arrive from a public MCP server (save_artifact), so an artifact is treated as untrusted HTML. They are
enforced by `scripts/validate.py` (tested in `tests/test_validate.py`) and by the build:

- **Tags**: an allowlist of plain HTML for text and layout (headings, paragraphs, lists, tables, `div`,
  `span`, `a`, `details`...) and the BI Components tags. No `iframe`, `object`, `embed`, `form`, `input`,
  `img`, `svg`, `base`, `template`; no `<source-api>`, `<source-cube>`, `<source-supabase>`.
- **Script**: exactly one, `https://cdn.jsdelivr.net/npm/bi-components@<exact version>/dist/bi-components.js`,
  with no inline code. No `on*` attribute, no `javascript:`, `data:` or `vbscript:` URL.
- **Attributes**: those of HTML listed in the validator, and for BI Components those of its manifest for that
  version (`scripts/bi-components.tags.json`): a misspelt attribute, which the library would ignore silently,
  is an error. Sizes need a unit.
- **CSS**: `<style>` and `style=""` without `@import` or `url()`; no colour, background or font-family on
  `html`, `body` or `:root`, and no `data-theme` attribute (the reader chooses light or dark).
- **Data**: `<source-table url>` is the mirror or the `original_url` of a source of `meta.yaml`, with an
  explicit `format=` that matches it; `measures-file` is refused. Every source listed must be read.
- **Content-Security-Policy**: injected by the build as the first element of `<head>` of every artifact
  (an artifact may not carry its own `http-equiv`):

  ```
  default-src 'none'; script-src 'self' https://cdn.jsdelivr.net 'wasm-unsafe-eval'; worker-src blob:;
  connect-src 'self' https://cdn.jsdelivr.net https://extensions.duckdb.org <hosts of the originals it reads>;
  style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; font-src https://cdn.jsdelivr.net;
  img-src 'self' data: blob:; base-uri 'none'; form-action 'none'
  ```

  DuckDB-WASM runs in a worker created from a `blob:` URL, compiles its WebAssembly (`wasm-unsafe-eval`),
  loads its `.wasm` from jsDelivr and the Parquet extension from extensions.duckdb.org; `'self'` is for
  `assets/theme.js` only (the validator refuses any other script and inline code). `render.mjs` renders
  every artifact under this policy and fails on any violation.
- **Footer**: the build appends to every artifact its description, its sources with their attribution and
  licence, links to the gallery and to the page source, and the light/dark button.
- **Review**: every change goes through a pull request, the `ci` check and a human review. Licences such as
  DVF's forbid re-identification: no artifact may list addresses, parcels or individual records.

## BI Components version

The gallery and the MCP server use one exact version of BI Components, `BI_COMPONENTS_VERSION` in
`scripts/catalog.py` (today 1.13.0): the validator, the build and the reference the server gives models read it.
To move to another version, in one pull request:

```sh
python scripts/bump_bi_components.py 1.14.0   # the constant, the script line of every artifact, the manifest
# then mcp/requirements.txt: bi-components[yaml,sqlglot]==1.14.0 (the Python package, same version)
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
| `run_queries(queries)` | The query contract of BI Components (`claude-mcp` connector): a dashboard drawn as a Claude artifact, with no source tag, calls it to compute its figures on the catalog. Checked with the Python package (`validate_spec`, `compile_sql`, views). |
| `save_artifact(...)` | Checks the page with the rules of the gallery (`check_artifact` of `scripts/validate.py`, and `validate_dashboard`), writes the gallery version (adds the `<source-table>` elements), creates the branch `artifact/<id>-<hash7>`, commits `index.html`, `meta.yaml` and any new `sources/<id>.yaml`, and opens a pull request. It never merges. Answers the address of the pull request and the future address of the page. |

The instructions of the server tell the model: the catalog first, then the internet for an open dataset; analyse
with `query`; draw what it found in the conversation itself; propose a live dashboard as a Claude artifact written
with BI Components; call `save_artifact` only when the person asks to publish.

New sources: `save_artifact` accepts them (`new_sources`, the YAML of `sources/<id>.yaml`). One that browsers cannot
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
  2,000 rows per answer of `run_queries`. Server paths never appear in an answer.
- **Calls** per client address (the one Cloudflare saw), per instance: `query` 20 per minute, `run_queries` 120,
  `search_sources` 60, `save_artifact` 5 per hour and 50 per day for everyone together.
- **GitHub**: a token limited to this repository (contents and pull requests), read from Secret Manager, never
  logged or returned; `save_artifact` writes only to `artifact/*` branches and opens pull requests: no code path
  merges or writes to `main`. `GitHubWriter.from_app` (a GitHub App instead of a token) is the planned
  replacement (not implemented yet).

### Add the connector in Claude

Settings → Connectors → Add custom connector: name **Open Data Analytics**, URL `https://opendata.unytics.io/mcp`
(no authentication). Then ask a question on open data; for a live dashboard the artifact declares the capability
the reference describes, with the connector's name. Other MCP clients use the same URL (streamable HTTP).

### Run it locally

```sh
pip install -r mcp/requirements.txt
cd mcp && PUBLIC_URL=http://localhost:8080/mcp uvicorn oda_mcp.server:app --port 8080   # http://localhost:8080/mcp
# GITHUB_TOKEN_ODA=... enables save_artifact (pull requests on GITHUB_REPOSITORY_ODA, unytics/open-data-analytics)
python -m pytest -q mcp/tests          # tools, SSRF, contract, save_artifact on a fake GitHub, end to end
docker build -f mcp/Dockerfile -t opendata-mcp .   # from the root of the repository
```

### Deployment

- `deploy-mcp.yml` (after a merge that touches `mcp/`, the catalog or the rules, and by hand): builds
  `mcp/Dockerfile`, pushes it to Artifact Registry (`<region>-docker.pkg.dev/<project>/opendata/opendata-mcp`),
  copies `OPENDATA_GITHUB_TOKEN` to Secret Manager (`opendata-github-token`, through stdin), deploys the Cloud Run
  service `opendata-mcp` (0 to 2 instances, 2 CPU, 4 GiB: DuckDB 1 GB plus the download cache, which Cloud Run
  keeps in memory; 300 s timeout; `PUBLIC_URL=https://opendata.unytics.io/mcp`), runs a smoke test
  (`.github/workflows/mcp_smoke.py`: health, initialize, the five tools, a query), and redeploys the Worker when
  the Cloudflare secrets are set. The token could be a plain environment variable of the service instead; Secret
  Manager keeps it out of the service's configuration, which more people can read.
- `deploy-worker.yml` (after a change of `cloudflare/`, and by hand): tests the routing and deploys the Worker
  with the address of the service.
- Both fail at their first step, with the names of the missing secrets, when the secrets are not set. Neither runs
  on a pull request: `ci` does not depend on them.

## Maintainers: to do, in this order

1. **Google Cloud** (once; `PROJECT_ID`, `REGION`, e.g. `europe-west1`):

   ```sh
   gcloud services enable run.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com \
     iamcredentials.googleapis.com --project $PROJECT_ID
   gcloud artifacts repositories create opendata --repository-format docker --location $REGION --project $PROJECT_ID
   # The service account of the workflows
   gcloud iam service-accounts create opendata-deploy --project $PROJECT_ID
   SA=opendata-deploy@$PROJECT_ID.iam.gserviceaccount.com
   for role in roles/run.admin roles/artifactregistry.writer roles/iam.serviceAccountUser; do
     gcloud projects add-iam-policy-binding $PROJECT_ID --member serviceAccount:$SA --role $role; done
   # The secret of the GitHub token: the workflow adds versions, Cloud Run (its default service account) reads it
   gcloud secrets create opendata-github-token --replication-policy automatic --project $PROJECT_ID
   gcloud secrets add-iam-policy-binding opendata-github-token --project $PROJECT_ID \
     --member serviceAccount:$SA --role roles/secretmanager.admin
   NUMBER=$(gcloud projects describe $PROJECT_ID --format 'value(projectNumber)')
   gcloud secrets add-iam-policy-binding opendata-github-token --project $PROJECT_ID \
     --member serviceAccount:$NUMBER-compute@developer.gserviceaccount.com --role roles/secretmanager.secretAccessor
   # Workload Identity Federation for this repository only
   gcloud iam workload-identity-pools create github --location global --project $PROJECT_ID
   gcloud iam workload-identity-pools providers create-oidc open-data-analytics --location global \
     --workload-identity-pool github --project $PROJECT_ID --issuer-uri https://token.actions.githubusercontent.com \
     --attribute-mapping google.subject=assertion.sub,attribute.repository=assertion.repository \
     --attribute-condition "assertion.repository == 'unytics/open-data-analytics'"
   gcloud iam service-accounts add-iam-policy-binding $SA --project $PROJECT_ID --role roles/iam.workloadIdentityUser \
     --member "principalSet://iam.googleapis.com/projects/$NUMBER/locations/global/workloadIdentityPools/github/attribute.repository/unytics/open-data-analytics"
   ```

   If a pool `github` already exists in the project, add only the provider. The service is public
   (`--allow-unauthenticated`): an organisation policy that forbids `allUsers` must allow it for this project.
2. **GitHub token**: a fine-grained personal access token on `unytics/open-data-analytics` only, with Contents:
   read and write, and Pull requests: read and write. Create the labels `artifact` and `needs-mirror` (without
   them the pull requests open, unlabelled).
3. **Secrets of the repository** (Settings → Secrets and variables → Actions): `GCP_PROJECT_ID`, `GCP_REGION`,
   `GCP_SERVICE_ACCOUNT` (`opendata-deploy@<project>.iam.gserviceaccount.com`), `GCP_WORKLOAD_IDENTITY_PROVIDER`
   (`projects/<number>/locations/global/workloadIdentityPools/github/providers/open-data-analytics`),
   `OPENDATA_GITHUB_TOKEN` (the token of step 2), then run **Actions → deploy-mcp → Run workflow**.
4. **DNS and Cloudflare** (zone unytics.io), once GitHub Pages shows the certificate of opendata.unytics.io as
   issued (Settings → Pages, "Enforce HTTPS" available):
   - set the DNS record `opendata` to **Proxied** (orange cloud);
   - set SSL/TLS of the zone to **Full** (not Flexible: with Flexible, Cloudflare calls GitHub Pages over http,
     which redirects to https, in a loop);
   - create an API token with Workers Scripts: Edit (account) and Workers Routes: Edit (zone unytics.io); add the
     secrets `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID`; run **Actions → deploy-worker → Run workflow**.
     Its smoke test calls `https://opendata.unytics.io/mcp`.
5. **Ruleset of `main`** (Settings → Rules): pull request required, status check **`ci`** required (the job that
   now also runs the tests of the MCP server, its image and the Worker's routing), no force push, no deletion. No
   workflow and no code pushes to `main`; `deploy-mcp` and `deploy-worker` are not required checks.
6. **Claude**: add the connector (see [Add the connector in Claude](#add-the-connector-in-claude)) and try a
   question, a dashboard, then a `save_artifact` (a pull request appears, labelled `artifact`).
7. **Daily task** (optional): a scheduled task in Claude with the connector and web search, whose prompt is
   [prompts/daily-artifact.md](prompts/daily-artifact.md) (everything under its line). It opens at most one pull
   request a day; a person reviews and merges.

## Roadmap

- **Mirrors outside Git**: a public Cloudflare R2 bucket with CORS, refreshed on a schedule, so that a source
  marked `needs-mirror` gets its mirror without a commit, and dated mirrors do not grow the repository.
- **A GitHub App** for `save_artifact` (`GitHubWriter.from_app`) instead of a personal token: short-lived tokens,
  pull requests by a bot.
- **Directories**: list the connector in the Claude and ChatGPT directories of MCP servers.
- **Daily task**: run [prompts/daily-artifact.md](prompts/daily-artifact.md) every day, with a cap on open pull
  requests.
- More sources and dashboards; BI Components fixes upstream (gzip, time zones), then a version bump here.

## Licence

Code: MIT (see [LICENSE](LICENSE)). Data: each source keeps its own licence, stated in `sources/<id>.yaml`
and on every page that uses it.
