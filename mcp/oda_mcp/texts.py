"""What the model reads: the instructions of the server, and the reference of bi_components_reference."""

from __future__ import annotations

from bi_components import components_reference

from .repo import BI_COMPONENTS_SCRIPT, BI_COMPONENTS_VERSION, Repository, table_name

CONNECTOR = "Open Data Analytics"


def instructions(site_url: str) -> str:
    return f"""Open Data Analytics: analyse open data with DuckDB, then make dashboards for the public gallery {site_url}.

How to work:
1. Look in the catalog first: search_sources with the words of the question (a topic, a place, a publisher). It gives
   each source its table name (owid_co2), columns, licence and attribution. The catalog is small and curated.
2. When the catalog has nothing that answers, look on the internet (your web search) for an open dataset: a public
   https file (CSV, Parquet, JSON) under an open licence (Licence Ouverte, CC BY, ODbL, public domain...), from its
   publisher. Prefer files that browsers may read (CORS) and that are light (a few MB): they can be added to the
   gallery as they are.
3. Analyse with query: one DuckDB SELECT on the tables of the catalog (by table name), or on a public URL:
   select * from read_csv_auto('https://...'). Look at the columns and a few rows first, then aggregate. Quote the
   figures you read, never figures you guess, and name the source and its licence.
4. Show what you found in the conversation yourself (your own charts, tables or text): this server has no tool that
   draws in the conversation.
5. Then, if a live dashboard would help, propose one: a Claude artifact written with BI Components. Call
   bi_components_reference first (once per conversation): it gives the tags, the rules of the page and the tables.
   The page reads the catalog through this connector (run_queries), with no source tag, so it only reads sources of
   the catalog. Do not call run_queries yourself: the page calls it.
6. Call save_artifact only when the person asks to publish the dashboard in the gallery. It opens a pull request
   that a maintainer reviews; nothing is published before that. Give the person the address of the pull request.
"""


RULES = """## A dashboard of the gallery: the page

Write a whole document, in the language of its data's audience (French public data in French, international data in
English). It is a Claude artifact now; once published, the gallery keeps the content of its <body> with its <style>
and inline scripts (artifacts/<id>/dashboard.html), adds the <source-table> of each source, and shows it in a sandboxed
frame of BI Components (no network, no access to the page of the site), with the library of the gallery:

<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>A title that says what the page shows</title>
<script src="{script}" defer></script>
<style>.note{{color:color-mix(in srgb,CanvasText 65%,transparent)}}</style>
</head>
<body>
<h1>The finding, as a sentence</h1>
<p>What the page shows, from which data.</p>
<bi-row>
  <score-card title="World, 2025 (Mt CO₂)" table="world" measure="max(case when year = 2025 then co2 end)" format="int"></score-card>
</bi-row>
<source-view name="world">select *, make_date(year::int, 1, 1) as date from owid_co2 where country = 'World'</source-view>
<line-chart title="World emissions (Mt CO₂)" table="world" measure="max(co2) as CO2" by="date" format="int" height="260px"></line-chart>
</body>
</html>

Rules (checked by save_artifact and by the CI of the gallery, which renders the page and fails on any error):
- This one script file, {script} (it adds the stylesheet and the font Inter itself). Inline scripts and any HTML are
  allowed: in the gallery they run in the sandboxed frame, with no network (fetch fails) and no access to the page.
- No source tag: no <source-table>, <source-api>, <source-cube>, <source-supabase>. A component reads a table of
  the catalog by its table name, table="owid_co2", or a <source-view> of the page (one SELECT on catalog tables,
  for joins, computed columns, filters). save_artifact adds the gallery's own <source-table> elements.
- measure, by and sort-by are plain SQL expressions with these functions only: sum avg min max count median mode
  any_value first last round floor ceil abs sign sqrt power ln log greatest least coalesce nullif date_trunc
  date_part strftime year month day week quarter hour minute dayofweek lower upper trim length concat substr
  replace left right, with cast, case when, extract. A condition goes in case when:
  max(case when year = 2025 then co2 end); no filter (where ...), no where= attribute, no sub-query. Anything else
  (make_date, joins, windows, regexp, computed columns, a subset of rows) goes in a <source-view>, which may use any
  DuckDB function.
- Sizes with a unit (height="260px").
- Light or dark is the reader's choice (a button of the gallery): no color or background on html, body or :root.
  Text colors relative to the theme: CanvasText, color-mix(in srgb, CanvasText 65%, transparent), var(--bic-...).
- Declare the capability of the artifact {{"mcp": {{"servers": [{{"server": "NAME", "tools": ["run_queries"]}}]}}}},
  NAME being this connector as named in Claude ({connector} by default).
- Dates: a column of type DATE or TIMESTAMP for time="month" and <period-filter> (date-column="..."), and the
  period-filter default relative (365d, this_year) for live data. Licences: no addresses, parcels or individual
  records of people (DVF). Name the source in the text; the gallery adds its attribution.
- A source outside the catalog cannot be read by the artifact before it is published: save_artifact with
  new_sources adds it, and the dashboard works in the gallery once merged.
"""


def reference(repo: Repository, capabilities: dict) -> str:
    tables = capabilities.get("tables", {})
    caps = {"modes": ["table"], "views": capabilities.get("views")}
    parts = [
        components_reference(capabilities=caps, setup="sandbox", version=BI_COMPONENTS_VERSION).rstrip(),
        RULES.format(script=BI_COMPONENTS_SCRIPT, connector=CONNECTOR).rstrip(),
        "## The tables of the catalog (search_sources gives their descriptions, licences and units)",
        "",
        *(f"- {table} ({repo.tables[table]}): {', '.join(columns)}" for table, columns in tables.items()),
    ]
    return "\n\n".join(parts[:2]) + "\n\n" + "\n".join(parts[2:]) + "\n"


def describe_source(repo: Repository, sid: str, source: dict, site_url: str) -> dict:
    return {
        "id": sid,
        "table": table_name(sid),
        "title": source.get("title"),
        "description": source.get("description"),
        "publisher": source.get("publisher"),
        "columns": source.get("columns") or [],
        "licence": source.get("licence"),
        "licence_url": source.get("licence_url"),
        "attribution": source.get("attribution"),
        "homepage": source.get("homepage"),
        "original_url": source.get("original_url"),
        "format": source.get("format"),
        "mirror_url": repo.mirror_url(sid, site_url),
        "update_frequency": source.get("update_frequency"),
        "notes": source.get("notes"),
        "page": f"{site_url.rstrip('/')}/sources/{sid}/",
        "dashboards": [f"{site_url.rstrip('/')}/artifacts/{aid}/" for aid in repo.used_by(sid)],
    }
