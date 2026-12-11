"""DuckDB on the server: `query` for the model, `run_queries` for the dashboards of Claude artifacts.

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

import json
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any

import duckdb
import sqlglot
from bi_components import QueryError, answer_batch, capabilities, compile_sql, validate_spec
from bi_components.batch import plain
from bi_components.contract import is_capabilities_query
from bi_components.views import ViewRegistry, duckdb_describe, views_engine
from sqlglot.tokens import TokenType

from .config import Settings
from .fetch import Fetcher, FetchError
from .repo import Repository, table_name

# The answers of run_queries: as the example server of BI Components (docs/examples/server/tools.py)
MAX_ROWS = 2000
MAX_ANSWER_BYTES = 256 * 1024
MAX_BATCH_BYTES = 1024 * 1024
MAX_QUERIES = 100
MAX_SQL = 20_000
READERS = {
    "parquet": "read_parquet('{path}')",
    "csv": "read_csv_auto('{path}')",
    "csv.gz": "read_csv_auto('{path}')",
    "tsv": "read_csv_auto('{path}', delim = '\t')",
    "json": "read_json_auto('{path}')",
}
FIRST_WORDS = {"select", "with", "from", "describe", "summarize", "pivot", "unpivot", "values", "table", "show", "("}


class Refused(ValueError):
    """A query refused: its message is for the model or the page."""


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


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

    def table_file(self, sid: str) -> Path:
        """A Parquet file of the source: its mirror, or its original downloaded and converted (kept cache_ttl_s)."""
        mirror = self.repo.mirror_path(sid)
        if mirror:
            return mirror
        source = self.repo.sources[sid]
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
        for folder in (str(self.settings.cache_dir), str(self.repo.root)):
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
        return capabilities(modes=["table"], dialect="duckdb", tables=tables, views={"dialect": "duckdb", "tables": tables, "max_views": 8})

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
                pass  # check_view says what is wrong with it
        return found

    def run_queries(self, queries: Any) -> dict[str, dict]:
        """`{id: QuerySpec}` -> `{id: {rows, meta} | {error}}`, as <source-api> and the Claude connector of BI
        Components expect. Table-mode queries only: on a table of the catalog, or on a <source-view> of the page
        (its SQL comes with the query, checked at each run by check_view: one SELECT on tables of the catalog)."""
        if not isinstance(queries, dict) or len(queries) > MAX_QUERIES:
            raise Refused(f"queries is an object of at most {MAX_QUERIES} queries: {{id: query}}.")
        needed: set[str] = set()
        for spec in queries.values():
            needed |= self._tables_of(spec)
        loaded: dict[str, str] = {}
        failures: dict[str, str] = {}
        for sid in sorted(needed):
            try:
                self.table_file(sid)
                loaded[sid] = sid
            except Refused as error:
                failures[sid] = str(error)
        con = self.sandbox(sorted(loaded))
        registry_tables = {table: (self.columns(sid) if sid in loaded else [c["name"] for c in self.repo.sources[sid].get("columns") or []])
                           for table, sid in self.repo.tables.items()}
        registry = ViewRegistry(registry_tables, secret=self._secret, describe=duckdb_describe(con))
        views = views_engine(_NoNamedMeasures(), con, registry, max_limit=MAX_ROWS + 1)
        computed_at = now()

        def resolve(spec: Any) -> dict:
            if is_capabilities_query(spec):
                return {"capabilities": self.capabilities()}
            for sid in self._tables_of(spec):
                if sid in failures:
                    raise Refused(failures[sid])
            if not isinstance(spec, dict) or spec.get("mode") != "table":
                raise Refused('This server answers table-mode queries only: table="<table of the catalog>" or a <source-view>.')
            timer = threading.Timer(self.settings.query_timeout_s, con.interrupt)
            timer.start()
            try:
                if "view" in spec:
                    answer = views.query(spec)
                else:
                    answer = self._table_query(con, spec, loaded)
            except duckdb.InterruptException:
                raise Refused(f"The query took more than {self.settings.query_timeout_s} s.") from None
            except duckdb.Error as error:
                raise Refused(self._clean(error)) from None
            finally:
                timer.cancel()
            return answer

        try:
            answers = answer_batch(queries, resolve, max_queries=MAX_QUERIES)["answers"]
        finally:
            con.close()
        size = 0
        for name, answer in answers.items():
            if "rows" not in answer:
                continue
            answer["meta"] = {**answer.get("meta", {}), "computed_at": computed_at}
            if len(answer["rows"]) > MAX_ROWS:
                answers[name] = {"error": f"The result has more than {MAX_ROWS} rows: aggregate more (fewer dimensions, a coarser time, a limit)."}
                continue
            weight = len(json.dumps(answer, ensure_ascii=False, default=str))
            if weight > MAX_ANSWER_BYTES:
                answers[name] = {"error": f"The result is more than {MAX_ANSWER_BYTES // 1024} KB: aggregate more, or ask for fewer columns."}
            elif size + weight > MAX_BATCH_BYTES:
                answers[name] = {"error": f"The answers of this batch are more than {MAX_BATCH_BYTES // 1024} KB: fewer components, or more aggregated figures."}
            else:
                size += weight
        return answers

    def _table_query(self, con: duckdb.DuckDBPyConnection, payload: dict, loaded: dict[str, str]) -> dict:
        spec = validate_spec(payload, max_limit=MAX_ROWS + 1)
        table = spec["table"]
        sid = self.repo.tables.get(table)
        if sid is None or sid not in loaded:
            known = ", ".join(sorted(self.repo.tables))
            raise QueryError(f"Unknown table: {table}. The tables of the catalog: {known} (search_sources describes them).")
        sql = compile_sql(spec, tables={table: self.columns(sid)}, check="ast")
        cursor = con.execute(sql)
        names = [column[0] for column in cursor.description]
        rows = [dict(zip(names, (plain(value) for value in row))) for row in cursor.fetchmany(MAX_ROWS + 1)]
        return {"rows": rows, "meta": {"certified": False, "table": table}}


class _NoNamedMeasures:
    """The engine of named measures views_engine falls back to: this server has none."""

    dictionary: dict = {"measures": [], "dimensions": []}
    capabilities: dict = {"modes": []}

    def query(self, payload: Any, row_level_filters: Any = None, **_: Any) -> dict:
        raise QueryError('This server has no named measures: write table="<table of the catalog>" and SQL expressions, as measure="sum(co2)".')
