"""DuckDB on the server: `query` for the model, `run_queries` (of `bi_components.mcp`, through DashboardEngine) for the
dashboards of Claude artifacts.

Every query runs in a DuckDB of its own, in memory, that can read nothing but the local files it is given:

    SET allowed_paths = [the files of the tables the query reads];
    SET enable_external_access = false;      -- no other file, no URL, no ATTACH, COPY TO or INSTALL
    SET lock_configuration = true;           -- and the SQL cannot change that

with a memory limit, a few threads, no spilling to disk, no extension loaded or installed on the fly (parquet,
json and icu are built in), and a timeout that interrupts it. The files are the mirrors of the repository
(data/), the originals of the other sources downloaded and converted to Parquet once in a while (fetch.py: https
only, public addresses only, 200 MB at most), and, for `query`, the https URLs written in its SQL, downloaded the
same way: DuckDB itself never reaches the network.
"""

from __future__ import annotations

import datetime
import json
import math
import re
import secrets
import threading
import time
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
import sqlglot
from bi_components import Engine as BIEngine
from bi_components import QueryError, Rights
from bi_components.answer import columns_for
from bi_components.contract import build_capabilities
from bi_components.mcp import ToolLimits
from bi_components.spec import sanitize_spec
from bi_components.sql import compile_sql
from bi_components.views import ViewRegistry
from sqlglot.tokens import TokenType

from .config import Settings
from .fetch import Fetcher, FetchError
from .repo import Repository, table_name

# The answers of run_queries (bi_components.mcp): rows, bytes of an answer and of a batch, queries of a batch. The
# rows and the time of `query` are in Settings (max_query_rows, query_timeout_s: 500 rows, 30 s)
LIMITS = ToolLimits(max_rows=2000, max_bytes=256 * 1024, max_batch_bytes=1024 * 1024, max_queries=100)
MAX_QUERIES = LIMITS.max_queries
MAX_SQL = 20_000
READERS = {
    "parquet": "read_parquet('{path}')",
    "csv": "read_csv_auto('{path}')",
    "csv.gz": "read_csv_auto('{path}')",
    "tsv": "read_csv_auto('{path}', delim = '\t')",
    "json": "read_json_auto('{path}')",
}
FIRST_WORDS = {"select", "with", "from", "describe", "summarize", "pivot", "unpivot", "values", "table", "show", "("}


class Refused(QueryError):
    """A query refused: its message is for the model or the page (a QueryError: BI Components shows its message, and
    answers any other exception "Query failed")."""


def plain(value: Any) -> Any:
    """A value JSON can hold, as the components read it: dates as ISO text, Decimal as a number, a number that is not
    finite (inf, nan) as None, as BI Components writes the rows of its answers."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, Decimal):
        value = float(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime.timedelta):
        return value.total_seconds()
    return str(value)


class Engine:
    def __init__(self, settings: Settings, repo: Repository, fetcher: Fetcher) -> None:
        self.settings = settings
        self.repo = repo
        self.fetcher = fetcher
        self.tables_dir = Path(settings.cache_dir) / "tables"
        self.tables_dir.mkdir(parents=True, exist_ok=True)
        self._columns: dict[str, list[str]] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        self._secret = secrets.token_bytes(32)

    # --- the files of the tables -------------------------------------------------------------------------------

    def table_file(self, sid: str, source: dict | None = None) -> Path:
        """A Parquet file of the source: its mirror, or its original downloaded and converted (kept cache_ttl_s).
        `source`: a source that is not in the catalog (add_source reads it before registering it)."""
        mirror = self.repo.mirror_path(sid) if source is None else None
        if mirror:
            return mirror
        source = source if source is not None else self.repo.sources[sid]
        target = self.tables_dir / f"{sid}.parquet"
        with self._guard:
            lock = self._locks.setdefault(sid, threading.Lock())
        with lock:
            if target.exists() and time.time() - target.stat().st_mtime < self.settings.cache_ttl_s:
                return target
            try:
                fetched = self.fetcher.fetch(source["original_url"], source.get("format"))
            except FetchError as error:
                if target.exists():  # the source is down: the last copy, rather than nothing
                    return target
                raise Refused(f"The source {sid} cannot be read now: {error}") from None
            reader = READERS.get(source.get("format", ""), READERS["csv"]).format(path=fetched.path)
            partial = target.with_suffix(".part")
            con = self._connection([fetched.path, partial])
            try:
                con.execute(f"copy (select * from {reader}) to '{partial}' (format parquet)")
            except duckdb.Error as error:
                raise Refused(f"The source {sid} cannot be read as {source.get('format')}: {self._clean(error)}") from None
            finally:
                con.close()
            partial.replace(target)
            self._columns.pop(sid, None)
            return target

    def probe(self, sid: str, source: dict) -> list[str]:
        """The columns of a source that is not in the catalog, read from its original (add_source): raises Refused
        when it cannot be read as its format says."""
        with self._guard:
            self._columns.pop(sid, None)
        target = self.tables_dir / f"{sid}.parquet"
        target.unlink(missing_ok=True)  # read it again: another source of this id may have been read before
        path = self.table_file(sid, source)
        con = self._connection([path])
        try:
            return [row[0] for row in con.execute(f"describe select * from read_parquet('{path}')").fetchall()]
        finally:
            con.close()

    def columns(self, sid: str) -> list[str]:
        """The columns of the table of a source, as DuckDB reads them."""
        if sid not in self._columns:
            path = self.table_file(sid)
            con = self._connection([path])
            try:
                self._columns[sid] = [row[0] for row in con.execute(f"describe select * from read_parquet('{path}')").fetchall()]
            finally:
                con.close()
        return self._columns[sid]

    # --- the sandbox ---------------------------------------------------------------------------------------------

    def _connection(self, paths: list[Path]) -> duckdb.DuckDBPyConnection:
        """A DuckDB in memory that can read these files, and nothing else."""
        con = duckdb.connect(":memory:", config={
            "threads": self.settings.duckdb_threads,
            "memory_limit": self.settings.duckdb_memory,
            "autoinstall_known_extensions": False,
            "autoload_known_extensions": False,
            "temp_directory": "",
        })
        allowed = ", ".join(f"'{p}'" for p in paths)
        con.execute(f"set allowed_paths = [{allowed}]")
        con.execute("set enable_external_access = false")
        con.execute("set TimeZone = 'UTC'")
        con.execute("set lock_configuration = true")
        return con

    def sandbox(self, sids: list[str], extra: list[Path] = ()) -> duckdb.DuckDBPyConnection:
        """A connection with one view per source, named by its table (owid_co2) and by its id ("owid-co2")."""
        files = {sid: self.table_file(sid) for sid in sids}
        con = self._connection([*files.values(), *extra])
        for sid, path in files.items():
            con.execute(f"create view {table_name(sid)} as select * from read_parquet('{path}')")
            if table_name(sid) != sid:
                con.execute(f'create view "{sid}" as select * from {table_name(sid)}')
        return con

    def _run(self, con: duckdb.DuckDBPyConnection, sql: str, max_rows: int) -> tuple[list[str], list[tuple], bool]:
        """Runs one statement, interrupted after query_timeout_s: (columns, rows, truncated)."""
        timer = threading.Timer(self.settings.query_timeout_s, con.interrupt)
        timer.start()
        try:
            cursor = con.execute(sql)
            if cursor.description is None:
                return [], [], False
            names = [column[0] for column in cursor.description]
            rows = cursor.fetchmany(max_rows + 1)
        except duckdb.InterruptException:
            raise Refused(f"The query took more than {self.settings.query_timeout_s} s: aggregate more, or read less.") from None
        except duckdb.Error as error:
            raise Refused(self._clean(error)) from None
        finally:
            timer.cancel()
        return names, rows[:max_rows], len(rows) > max_rows

    def _clean(self, error: Exception) -> str:
        """The message of DuckDB without the paths of the server."""
        message = " ".join(str(error).split())
        for folder in (str(self.settings.cache_dir), str(self.repo.root), str(Path.home())):
            if len(folder) > 1:
                message = message.replace(folder, "")
        return message[:600]

    # --- query: SQL of the model ---------------------------------------------------------------------------------

    def query(self, sql: str) -> dict[str, Any]:
        if not isinstance(sql, str) or not sql.strip():
            raise Refused("Give one SQL query (DuckDB).")
        if len(sql) > MAX_SQL:
            raise Refused(f"The query is longer than {MAX_SQL} characters.")
        try:
            tokens = sqlglot.Dialect.get_or_raise("duckdb").tokenize(sql)
        except sqlglot.errors.TokenError as error:
            raise Refused(f"The query cannot be read: {error}") from None
        if not tokens:
            raise Refused("Give one SQL query (DuckDB).")
        semicolons = [i for i, token in enumerate(tokens) if token.token_type == TokenType.SEMICOLON]
        if any(i != len(tokens) - 1 for i in semicolons):
            raise Refused("One statement only.")
        if tokens[0].text.lower() not in FIRST_WORDS:
            raise Refused("query reads data only: SELECT, WITH, FROM, DESCRIBE, SUMMARIZE, PIVOT, VALUES or SHOW.")

        # The tables of the catalog it names, and the URLs it reads
        names = {**{table: sid for table, sid in self.repo.tables.items()}, **{sid: sid for sid in self.repo.sources}}
        sids = sorted({names[t.text.lower()] for t in tokens
                       if t.token_type in (TokenType.VAR, TokenType.IDENTIFIER) and t.text.lower() in names})
        replacements: list[tuple[int, int, str]] = []
        downloads: list[Path] = []
        urls: list[str] = []
        for token in tokens:
            if token.token_type != TokenType.STRING:
                continue
            value = token.text
            if re.match(r"^[a-z][a-z0-9+.-]*://", value, re.I):
                try:
                    fetched = self.fetcher.fetch(value)
                except FetchError as error:
                    raise Refused(str(error)) from None
                downloads.append(fetched.path)
                urls.append(value)
                replacements.append((token.start, token.end, f"'{fetched.path}'"))
        for start, end, text in sorted(replacements, reverse=True):
            sql = sql[:start] + text + sql[end + 1:]

        started = time.perf_counter()
        con = self.sandbox(sids, downloads)
        try:
            columns, rows, truncated = self._run(con, sql, self.settings.max_query_rows)
        finally:
            con.close()
        result = {
            "columns": columns,
            "rows": [[plain(value) for value in row] for row in rows],
            "row_count": len(rows),
            "truncated": truncated,
            "tables": [table_name(sid) for sid in sids],
            "urls": urls,
            "elapsed_ms": round((time.perf_counter() - started) * 1000),
        }
        while len(json.dumps(result, ensure_ascii=False, default=str)) > self.settings.max_query_chars and result["rows"]:
            result["rows"] = result["rows"][: len(result["rows"]) // 2]
            result["row_count"] = len(result["rows"])
            result["truncated"] = True
        return result

    # --- run_queries: the queries of a dashboard ---------------------------------------------------------------

    def capabilities(self, more: dict[str, dict] | None = None) -> dict[str, Any]:
        """What the server answers to {"mode": "capabilities"}; `more`: sources not in the catalog yet."""
        every = {**self.repo.sources, **(more or {})}
        tables = {table_name(sid): [c["name"] for c in source.get("columns") or []] for sid, source in every.items()}
        return build_capabilities(modes=["table"], dialect="duckdb", tables=tables, views={"dialect": "duckdb", "tables": tables, "max_views": 8})

    def _tables_of(self, spec: Any) -> set[str]:
        """The sources a query of a component reads: its table, or the tables of the SQL of its view."""
        if not isinstance(spec, dict) or spec.get("mode") != "table":
            return set()
        found = set()
        if spec.get("table") in self.repo.tables:
            found.add(self.repo.tables[spec["table"]])
        view = spec.get("view")
        if isinstance(view, dict) and isinstance(view.get("sql"), str):
            try:
                tree = sqlglot.parse_one(view["sql"], read="duckdb")
                found |= {self.repo.tables[t.name] for t in tree.find_all(sqlglot.exp.Table) if t.name in self.repo.tables}
            except sqlglot.errors.SqlglotError:
                pass  # the ViewRegistry says what is wrong with it
        return found

    def run_queries(self, queries: Any) -> dict[str, dict]:
        """`{id: QuerySpec}` -> `{id: {contract, columns, rows, meta} | {contract, error}}`: the batch as run_queries of
        `bi_components.mcp` answers it (`Engine.answer` of DashboardEngine with `LIMITS`: answer contract 2, a query of
        another contract or of none refused), for the tests and the local tools."""
        try:
            return DashboardEngine(self).answer(queries, rights=None, limits=LIMITS)["answers"]
        except ValueError as error:
            raise Refused(str(error)) from None

    def answer(self, spec: Any) -> dict:
        """One query of a dashboard (contract 2) -> `{contract, columns, rows, meta}`; raises Refused (a QueryError) to
        refuse it. Table-mode queries only: on a table of the catalog, or on a <source-view> of the page (its SQL comes
        with the query, checked at each run by the ViewRegistry of BI Components: one SELECT on tables of the catalog).
        Each query runs in a DuckDB of its own, with the tables it reads only, interrupted after query_timeout_s."""
        if isinstance(spec, dict) and spec.get("mode") == "capabilities":
            return {"capabilities": self.capabilities()}
        if not isinstance(spec, dict) or spec.get("mode") != "table":
            raise Refused('This server answers table-mode queries only: table="<table of the catalog>" or a <source-view>.')
        sids = sorted(self._tables_of(spec))
        con = self.sandbox(sids)  # table_file raises Refused when a source cannot be read now
        timer = threading.Timer(self.settings.query_timeout_s, con.interrupt)
        timer.start()
        try:
            if "view" in spec:
                tables = {table: (self.columns(sid) if sid in sids else [c["name"] for c in self.repo.sources[sid].get("columns") or []])
                          for table, sid in self.repo.tables.items()}
                registry = ViewRegistry.for_duckdb(con, tables, secret=self._secret)
                return registry.engine(_NoNamedMeasures(), con, max_limit=LIMITS.max_rows + 1).query(spec, rights=None)
            return self._table_query(con, spec, set(sids))
        except duckdb.InterruptException:
            raise Refused(f"The query took more than {self.settings.query_timeout_s} s.") from None
        except duckdb.Error as error:
            raise Refused(self._clean(error)) from None
        finally:
            timer.cancel()
            con.close()

    def _table_query(self, con: duckdb.DuckDBPyConnection, payload: dict, loaded: set[str]) -> dict:
        spec = sanitize_spec(payload, max_limit=LIMITS.max_rows + 1)
        table = spec["table"]
        sid = self.repo.tables.get(table)
        if sid is None or sid not in loaded:
            known = ", ".join(sorted(self.repo.tables))
            raise QueryError(f"Unknown table: {table}. The tables of the catalog: {known} (search_sources describes them).")
        sql = compile_sql(spec, tables={table: self.columns(sid)}, check="ast")
        cursor = con.execute(sql)
        names = [column[0] for column in cursor.description]
        rows = [dict(zip(names, (plain(value) for value in row))) for row in cursor.fetchmany(LIMITS.max_rows + 1)]
        # Contract 2: the columns of the rows, read from the query as compile_sql read it (the periods in `date`,
        # `bin_width` when bins were cut); a table-mode query has no comparison, so no variation column. A query of no
        # measure nor dimension selects every column of the table.
        columns = columns_for(spec) or [{"name": name} for name in names]
        return {"contract": spec["contract"], "columns": columns, "rows": rows, "meta": {"certified": False, "table": table}}


class DashboardEngine(BIEngine):
    """The engine run_queries of `bi_components.mcp` answers with (an `Engine` of BI Components): `query(spec, *,
    rights)` and `capabilities()`, on the DuckDB of the catalog (`Engine.answer`). Every query reads open data: the
    server gives no rights (`Caller(rights=None)`), and any right given is refused, never ignored."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def capabilities(self) -> dict[str, Any]:
        return self.engine.capabilities()

    def query(self, spec: Any, *, rights: Rights, options: dict | None = None) -> dict:
        if rights:
            raise QueryError("Access denied: the tables of the catalog are open data, read without rights.")
        return self.engine.answer(spec)


class _NoNamedMeasures(BIEngine):
    """The engine of named measures the views engine falls back to: this server has none."""

    def capabilities(self) -> dict[str, Any]:
        return build_capabilities(modes=[])

    def query(self, spec: Any, *, rights: Rights, options: dict | None = None) -> dict:
        raise QueryError('This server has no named measures: write table="<table of the catalog>" and SQL expressions, as measure="sum(co2)".')
