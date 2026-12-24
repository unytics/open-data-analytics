# Notes for agents

Gallery of BI Components dashboards on open data, published at https://opendata.unytics.io. Git is the only
database. Read README.md for the structure and the commands.

Rules:
- One folder per artifact: `artifacts/<id>/` with `dashboard.html`, `meta.yaml`, `thumbnail.png`, nothing else.
  `dashboard.html` is a fragment: the content only (headings, text, BI Components tags, `<source-table>`,
  `<source-view>`, an inline `<style>` or `<script>` if needed), no `<!DOCTYPE>`, `<html>`, `<head>`, `<body>`, no
  script file. `meta.yaml` lists the sources the page reads and its `lang` (French data in French, international data
  in English; gallery and docs in English).
- The site is one Host page (`scripts/host.js`, written to `_site/assets/host.js`) with navigation without reload:
  each artifact is shown by `embedDashboard` in a sandboxed frame (opaque origin, no network, no access to the page),
  its tables loaded by `createDuckDBEngine` in the Host. Any HTML and inline JS is allowed in a fragment; queries
  must pass the safe SQL of the Host (`validateTableSpec`): conditions in `case when`, no `filter (where ...)`, no
  `where=`, no sub-query; anything else goes in a `<source-view>`.
- `scripts/validate.py` checks only: meta.yaml and sources schemas, fragment shape and size, `<source-table>` reading
  the catalog. `scripts/render.mjs` renders every artifact in its frame and fails on any error (component, Host,
  console of any frame): never weaken a check to make a page pass, fix the page.
- Light or dark is the reader's choice (button of the header, `theme.js`, given to the frame with `setState`): a
  fragment never sets `color` or `background` on `html`, `body` or `:root`. Text colours relative to the theme:
  `color-mix(in srgb, CanvasText 65%, transparent)`, `var(--bic-...)`.
- The version of BI Components is written once, `BI_COMPONENTS_VERSION` in `scripts/catalog.py`: change it with
  `python scripts/bump_bi_components.py <version>`, and `mcp/requirements.txt` to the same version.
- No service worker, no Parquet conversion of live sources: the gain measured was nil.
- Plausible (audience) is written only by the deploy build (`ODA_ANALYTICS=1`), on the Host pages, never in a frame
  or in the page to download; tests answer plausible.io empty.
- `<source-table>` always has an explicit `format=` (the library guesses from the extension only) and reads the
  mirror `../../data/<source-id>.parquet` or the `original_url` of a source in `sources/`.
- DuckDB-WASM has no time zone support: TIMESTAMPTZ `::date` fails; use `epoch_ms(epoch_ms(col))::date` or
  `epoch()` comparisons. No `.csv.gz` in the browser: mirror it.
- Licences: every source states licence, licence URL and attribution; respect conditions of use (DVF: no
  re-identification). Only open data that may be redistributed gets a mirror; keep mirrors small (< 5 MB).
- Never name any customer or user of BI Components, anywhere (code, data, commits, pull requests).
- MCP server (`mcp/`): the FastMCP of `bi_components.mcp.create_mcp_server` with `tools=[]`: `run_queries` only (the
  library's tool, on `DashboardEngine` of `engine.py`, limits `engine.LIMITS`), ODA's five tools added to it, the
  limits per address a middleware (`limits.RateLimits`); the name and input (`queries`) of `run_queries` are a contract with
  published dashboards: never change them. Its queries and answers follow the answer contract of the pinned
  BI Components (contract 2 since 1.19.0: `contract: 2` in each, `columns` in answers): a page on another contract,
  or none, is refused with a message; change them only by moving BI Components. Its rules of a page come from `scripts/validate.py` (`check_artifact`), never a copy; the
  page skeleton models get is in `mcp/oda_mcp/texts.py` (keep it valid: a test checks it). `save_artifact` takes the
  whole page Claude wrote and writes its fragment (`gallery.gallery_fragment`) to `dashboard.html`. `save_artifact` opens
  pull requests on `artifact/*` branches and never merges; no code or workflow writes to `main`. `add_source` registers
  an open dataset as a pending source (`mcp/oda_mcp/pending.py`, Firestore `pending_sources`): usable at once by every
  tool under its table name, its pull request (`sources/<id>.yaml`, labels `artifact` and `source`) reviewed meanwhile;
  removed when that pull request is closed or after 30 days unmerged; the deployed catalog wins on the same id. No token in code
  or logs. External URLs go through `mcp/oda_mcp/fetch.py` only (SSRF guards).
- Check before a pull request: `python scripts/validate.py && python -m pytest -q && python -m pytest -q mcp/tests
  && node --test tests/worker.test.mjs && python scripts/build_site.py && node scripts/render.mjs
  && node --test tests/render.test.mjs && npx pagefind --site _site && node scripts/check_site.mjs`.
- Community (votes, sorting, reports): `mcp/oda_mcp/api.py` (/api/, Turnstile checked on every POST, fingerprints
  only: never an address or a user agent stored or logged, no cookie), `mcp/oda_mcp/store.py` (ArtifactStore, neutral
  names; its versions are an ArtifactStore of BI Components, `bi_components.store`), `firestore.py`. The site writes its controls only with ODA_TURNSTILE_SITE_KEY and shows them only once
  /api/counts answers. The server is the single source of truth of votes: no vote state in the browser, no cache
  of counts on the server; the page shows /api/counts (with `mine`) at load, then the answer of each POST. Check: `node scripts/check_community.mjs` on a site built with a test key (ci.yml).
- `main` is protected: work on a branch, open a pull request; the required check is the `ci` job.
- Dashboard pull requests (label `artifact`, opened by `save_artifact`) are reviewed and merged automatically, by a
  daily scheduled run of the skill `.claude/skills/review-dashboard-prs/SKILL.md`: facts (`ci`, preview thumbnail,
  sources and their size), security and relevance review, figures recomputed, a mirror added (aggregated to fit
  `MAX_MIRROR_BYTES` of `validate.py`, the one limit) and the CI thumbnail committed, then one comment and merge
  (squash), changes needed or declined. It merges only pull requests that
  change `artifacts/<id>/`, new `sources/<id>.yaml` and its own mirrors in `data/`; never weaken it to let a page pass.
  Its helpers (`scripts/pr_facts.py`, `query.py`, `wait.py` in that folder) are tested by `tests/test_review_skill.py`.
- Weekly analysis: the skill `.claude/skills/weekly-analysis/SKILL.md`, run unattended once a week: one timely
  topic (never elections, armed-conflict casualties or individual people), official open data, one dashboard, at most
  one pull request, opened with git and `gh api` (not with the connector). Its files and checks are those of
  `save_artifact`: `scripts/oda_local.py build` runs `_save` of `mcp/oda_mcp/server.py` with local stand-ins for
  GitHub and the database, never a copy of its rules. The review is the skill review-dashboard-prs in a separate
  subagent that gets only the pull request number; the author never merges. Tested by `tests/test_weekly_skill.py`.
- `ci.yml` checks a pull request that changes only `artifacts/<id>/`, `sources/<id>.yaml` or `data/<id>.parquet` on
  the dashboards it touches only (`scripts/ci_scope.py`); any other change runs the full suite, as main does. Label
  `needs-mirror`: `validate.py --pending-mirror` reports "needs mirror" as waiting for the mirror, not as an error.
