# Notes for agents

Gallery of BI Components dashboards on open data, published at https://opendata.unytics.io. Git is the only
database. Read README.md for the structure and the commands.

Rules:
- One folder per artifact: `artifacts/<id>/` with `index.html`, `meta.yaml`, `thumbnail.png`, nothing else.
  `meta.yaml` lists the sources the page reads; `lang` matches `<html lang>` (French data in French,
  international data in English; gallery and docs in English).
- Allowlist only (`scripts/validate.py`): plain HTML for text and layout plus BI Components tags; exactly one
  script, `https://cdn.jsdelivr.net/npm/bi-components@1.12.0/dist/bi-components.js`; no inline script, no `on*`
  attribute, no `javascript:`, no iframe/object/embed/form/img; no `<source-api>`; never add a CSP yourself
  (the build injects it). Never weaken a check to make a page pass: fix the page.
- `<source-table>` always has an explicit `format=` (the library guesses from the extension only) and reads the
  mirror `../../data/<source-id>.parquet` or the `original_url` of a source in `sources/`.
- DuckDB-WASM has no time zone support: TIMESTAMPTZ `::date` fails; use `epoch_ms(epoch_ms(col))::date` or
  `epoch()` comparisons. No `.csv.gz` in the browser: mirror it.
- Licences: every source states licence, licence URL and attribution; respect conditions of use (DVF: no
  re-identification). Only open data that may be redistributed gets a mirror; keep mirrors small (< 5 MB).
- Never name any customer or user of BI Components, anywhere (code, data, commits, pull requests).
- Check before a pull request: `python scripts/validate.py && python -m pytest -q && python scripts/build_site.py
  && node scripts/render.mjs && npx pagefind --site _site && node scripts/check_site.mjs`.
- `main` is protected: work on a branch, open a pull request; the required check is the `ci` job.
