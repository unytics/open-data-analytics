"""The MCP server of Open Data Analytics: FastMCP over streamable HTTP, served at PUBLIC_URL (/mcp).

Five tools:
- search_sources (model): the catalog of the gallery (sources/*.yaml);
- query (model): DuckDB on the server, on the tables of the catalog and on public https files;
- bi_components_reference (model): the tags of BI Components and the rules of a page of the gallery. A tool rather
  than a resource: a model calls a tool when it needs it, while clients only read a resource the person attaches;
  and the reference is too long (about 18,000 characters) for the instructions of the server;
- run_queries (the dashboards of Claude artifacts, not the model): the tool of `bi_components.mcp.create_mcp_server`,
  on the DuckDB of the catalog (engine.DashboardEngine) with the limits engine.LIMITS: `{id: QuerySpec}` ->
  structuredContent {answers}, as src/connectors/claude-mcp.js of BI Components expects;
- save_artifact (model, only when the person asks): opens a pull request with the page of the gallery: a new version
  of the artifact (ArtifactStore.save_version), then proposed for review (promote: the pull request).

The server is the FastMCP of `create_mcp_server(tools=[])`, `run_queries` only, with the four tools of this module added to
it, and the limits per address as a middleware (limits.RateLimits). The same service answers /api/ (api.py): the
votes, reports and counts of the gallery.

    uvicorn oda_mcp.server:app --app-dir mcp --port 8080        # http://localhost:8080/mcp
"""

from __future__ import annotations

import datetime as dt
import functools
import hashlib
import json
import logging
import re
from typing import Annotated, Any

from collections.abc import Sequence

from bi_components import Artifact, Caller
from bi_components.mcp import create_mcp_server
import fastmcp
from fastmcp import FastMCP
from fastmcp.server.transforms import Transform
from fastmcp.tools.base import Tool, ToolResult
from mcp.types import Icon, TextContent, ToolAnnotations
from pydantic import Field
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from . import api, gallery
from .config import Settings, from_env
from .engine import LIMITS, DashboardEngine, Engine, Refused
from .fetch import Fetcher, FetchError
from .github import GitHubError, GitHubWriter
from .hardening import forget_secrets, limit_memory
from .limits import RateLimits
from .requestlog import RequestLog
from .origin import OriginAuth
from .repo import (BI_COMPONENTS_VERSION, ID_RE, SOURCE_FIELDS, Repository, author_problems, check_artifact, check_source,
                   table_name)
from .pending import MAX_PENDING, MemoryPending, PendingCatalog, PendingStore, new_entry
from .store import ArtifactStore, CompositeStore, GitHubPublisher, MemoryRecords
from .texts import (CONNECTOR, DESCRIPTION, SERVER_NAME, SERVER_VERSION, describe_source, icons, instructions, reference,
                    search_sources_description)

log = logging.getLogger("oda_mcp")
MAX_HTML = 200_000
NEEDS_MIRROR = "needs-mirror"
MIRROR_ERRORS = ("needs mirror: ",)


def _text(value: str) -> list[TextContent]:
    return [TextContent(type="text", text=value)]


def refused(message: str) -> ToolResult:
    return ToolResult(content=_text(message), is_error=True)


# run_queries as clients have always seen it: the words of this server (the model reads data with query, not
# query_data) and openWorldHint false (it reads the catalog only). Its input and its answers are those of the library:
# the answer contract of the pinned BI Components (2 since 1.19.0).
RUN_QUERIES_DESCRIPTION = """Not for the model: called by dashboards themselves (Claude artifacts written with BI Components) to compute
their figures on catalog tables. To read data, call query. Answers each query of a batch (answer contract 2 of
BI Components): structuredContent { answers: { id: { contract, columns, rows, meta } | { contract, error } } }."""


class RunQueriesWords(Transform):
    """The description and annotations of run_queries of this server, on the tool of `bi_components.mcp`."""

    def _same(self, tool: Tool) -> Tool:
        if tool.name != "run_queries":
            return tool
        return tool.model_copy(update={"description": RUN_QUERIES_DESCRIPTION,
                                       "annotations": ToolAnnotations(readOnlyHint=True, openWorldHint=False)})

    async def list_tools(self, tools: Sequence[Tool]) -> Sequence[Tool]:
        return [self._same(tool) for tool in tools]

    async def get_tool(self, name: str, call_next: Any, *, version: Any = None) -> Tool | None:
        tool = await call_next(name, version=version)
        return self._same(tool) if tool is not None else None


def create_server(settings: Settings, *, repo: Repository | None = None, writer: GitHubWriter | None = None,
                  fetcher: Fetcher | None = None, store: ArtifactStore | None = None,
                  pending: PendingStore | None = None) -> FastMCP:
    repo = repo or Repository()
    # The pending sources of add_source (pending.py): read by every tool as the catalog until merged and deployed
    pending_catalog = PendingCatalog(pending if pending is not None else MemoryPending(), lambda: repo.deployed,
                                     getattr(writer, "pull_request_state", None))
    repo.pending = pending_catalog.sources
    if store is None and writer is not None:
        store = CompositeStore(MemoryRecords(), GitHubPublisher(writer, settings.base_branch))
    fetcher = fetcher or Fetcher(settings.cache_dir, max_bytes=settings.max_download_bytes, timeout=settings.download_timeout_s,
                                 ttl=settings.cache_ttl_s, max_cache_bytes=settings.max_cache_bytes)
    engine = Engine(settings, repo, fetcher)
    site = settings.site_origin

    # run_queries is the tool of BI Components, on the DuckDB of the catalog; the other tools are this server's
    # Open data: the same caller for every request, no rights (every row), no store of the library (save_artifact is
    # this server's); DashboardEngine refuses any right it would be given
    everyone = Caller(rights=None)
    # No subscriptions/listen (MCP 2026-07-28): that request opens a stream the server keeps open for change
    # notifications, and this server never sends one (its tools do not change while it runs, it keeps no state between
    # requests and runs on several instances). Served, Claude opened one per connection and Cloud Run held each until its
    # timeout, billed all along (the log of each MCP request, requestlog.py, showed it). Without it the server does not
    # advertise listChanged, and answers the method "Method not found". Read when the server is built.
    fastmcp.settings.enable_subscriptions_listen = False
    mcp = create_mcp_server(DashboardEngine(engine), caller=lambda request: everyone, tools=[], limits=LIMITS,
                            name=SERVER_NAME, version=SERVER_VERSION,
                            instructions=instructions(site, settings.repository), website_url=site,
                            icons=[Icon.model_validate(icon) for icon in icons(site)])
    mcp.add_transform(RunQueriesWords())
    mcp.add_middleware(RateLimits(settings))
    # serverInfo.title and .description: FastMCP has no argument for them, its low-level server (the MCP SDK) has
    mcp._mcp_server.title = CONNECTOR
    mcp._mcp_server.description = DESCRIPTION
    read_only = ToolAnnotations(readOnlyHint=True, openWorldHint=False)

    @mcp.tool(title="Search the catalog of open data", annotations=read_only, description=search_sources_description(repo, site))
    def search_sources(
        text: Annotated[str, Field(description="Words of the topic, place or publisher: 'CO2 emissions', 'électricité', 'earthquakes'. Empty: list the catalog")] = "",
    ) -> ToolResult:
        # The description (when to call it, the topics of the catalog) is search_sources_description of texts.py
        found = [describe_source(repo, sid, source, site) for sid, source in repo.search(text)]
        note = (f"{len(found)} source(s). Read a table with query: select ... from <table>."
                if found else "No source of the catalog matches: look for an open dataset on the internet, then read it with query by its https URL. "
                "To build a dashboard on it, register it with add_source: it becomes a table of the catalog at once (its pull request "
                "is reviewed meanwhile), and the catalog grows this way.")
        return ToolResult(content=_text(json.dumps(found, ensure_ascii=False, default=str) + "\n" + note),
                          structured_content={"sources": found})

    @mcp.tool(title="Query data with DuckDB", annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True))
    def query(
        sql: Annotated[str, Field(description="One read-only DuckDB statement (SELECT, WITH, FROM, DESCRIBE, SUMMARIZE, PIVOT, VALUES, SHOW). Catalog tables by table name (owid_co2); a public file by its https URL: read_csv_auto('https://...'), read_parquet('https://...'), read_json_auto('https://...')")],
    ) -> ToolResult:
        """Runs one read-only DuckDB statement on the server, on the full files of the catalog tables (names from
        search_sources; live feeds are read again every few minutes) and on public https files (200 MB at most,
        downloaded by the server): for figures computed from the raw data, not copied from a web page. Returns the column names and at
        most 500 rows (flagged when truncated), 30 s at most. Start with DESCRIBE or a few rows, then aggregate. Use
        it to analyse and to check figures; a dashboard does not embed these rows, it queries the data itself."""
        try:
            result = engine.query(sql)
        except (Refused, FetchError) as error:
            return refused(f"query refused: {str(error)[:800]}")
        note = (f"{result['row_count']} row(s)" + (" (truncated: aggregate more or add a limit)" if result["truncated"] else "")
                + f", {result['elapsed_ms']} ms.")
        return ToolResult(content=_text(json.dumps(result, ensure_ascii=False, default=str) + "\n" + note), structured_content=result)

    @mcp.tool(title="How to write a dashboard of the gallery", annotations=read_only)
    def bi_components_reference() -> str:
        """Call once before writing a dashboard. Returns the reference to write it as a plain HTML page artifact with
        BI Components (not one of Claude's built-in data or dashboard artifact types, which cannot run BI Components
        nor be proposed to the gallery): tags and attributes, the rules of a gallery page (the same HTML runs in Claude and in the
        gallery), a page to start from, the capability the artifact declares, and the catalog tables with their
        columns."""
        return reference(repo, engine.capabilities())

    @mcp.tool(
        title="Publish a dashboard in the gallery (pull request)",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True),
    )
    def save_artifact(
        title: Annotated[str, Field(description="The title of the dashboard in the gallery (120 characters at most)")],
        description: Annotated[str, Field(description="Two or three sentences: what it shows, from which data (500 characters at most)")],
        html: Annotated[str, Field(description="The same HTML as the Claude artifact: a whole document, its script line, no source tag")],
        sources: Annotated[list[str], Field(description="The ids of the sources it reads (search_sources), those of new_sources included")] = [],  # noqa: B006
        new_sources: Annotated[list[dict[str, Any]], Field(description="Sources to add to the catalog, each the whole YAML of sources/<id>.yaml as an object with its id: id, title, description, publisher, homepage, original_url, format, cors, size, licence, licence_url, attribution, update_frequency, tags, columns [{name, type, description}], notes")] = [],  # noqa: B006
        artifact_id: Annotated[str | None, Field(description="The id of a dashboard of the gallery to update; or the id of a new one (lowercase, dashes). Default: from the title")] = None,
        tags: Annotated[list[str], Field(description="A few lowercase topics: energy, climate...")] = [],  # noqa: B006
        author_name: Annotated[str | None, Field(description="The name or pseudonym to credit on the page, as the person gave it when asked (public; 60 characters at most). Leave it out if they want none: never fill it from what you know of them")] = None,
        author_url: Annotated[str | None, Field(description="The https address the credited name links to (a GitHub, LinkedIn or personal page), as the person gave it; only with author_name")] = None,
    ) -> ToolResult:
        """Proposes a dashboard to the public gallery. Call only when the person asks or agrees, after telling them it
        will be public. Checks the page against the rules of the gallery (if refused, the answer says what to fix:
        fix it and call again), adds the <source-table> elements the gallery needs, and opens a pull request on
        GitHub labelled `artifact` (and `needs-mirror` when a new source cannot be read by browsers as it is). The CI
        then checks and renders the page, and an automated review (usually within a day) merges it or answers on
        the pull request; the maintainer can still intervene.
        Before calling, ask the person whether they want to be credited on the page: a name or pseudonym
        (author_name) and, if they like, an https address it links to (author_url), both public. Updating a gallery
        dashboard (artifact_id) keeps its credit unless new values are given, and opens a new pull request. Returns the pull request URL and the
        address the page will have once merged: give both to the person."""
        if writer is None or store is None:
            return refused("save_artifact is not configured on this server (no GitHub token): the page cannot be published from here. "
                           "Give the person the HTML, and the steps of README.md of github.com/" + settings.repository)
        try:
            return ToolResult(**_save(settings, repo, writer, store, fetcher, engine, pending_catalog, title=title, description=description, html=html,
                                      sources=sources, new_sources=new_sources, artifact_id=artifact_id, tags=tags,
                                      author_name=author_name, author_url=author_url))
        except ValueError as error:
            return refused(f"The dashboard was not published. Fix this and call save_artifact again:\n{error}")
        except GitHubError as error:
            log.warning("save_artifact: %s", error)
            return refused(f"GitHub refused the pull request: {error}")

    @mcp.tool(
        title="Add an open dataset to the catalog (usable at once)",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=True, openWorldHint=True),
    )
    def add_source(
        source: Annotated[dict[str, Any], Field(description="The whole YAML of sources/<id>.yaml as an object, with its id: id (lowercase, dashes), title, description, publisher, homepage, original_url (https, the file itself), format (csv, tsv, json, parquet, csv.gz), size, licence, licence_url, attribution, update_frequency, tags, columns [{name, type, description}] (the names as in the file), notes")],
    ) -> ToolResult:
        """Registers an open dataset found on the web as a table of the catalog, usable at once by query and by
        dashboards (run_queries), before any review: call it when no source of the catalog fits and the person wants a
        dashboard on a public file, after reading the file with query and the licence on the publisher's site (never
        invent a licence). The source is public: tell the person. Checks the YAML against the rules of the gallery,
        reads the file and its columns, then opens a pull request that adds it to the catalog (reviewed like a
        dashboard). The table stays pending until that pull request is merged (it then stays, under the same name),
        and is removed if it is closed or not merged within 30 days. A dashboard on it can be proposed with
        save_artifact, listing it in sources. Returns the table name and the pull request."""
        if writer is None:
            return refused("add_source is not configured on this server (no GitHub token): read the file with query by its URL.")
        try:
            return ToolResult(**_add_source(settings, repo, writer, fetcher, engine, pending_catalog, source))
        except (ValueError, Refused) as error:
            return refused(f"The source was not added. Fix this and call add_source again:\n{error}")
        except GitHubError as error:
            log.warning("add_source: %s", error)
            return refused(f"GitHub refused the pull request: {error}")

    return mcp


def _add_source(settings: Settings, repo: Repository, writer: GitHubWriter, fetcher: Fetcher, engine: Engine,
                pending: PendingCatalog, given: Any) -> dict:
    """Checks a source, reads its file, opens its pull request and registers it as pending. Raises ValueError."""
    if not isinstance(given, dict):
        raise ValueError("source is an object: the YAML of sources/<id>.yaml with its id.")
    source = dict(given)
    sid = str(source.pop("id", "") or "")
    if not ID_RE.match(sid) or len(sid) > 60:
        raise ValueError(f"id {sid!r}: lowercase words joined by dashes, 60 characters at most.")
    if sid in repo.deployed:
        raise ValueError(f"{sid} is already in the catalog (search_sources): use its table, {table_name(sid)}.")
    entries = pending.entries()
    if sid in entries:
        entry = entries[sid]
        if entry.source.get("original_url") == source.get("original_url"):
            return _pending_answer(entry, again=True)
        raise ValueError(f"{sid} is already a pending source, for {entry.source.get('original_url')}: choose another id.")
    if len(entries) >= MAX_PENDING:
        raise ValueError("Too many sources are pending review now: try again in a day, or read the file with query.")
    for key in ("mirror", "mirror_sql", "mirror_refreshed"):
        if key in source:
            raise ValueError(f"{key} is written by a maintainer, not by add_source.")
    unknown = set(source) - set(SOURCE_FIELDS)
    if unknown:
        raise ValueError(f"unknown field(s) {', '.join(sorted(unknown))}.")
    reason = _browser_readable(settings, fetcher, source)
    source["cors"] = reason is None or not reason.startswith("no CORS")
    errors = [e for e in check_source(sid, source) if not any(m in e for m in MIRROR_ERRORS)]
    if errors:
        raise ValueError("\n".join(errors))
    # The file, read as its format says, and the columns it declares
    found = engine.probe(sid, source)
    declared = [str(c.get("name")) for c in source.get("columns") or [] if isinstance(c, dict)]
    missing = [name for name in declared if name not in found]
    if missing:
        raise ValueError(f"columns not in the file: {', '.join(missing)}. The file has: {', '.join(found[:80])}.")

    files = {f"sources/{sid}.yaml": gallery.source_yaml(source)}
    digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()[:7]
    branch = f"artifact/source-{sid}-{digest}"
    title = str(source.get("title") or sid)
    pr = writer.find_pull_request(branch)
    if pr is None:
        if writer.branch_sha(branch) is None:
            writer.create_branch_with_files(branch, settings.base_branch, files,
                                            f"Add the source {sid}: {title}\n\nOpened by add_source of the MCP server.")
        pr = writer.open_pull_request(branch, settings.base_branch,
                                      f"Add source: {title}" + (" [needs mirror]" if reason else ""),
                                      _source_pr_body(settings, sid, source, reason),
                                      ["artifact", "source", *([NEEDS_MIRROR] if reason else [])])
    entry = new_entry(sid, {**source}, pr, reason)
    if not pending.add(entry):  # registered meanwhile by another call: the one stored is the one used
        entry = pending.entries().get(sid, entry)
    return _pending_answer(entry)


def _pending_answer(entry: Any, again: bool = False) -> dict:
    table = table_name(entry.id)
    text = ((f"{entry.id} was already registered. " if again else "")
            + f"Source added: table {table}, usable now by query and by dashboards (run_queries). Pull request: {entry.pr_url}: "
            f"an automated review checks it, usually within a day; the table stays pending until it is merged (then it stays, "
            f"under the same name), and is removed if the pull request is closed or not merged by {entry.expires.date().isoformat()}. "
            f"To propose a dashboard on it, call save_artifact with \"{entry.id}\" in sources.")
    return {"content": _text(text), "structured_content": {
        "id": entry.id, "table": table, "status": "pending", "pull_request": entry.pr_url, "expires": entry.expires.date().isoformat(),
        "needs_mirror": entry.needs_mirror}}


def _source_pr_body(settings: Settings, sid: str, source: dict, reason: str | None) -> str:
    lines = [
        f"**{source.get('title')}** ({source.get('publisher')})", "", str(source.get("description") or ""), "",
        f"- Id and table: `{sid}`, `{table_name(sid)}`",
        f"- Original: {source.get('original_url')} ({source.get('format')})",
        f"- Licence: {source.get('licence')}, {source.get('licence_url')}",
        f"- Attribution: {source.get('attribution')}", "",
        f"Files: `sources/{sid}.yaml`", "",
    ]
    if reason:
        lines += ["### Needs a mirror", "", f"- `{sid}`: {reason}. The review adds `data/{sid}.parquet` with `mirror_sql` "
                  "(scripts/refresh_mirrors.py) before merging, when the licence and the size allow it.", ""]
    lines += [
        f"Opened by `add_source` of the MCP server of the gallery ({settings.public_url}), from a conversation with Claude. "
        "The source is usable now by the tools of the connector (pending); it joins the catalog once this pull request is "
        "merged. An automated review checks it (licence, size, readability), usually within a day: it merges it, or "
        "answers here with what to change. A dashboard pull request that adds the same source is reviewed with it.",
    ]
    return "\n".join(lines)


def _save(settings: Settings, repo: Repository, writer: GitHubWriter, store: ArtifactStore, fetcher: Fetcher, engine: Engine,
          pending: PendingCatalog | None = None, *, title: str,
          description: str, html: str, sources: list[str], new_sources: list[dict], artifact_id: str | None,
          tags: list[str], author_name: str | None = None, author_url: str | None = None) -> dict:
    """The files of the pull request, checked, then the pull request. Raises ValueError with what to fix."""
    title = (title or "").strip()
    description = " ".join((description or "").split())
    if not title or not description:
        raise ValueError("title and description are required.")
    if not isinstance(html, str) or not html.strip() or len(html) > MAX_HTML:
        raise ValueError(f"html is the whole page, of at most {MAX_HTML} characters.")
    problems = gallery.source_problems(html)
    if problems:
        raise ValueError("\n".join(problems))
    lang = gallery.page_lang(html)
    tags = [t for t in (tags or []) if isinstance(t, str) and re.fullmatch(r"[a-z0-9-]{1,30}", t)][:8]

    # New sources: their YAML, checked as the CI checks it; and whether browsers can read them as they are
    added: dict[str, dict] = {}
    needs_mirror: dict[str, str] = {}
    for given in new_sources or []:
        if not isinstance(given, dict):
            raise ValueError("Each item of new_sources is an object: the YAML of sources/<id>.yaml with its id.")
        source = dict(given)
        sid = str(source.pop("id", "") or "")
        if not ID_RE.match(sid):
            raise ValueError(f"new_sources: id {sid!r} must be lowercase words joined by dashes.")
        if sid in repo.sources:
            what = "a pending source (add_source)" if repo.is_pending(sid) else "in the catalog"
            raise ValueError(f"new_sources: {sid} is already {what}: list it in sources instead.")
        for key in ("mirror", "mirror_sql", "mirror_refreshed"):
            if key in source:
                raise ValueError(f"new_sources: {sid}: {key} is written by a maintainer, not by save_artifact.")
        unknown = set(source) - set(SOURCE_FIELDS)
        if unknown:
            raise ValueError(f"new_sources: {sid}: unknown field(s) {', '.join(sorted(unknown))}.")
        reason = _browser_readable(settings, fetcher, source)
        source["cors"] = reason is None or not reason.startswith("no CORS")
        if reason:
            needs_mirror[sid] = reason
        errors = [e for e in check_source(sid, source) if not any(m in e for m in MIRROR_ERRORS)]
        if errors:
            raise ValueError("\n".join(errors))
        added[sid] = source
    every = {**repo.sources, **added}

    # The sources it reads: those listed, and the tables its components and views name
    named = gallery.tables_used(html)
    view_sql = " ".join(re.findall(r"<source-view\b[^>]*>(.*?)</source-view>", html, re.S | re.I))
    words = set(re.findall(r"[A-Za-z_][\w]*", view_sql))
    tables = {table_name(sid): sid for sid in every}
    sids = list(dict.fromkeys([*(sources or []), *(tables[t] for t in sorted((named | words) & set(tables)))]))
    for sid in sids:
        if sid not in every:
            raise ValueError(f"sources: {sid} is not in the catalog (search_sources) nor in new_sources.")
    if not sids:
        raise ValueError('The page reads no table of the catalog: table="<table>" on its components, or a <source-view> on them.')
    for sid in added:
        if sid not in sids:
            raise ValueError(f"new_sources: {sid} is not read by the page.")
    # The pending sources it reads (add_source): their YAML goes in this pull request too, so that it stands alone (the
    # review merges it with the source, and closes the pull request of the source alone)
    also: dict[str, str] = {}
    entries = pending.entries() if pending is not None else {}
    for sid in sids:
        if sid not in added and repo.is_pending(sid) and sid in entries:
            added[sid] = dict(entries[sid].source)
            also[sid] = entries[sid].pr_url
            if entries[sid].needs_mirror:
                needs_mirror[sid] = entries[sid].needs_mirror

    # The id, and whether it updates a page of the gallery
    aid = (artifact_id or gallery.slug(title)).strip()
    if not ID_RE.match(aid) or len(aid) > 60:
        raise ValueError(f"artifact_id {aid!r}: lowercase words joined by dashes, 60 characters at most.")
    existing = writer.read_file(f"artifacts/{aid}/meta.yaml", settings.base_branch)
    if existing is not None and not artifact_id:
        raise ValueError(f"The gallery already has a dashboard {aid}: give artifact_id=\"{aid}\" to update it, or another artifact_id for a new one.")
    created, author = None, None
    if existing is not None:
        import yaml
        before = yaml.safe_load(existing) or {}
        created = before.get("created")
        author = before.get("author") if isinstance(before.get("author"), dict) else None
    name, link = " ".join(str(author_name or "").split()), str(author_url or "").strip()
    if link and not name:
        raise ValueError("author_url goes with author_name: the name or pseudonym the link is shown on.")
    if name:  # the credit the person gave; an update without one keeps the page's
        author = {"name": name, **({"url": link} if link else {})}
        problems = author_problems(author, "author")
        if problems:
            raise ValueError("\n".join(problems))
    meta = gallery.make_meta(aid, title, description, lang or "", sids, tags,
                             created if isinstance(created, dt.date) else None, author)

    page = gallery.gallery_fragment(html, every, sids)
    errors = check_artifact(aid, meta, page, every)
    # The queries of the page as the server will answer them in Claude: the same checks as BI Components
    checked = Artifact(html=html).validate(setup="sandbox", capabilities=engine.capabilities(added))
    errors += [f"line {e.get('line')}: {e['message']}" if e.get("line") else e["message"] for e in checked["errors"]]
    if errors:
        raise ValueError("\n".join(errors))

    files = {f"artifacts/{aid}/dashboard.html": page, f"artifacts/{aid}/meta.yaml": gallery.meta_yaml(meta)}
    for sid, source in added.items():
        files[f"sources/{sid}.yaml"] = gallery.source_yaml(source)
    digest = hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()[:7]
    branch = f"artifact/{aid}-{digest}"
    verb = "Update" if existing is not None else "Add"
    # A new version of the artifact (its content in the database: a draft), then proposed for review: the pull request
    # (labelled artifact, and needs-mirror when a new source needs one). The same content gives the same pull request.
    _, n = store.save_version(aid, {
        "id": aid, "title": title, "files": files, "branch": branch,
        "commit_message": f"{verb} the dashboard {aid}: {title}\n\nOpened by save_artifact of the MCP server.",
        "pr_title": f"{verb} dashboard: {title}" + (" [needs mirror]" if needs_mirror else ""),
        "pr_body": _pr_body(settings, aid, meta, every, added, needs_mirror, files, also),
        "labels": ["artifact", *([NEEDS_MIRROR] if needs_mirror else [])],
    })
    if getattr(store, "last_error", None):
        log.warning("save_artifact: the database is not available, version kept in memory: %s", store.last_error)
    pr = store.promote(aid, n)
    url = f"{settings.site_origin}/artifacts/{aid}/"
    summary = (f"Pull request opened: {pr['html_url']}. An automated review checks it, usually within a day: once merged, the dashboard will be at {url}; otherwise the review answers on the pull request."
               + (f" It needs a mirror first: {'; '.join(f'{k}: {v}' for k, v in needs_mirror.items())}." if needs_mirror else ""))
    return {"content": _text(summary), "structured_content": {
        "pull_request": pr["html_url"], "number": pr.get("number"), "branch": branch, "artifact_id": aid,
        "gallery_url": url, "update": existing is not None, "needs_mirror": needs_mirror, "files": sorted(files),
        "version": n}}


def _browser_readable(settings: Settings, fetcher: Fetcher, source: dict) -> str | None:
    """Why browsers cannot read the original as it is (a mirror is then needed), or None."""
    if source.get("format") == "csv.gz":
        return "csv.gz cannot be read by BI Components in the browser"
    url = source.get("original_url")
    if not isinstance(url, str):
        return None  # check_source says it is missing
    try:
        headers = fetcher.head(url, origin=settings.site_origin)
    except FetchError as error:
        raise ValueError(f"new_sources: {url[:120]}: {error}") from None
    allowed = headers.get("access-control-allow-origin", "")
    if allowed not in ("*", settings.site_origin):
        return "no CORS header for the gallery: browsers cannot read the original"
    size = headers.get("content-length")
    if size and size.isdigit() and int(size) > settings.light_source_bytes:
        return f"the original is {int(size) / 1e6:.0f} MB: too heavy for each visit"
    return None


def _pr_body(settings: Settings, aid: str, meta: dict, every: dict, added: dict, needs_mirror: dict, files: dict,
             also: dict[str, str] | None = None) -> str:
    also = also or {}
    lines = [
        f"**{meta['title']}**", "", meta["description"], "",
        f"- Page, once merged: {settings.site_origin}/artifacts/{aid}/",
        f"- Language: {meta['lang']}; BI Components {BI_COMPONENTS_VERSION}",
        "- Sources:",
        *(f"  - `{sid}`{' (new, also proposed alone in ' + also[sid] + ')' if sid in also else ' (new)' if sid in added else ''}: {every[sid].get('title')} ({every[sid].get('publisher')}), "
          f"{every[sid].get('licence')}, {every[sid].get('original_url')}" for sid in meta["sources"]),
        "", "Files: " + ", ".join(f"`{f}`" for f in sorted(files)), "",
    ]
    if needs_mirror:
        lines += ["### Needs a mirror", "",
                  *(f"- `{sid}`: {reason}. The review adds `data/{sid}.parquet` with `mirror_sql` (scripts/refresh_mirrors.py) before merging, when the licence and the size allow it." for sid, reason in needs_mirror.items()), ""]
    lines += [
        "### Review", "",
        "- [ ] The figures are right, and the title says what the data show",
        "- [ ] Licences and attribution respected (no individual records, addresses or parcels)",
        "- [ ] `ci` green: rules of the gallery, rendering in Chromium, thumbnail (download it from the run and commit it, or let the deploy capture it)",
        "",
        f"Opened by `save_artifact` of the MCP server of the gallery ({settings.public_url}), from a conversation with Claude. "
        "An automated review checks this pull request (security, rendering, relevance and figures, data size), usually "
        "within a day: it merges it, or answers here with what to change. The maintainer can still intervene.",
    ]
    return "\n".join(lines)


def create_store(settings: Settings, writer: GitHubWriter | None) -> CompositeStore:
    """The ArtifactStore of the server: Firestore when ODA_FIRESTORE_DATABASE is set (Cloud Run), else memory."""
    records: Any = MemoryRecords()
    if settings.firestore_database:
        from .firestore import FirestoreRecords, metadata_project
        project = settings.gcp_project or metadata_project()
        if project:
            records = FirestoreRecords(project, settings.firestore_database)
        else:
            log.warning("ODA_FIRESTORE_DATABASE is set but the project is unknown: the store stays in memory")
    publisher = GitHubPublisher(writer, settings.base_branch) if writer is not None else None
    return CompositeStore(records, publisher, report_threshold=settings.report_threshold)


def create_pending(settings: Settings) -> PendingStore:
    """Where the pending sources of add_source are kept: Firestore when ODA_FIRESTORE_DATABASE is set (Cloud Run: every
    instance sees them), else memory."""
    if settings.firestore_database:
        from .firestore import FirestorePending, metadata_project
        project = settings.gcp_project or metadata_project()
        if project:
            return FirestorePending(project, settings.firestore_database)
        log.warning("ODA_FIRESTORE_DATABASE is set but the project is unknown: the pending sources stay in memory")
    return MemoryPending()


def create_app(settings: Settings | None = None, **kwargs: Any) -> Starlette:
    if settings is None:
        settings = server_settings()
    writer = kwargs.pop("writer", None)
    if writer is None and settings.github_token:
        writer = GitHubWriter.from_token(settings.github_token, settings.repository)
    store = kwargs.pop("store", None) or create_store(settings, writer)
    verifier = kwargs.pop("verifier", api.siteverify)
    repo = kwargs.pop("repo", None) or Repository()
    published = frozenset(repo.artifacts)
    # The votes and reports need the Turnstile secret key and a database (a memory store would lose them at each
    # restart and differ between instances); the tests turn them on with the memory store
    in_memory = kwargs.pop("community_in_memory", False)
    community = bool(settings.turnstile_secret) and (in_memory or not isinstance(getattr(store, "records", None), MemoryRecords))
    pending = kwargs.pop("pending", None) or create_pending(settings)
    mcp = create_server(settings, repo=repo, writer=writer, store=store if writer is not None else None, pending=pending, **kwargs)
    mcp_app = mcp.http_app(path=settings.mcp_path, stateless_http=True, json_response=True)

    async def health(_: Request) -> JSONResponse:
        return JSONResponse({"ok": True, "bi_components": BI_COMPONENTS_VERSION, "save_artifact": writer is not None,
                             "community": community}, headers={"Cache-Control": "no-store"})

    health_paths = ["/healthz", f"{settings.mcp_path}/health"]
    return Starlette(
        routes=[*(Route(path, health) for path in health_paths),
                *api.routes(settings, store if community else None, lambda: published, verifier=verifier),
                Mount("/", app=mcp_app)],
        lifespan=mcp_app.lifespan,
        # Only the Worker of opendata.unytics.io, when ORIGIN_AUTH is set (origin.py); the health checks stay open.
        # Then one log line when each MCP request starts and ends (requestlog.py): method, tool, status, duration.
        middleware=[Middleware(OriginAuth, secret=settings.origin_auth, open_paths=health_paths),
                    Middleware(RequestLog, path=settings.mcp_path)],
    )


@functools.cache
def server_settings() -> Settings:
    """The settings of the server itself, read once from the environment: its secrets then leave the environment and
    its memory is capped (hardening.py). Read once, because the environment no longer holds the secrets afterwards:
    uvicorn reads `app` more than once."""
    settings = from_env()
    forget_secrets()
    limit_memory(settings.process_memory)
    return settings


@functools.cache
def _app() -> Starlette:
    logging.basicConfig(level=logging.INFO)
    return create_app()


def __getattr__(name: str) -> Any:  # `uvicorn oda_mcp.server:app` builds the app from the environment, once
    if name == "app":
        return _app()
    raise AttributeError(name)


__all__ = ["create_app", "create_server", "CONNECTOR"]
