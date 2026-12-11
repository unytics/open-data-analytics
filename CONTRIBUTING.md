# Contributing

Dashboards and sources are welcome as pull requests.

- **A dashboard** is a folder `artifacts/<id>/` with `index.html`, `meta.yaml` and `thumbnail.png`. Follow
  "Add an artifact" in the [README](README.md#add-an-artifact): HTML and BI Components tags only, one script
  (BI Components 1.12.0 from jsDelivr), data only from the sources of the catalog, explicit `format=`.
- **A source** is a file `sources/<id>.yaml`, plus `data/<id>.parquet` when the original is large or not
  readable by browsers. Only open data with a licence that allows reuse; give the exact attribution.
- **Before opening the pull request**, run `python scripts/validate.py`, `python -m pytest -q`,
  `python scripts/build_site.py` and `node scripts/render.mjs`: the `ci` check runs the same, and every artifact
  must render without a console error, a component in error or still loading, or a key figure without a number.
- **Every figure in a title must be true** for the data the page reads. For live sources, prefer a headline
  that stays true, or an `<inline-value>` in it.
- Keep pages free of personal data: no addresses, parcels or individual records.
