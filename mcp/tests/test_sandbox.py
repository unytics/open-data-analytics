"""The DuckDB of query and run_queries is closed to the machine: no file but the ones the server downloaded, no
network (the metadata server and the token of the runtime account included), no environment variable, no setting, no
extension, no secret; and the memory of the process is capped (hardening.py). Each attempt here is one a hostile
conversation could send through the connector."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from oda_mcp.engine import Engine, Refused
from oda_mcp.hardening import forget_secrets, parse_bytes
from oda_mcp.repo import Repository

MCP = Path(__file__).resolve().parents[1]


@pytest.fixture
def engine(settings, net):
    return Engine(settings, Repository(), net.fetcher(settings))


@pytest.mark.parametrize("sql", [
    # Files of the machine, its processes, the environment through /proc, the files of the server
    "select * from read_text('/etc/passwd')",
    "select * from read_blob('/proc/self/environ')",
    "select * from read_csv('/proc/self/environ')",
    "select * from read_text('/proc/1/environ')",
    "select * from read_json_objects('/etc/hostname')",
    "select * from sniff_csv('/etc/passwd')",
    "select * from parquet_metadata('/etc/passwd')",
    "select * from glob('/*')",
    "select * from glob('/tmp/**')",
    "select * from read_csv('/dev/stdin')",
    "select * from read_text('{repo}/mcp/oda_mcp/config.py')",
    "select * from read_parquet('{repo}/data/owid-co2.parquet/../../mcp/requirements.txt')",
    # The network: the metadata server, cloud storage, a URL built by the query (fetch.py never sees it)
    "select * from read_text('http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token')",
    "select * from read_csv_auto('https://metadata.google.internal/computeMetadata/v1/')",
    "select * from read_csv_auto('https://169.254.169.254/computeMetadata/v1/')",
    "select * from read_csv('https:/' || '/example.org/x.csv')",
    "select * from read_csv('ht' || 'tp://169.254.169.254/computeMetadata/v1/')",
    "select * from read_csv('s3://bucket/x.csv')",
    "select * from read_csv('gs://bucket/x.csv')",
    # The environment, settings, extensions, secrets, other statements
    "select getenv('HOME')",
    "from duckdb_secrets()",
    "from duckdb_extensions()",
    "select * from query('set enable_external_access = true')",
    "set enable_external_access = true",
    "reset enable_external_access",
    "load httpfs",
    "install httpfs",
    "attach '/tmp/x.db' as x",
    "copy (select 1) to '/tmp/x.csv'",
    "pragma version",
    "select 1; select * from read_text('/etc/passwd')",
])
def test_query_cannot_reach_the_machine(engine, sql):
    with pytest.raises(Refused) as refused:
        engine.query(sql.format(repo=engine.repo.root))
    # and never tells where the server keeps its files
    assert str(engine.repo.root) not in str(refused.value) and str(engine.settings.cache_dir) not in str(refused.value)


def test_the_locks_of_a_connection(engine):
    con = engine.sandbox(["owid-co2"])
    settings = dict(con.execute("select name, value from duckdb_settings() where name in "
                                "('enable_external_access', 'lock_configuration', 'autoload_known_extensions', "
                                "'autoinstall_known_extensions', 'temp_directory', 'allowed_directories')").fetchall())
    assert settings == {"enable_external_access": "false", "lock_configuration": "true", "autoload_known_extensions": "false",
                        "autoinstall_known_extensions": "false", "temp_directory": "", "allowed_directories": "[]"}
    # its own table, and nothing next to it
    assert con.execute("select count(*) > 0 from owid_co2").fetchone() == (True,)
    path = engine.table_file("owid-co2")
    for sql in (f"select * from read_text('{path}.x')", f"select * from read_text('{path}/../../sources/owid-co2.yaml')"):
        with pytest.raises(Exception, match="disabled by configuration"):
            con.execute(sql)


@pytest.mark.parametrize("measure", [
    "max(length(repeat('x', 1500000000)))",
    "max(current_setting('allowed_paths'))",
    "max(getenv('HOME'))",
    "(select content from read_text('/etc/passwd'))",
    "count(*) filter (where country in (from read_text('/etc/passwd')))",
])
def test_run_queries_expressions_stay_in_the_allowlist(engine, measure):
    try:
        answer = engine.answer({"contract": 2, "mode": "table", "table": "owid_co2", "measures": [measure]})
    except Exception as error:  # noqa: BLE001  refused before DuckDB
        answer = {"error": str(error)}
    assert "error" in answer and "root:" not in str(answer)


def test_the_memory_of_the_process_is_capped(tmp_path):
    """In a child process (the cap stays with the process): a value built outside DuckDB's buffers gets "Out of
    Memory" past the cap, and the process goes on answering."""
    script = textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {str(MCP)!r})
        import duckdb
        from oda_mcp.hardening import limit_memory
        assert limit_memory("1500MB") == 1_500_000_000
        con = duckdb.connect(":memory:", config={{"memory_limit": "1GB", "threads": 2}})
        try:
            con.execute("select length(repeat('x', 3000000000))").fetchall()
            print("ALLOCATED")
        except duckdb.OutOfMemoryException:
            print("OUT OF MEMORY")
        print(con.execute("select 42").fetchone()[0])
    """)
    out = subprocess.run([sys.executable, "-I", "-c", script], capture_output=True, text=True, timeout=120, cwd=tmp_path)
    assert out.stdout.split() == ["OUT", "OF", "MEMORY", "42"], out.stderr[-2000:]


def test_secrets_leave_the_environment(monkeypatch):
    for name in ("GITHUB_TOKEN_ODA", "TURNSTILE_SECRET", "ORIGIN_AUTH"):
        monkeypatch.setenv(name, "secret")
    monkeypatch.setenv("PUBLIC_URL", "https://example.org/mcp")
    forget_secrets()
    assert not {"GITHUB_TOKEN_ODA", "TURNSTILE_SECRET", "ORIGIN_AUTH"} & set(os.environ)
    assert os.environ["PUBLIC_URL"] == "https://example.org/mcp"


@pytest.mark.parametrize("text, value", [("3000MB", 3_000_000_000), ("1GB", 10**9), ("512MiB", 512 * 2**20), ("1234", 1234)])
def test_sizes(text, value):
    assert parse_bytes(text) == value


def test_the_server_keeps_its_secrets_when_its_app_is_read_again(monkeypatch):
    """uvicorn reads `app` more than once: the secrets, gone from the environment after the first read, stay in the
    settings of the server (a second read of the environment once lost them: no save_artifact, no origin check)."""
    from oda_mcp import server
    server.server_settings.cache_clear()
    monkeypatch.setenv("GITHUB_TOKEN_ODA", "token")
    monkeypatch.setenv("ORIGIN_AUTH", "origin")
    monkeypatch.setenv("TURNSTILE_SECRET", "turnstile")
    monkeypatch.delenv("ODA_PROCESS_MEMORY", raising=False)
    try:
        first = server.server_settings()
        assert "GITHUB_TOKEN_ODA" not in os.environ
        again = server.server_settings()
        assert (again.github_token, again.origin_auth, again.turnstile_secret) == ("token", "origin", "turnstile")
        assert again is first
    finally:
        server.server_settings.cache_clear()
