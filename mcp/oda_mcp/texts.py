"""What the model reads: the instructions of the server, and the reference of bi_components_reference."""

from __future__ import annotations

from typing import Any

from bi_components import Engine, QueryError

from .repo import BI_COMPONENTS_SCRIPT, Repository, table_name

# The identity of the server (serverInfo of initialize). CONNECTOR is also the name to give the connector in Claude.
SERVER_NAME = "open-data-analytics"
CONNECTOR = "Open Data Analytics"
SERVER_VERSION = "1.5.0"
DESCRIPTION = ("Search a curated catalog of open data, add any open dataset to it, analyse it with DuckDB, build live "
               "dashboards with BI Components and propose them to the public gallery of opendata.unytics.io.")


def icons(site_url: str) -> list[dict]:
    """The icons of the server: the favicons of the site (static/), by absolute https address."""
    site = site_url.rstrip("/")
    return [
        {"src": f"{site}/favicon.svg", "mimeType": "image/svg+xml", "sizes": ["any"]},
        {"src": f"{site}/apple-touch-icon.png", "mimeType": "image/png", "sizes": ["180x180"]},
    ]


def catalog_topics(repo: Repository) -> list[str]:
    """The tags of the sources of the catalog, in order, once each: what the catalog covers today."""
    return list(dict.fromkeys(str(tag) for source in repo.sources.values() for tag in source.get("tags") or []))


def live_sources(repo: Repository) -> list[str]:
    """The titles of the sources updated every hour or more often (their files are read again when asked)."""
    frequent = ("minute", "hour", "real time")
    return [str(s.get("title", sid)).split(" (")[0] for sid, s in repo.sources.items()
            if any(word in str(s.get("update_frequency", "")).lower() for word in frequent)]


def search_sources_description(repo: Repository, site_url: str) -> str:
    """When to call search_sources: the connector computes on raw open data; a published figure may need only the web."""
    live = "; ".join(live_sources(repo))
    return (f"Searches the curated catalog of open data of {CONNECTOR} ({len(repo.sources)} datasets; topics: "
            f"{', '.join(catalog_topics(repo))}) and returns up to 10 sources, best match first, each with: its table "
            "name (for query and for dashboards), columns with types and units, licence, licence URL, attribution, "
            "publisher, original URL, update frequency and the gallery dashboards that already use it.\n"
            f"Call it first when the person names this connector, or asks for public statistics on these topics computed "
            "from the raw data (an aggregate, a ranking, a comparison or a join that is not published as such), the "
            f"latest values of a live feed ({live}), a live dashboard, or a proposal to the gallery of {site_url}. A "
            "figure already published and easy to find may need only a web search. If nothing in the catalog fits, "
            "find an open dataset on the web and read it with query by its https URL.")


def instructions(site_url: str, repository: str) -> str:
    return f"""Open Data Analytics: a curated catalog of open datasets, DuckDB on the server to analyse them (and any public https file), and a public gallery of live dashboards at {site_url}, written with BI Components. Anyone can propose a dashboard to the gallery from this conversation.

When to use it: when the person names this connector, or wants figures computed on the raw data of open datasets (aggregates, filters, rankings, joins nobody has published), the latest values of a live feed, a live dashboard that recomputes through this connector, or a proposal to the gallery. A figure already published and easy to find may need only a web search.

Workflow:
1. Find data. Call search_sources with the words of the question (topic, place, publisher). Each source comes with its table name (owid_co2), columns with units, licence, attribution and the gallery dashboards that already use it (status pending: added with add_source, usable, not reviewed yet). If nothing fits, search the web for an open dataset from its publisher: a public https file (CSV, Parquet, JSON), no login, an open licence (Licence Ouverte, CC BY, CC0, ODbL, public domain). Prefer light files (a few MB) that browsers may read (CORS): the gallery can read them as they are.
2. Explore and query. Call query: one read-only DuckDB statement on catalog tables (by table name) or on a URL, read_csv_auto('https://...'), read_parquet(...), read_json_auto(...). Start with DESCRIBE or a few rows, check units and coverage, then aggregate: at most 500 rows come back, 30 s per query. Quote only figures you read, with the source and its licence.
3. Answer in the conversation first, with your own text, tables or charts: this server draws nothing in the conversation.
4. Build a dashboard when it helps or the person asks: a plain HTML page artifact written with BI Components. Do not use Claude's built-in data or dashboard artifact types: they cannot run BI Components nor be proposed to the gallery. Call bi_components_reference once per conversation, then write the HTML artifact exactly as it says: the BI Components script line, components that read catalog tables by name or a <source-view>, no source tag. The artifact computes its figures by calling run_queries through this connector; it declares that capability with the connector's name as the person named it in Claude ("{CONNECTOR}" if they followed the setup guide; ask if unsure). Never call run_queries yourself. Show the artifact and check it with the person. A dashboard reads tables of the catalog only: for a dataset found on the web, first call add_source with its YAML (from what you read in the file and on the publisher's site: never invent a licence), after telling the person it adds a public source to the catalog; its table is usable at once, and its pull request is reviewed meanwhile.
5. Propose it to the gallery. Once the person has seen the dashboard and is happy with it, offer once, in one or two sentences, to propose it to the public gallery: what it adds (a live page at {site_url}, open to everyone, that keeps recomputing), and that an automated review checks it first. Do not insist if they decline or do not answer. Call save_artifact only when the person asks or agrees, after telling them it will be public. save_artifact checks the page against the rules of the gallery (it answers what to fix if refused: fix and call again), then opens a pull request on github.com/{repository} with the label `artifact` (plus `needs-mirror` when a new source cannot be read by browsers as it is). The CI of the repository checks the rules and renders the page in a browser. Then an automated review checks it (security, rendering, relevance and recomputed figures, data size), usually within a day: it merges a good proposal, and otherwise answers on the pull request with what to change; the maintainer can still intervene. After the merge the page goes live at {site_url}/artifacts/<id>/. Give the person the pull request link and that future address.

Rules:
- Public means public: the pull request and the page are public. The repository is under the MIT licence; each source keeps its own licence, and the gallery shows its attribution on every page that uses it. Put nothing personal in a title, description or page.
- Name sources and licences in answers and pages. No personal data: no names, addresses, parcels or individual records of people (DVF forbids re-identification).
- Credit: before save_artifact, ask whether the person wants to be credited on the page, with a name or pseudonym (author_name) and, if they like, an https link (author_url: their GitHub, LinkedIn or own page). Both are public. Use only what they give; never fill them from what you know of them. No answer or no: no credit.
- Title: what the page shows, 120 characters at most; description: two or three sentences, 500 at most; the h1 states the finding. Language of the page: the language of its data's audience (French public data in French, international data in English).
- A source of the page that is not in the catalog: register it with add_source first (the dashboard then runs in Claude), and list it in sources of save_artifact; new_sources of save_artifact does the same without add_source, but the dashboard cannot run before it is merged. Its YAML (licence, licence URL, attribution, columns...) comes from what you read on the publisher's site; never invent a licence.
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
- This one script file, {script} (it adds the stylesheet and the font Inter itself; run_queries answers its query
  contract only: with BI Components older than 1.19.0, every component shows an error). Inline scripts and any HTML
  are allowed: in the gallery they run in the sandboxed frame, with no network (fetch fails) and no access to the page.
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
- A source outside the catalog: add_source registers it (pending), and the artifact reads its table at once; list
  it in sources of save_artifact, which proposes it with the dashboard.
"""


class _Accepted(Engine):
    """What the reference of the tags leaves in: table mode on the views of a page (the tables of the catalog are read
    as views, no source tag). It answers no query: only its `reference` is read."""

    def __init__(self, capabilities: dict) -> None:
        self._capabilities = capabilities

    def capabilities(self) -> dict[str, Any]:
        return self._capabilities

    def query(self, spec: Any, *, rights: Any, options: dict | None = None) -> dict:
        raise QueryError("The reference answers no query.")


def reference(repo: Repository, capabilities: dict) -> str:
    tables = capabilities.get("tables", {})
    caps = {"modes": ["table"], "views": capabilities.get("views")}
    parts = [
        _Accepted(caps).reference(setup="sandbox").rstrip(),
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
        # pending: registered with add_source, usable now, not merged yet (its pull request is reviewed)
        "status": "pending" if repo.is_pending(sid) else "catalog",
        "page": None if repo.is_pending(sid) else f"{site_url.rstrip('/')}/sources/{sid}/",
        "dashboards": [f"{site_url.rstrip('/')}/artifacts/{aid}/" for aid in repo.used_by(sid)],
    }
