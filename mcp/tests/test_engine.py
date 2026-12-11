"""query: DuckDB on the server, reading the catalog and public URLs, and nothing else."""

from dataclasses import replace

import pytest

from oda_mcp.engine import Engine, Refused
from oda_mcp.repo import Repository


@pytest.fixture
def engine(settings, net):
    return Engine(settings, Repository(), net.fetcher(settings))


def test_a_table_of_the_catalog_by_its_table_name_and_its_id(engine):
    result = engine.query("select count(*) as n from owid_co2 where country = 'France'")
    assert result["columns"] == ["n"] and result["rows"][0][0] > 100
    assert result["tables"] == ["owid_co2"]
    assert engine.query('select count(*) from "owid-co2"')["rows"][0][0] > 10_000


def test_a_public_url_is_downloaded_by_the_server(engine, net):
    net.pages[("GET", "https://data.example.org/t.csv")] = (200, {}, b"city,n\nParis,3\nLyon,2\n")
    result = engine.query("select city, n from read_csv_auto('https://data.example.org/t.csv') order by n desc")
    assert result["rows"] == [["Paris", 3], ["Lyon", 2]]
    assert result["urls"] == ["https://data.example.org/t.csv"]


@pytest.mark.parametrize("sql, message", [
    ("select * from read_csv('/etc/passwd')", "Permission"),
    ("select * from read_text('/proc/self/environ')", "Permission"),
    ("select * from glob('/*')", "Permission"),
    ("select * from read_csv('http://example.org/a.csv')", "Only https"),
    ("select * from read_parquet('https://10.0.0.1/a.parquet')", "private"),
    ("select * from 's3://bucket/a.parquet'", "Only https"),
    ("copy (select 1) to '/tmp/x.csv'", "reads data only"),
    ("attach '/tmp/x.db'", "reads data only"),
    ("install httpfs", "reads data only"),
    ("set enable_external_access = true", "reads data only"),
    ("select 1; select 2", "One statement"),
    ("with t as (select 1) select * from t; drop table x", "One statement"),
    ("select * from (select 1) t, (copy (select 1) to 'x.csv')", "."),
])
def test_what_query_refuses(engine, sql, message):
    with pytest.raises(Refused, match=message):
        engine.query(sql)


def test_the_configuration_is_locked(engine):
    con = engine.sandbox([])
    try:
        for sql in ("set enable_external_access = true", "set allowed_paths = ['/']", "set memory_limit = '64GB'", "load httpfs"):
            with pytest.raises(Exception):
                con.execute(sql)
    finally:
        con.close()


def test_rows_are_bounded(settings, net):
    engine = Engine(replace(settings, max_query_rows=10), Repository(), net.fetcher(settings))
    result = engine.query("select * from range(100)")
    assert result["row_count"] == 10 and result["truncated"]


def test_a_long_query_is_interrupted(settings, net):
    engine = Engine(replace(settings, query_timeout_s=1), Repository(), net.fetcher(settings))
    with pytest.raises(Refused, match="more than 1 s"):
        engine.query("select count(*) from range(10000000000) a, range(1000) b")


def test_a_source_without_mirror_is_downloaded_and_converted(settings, net):
    repo = Repository()
    sid = next(s for s, src in repo.sources.items() if not src.get("mirror") and src["format"] == "csv")
    url = repo.sources[sid]["original_url"]
    net.pages[("GET", url)] = (200, {}, b"a;b\n1;x\n2;y\n")
    engine = Engine(settings, repo, net.fetcher(settings))
    table = sid.replace("-", "_")
    assert engine.query(f"select sum(a) from {table}")["rows"] == [[3]]
    assert engine.columns(sid) == ["a", "b"]


def test_a_source_that_cannot_be_read_says_so(settings, net):
    repo = Repository()
    sid = next(s for s, src in repo.sources.items() if not src.get("mirror"))
    engine = Engine(settings, repo, net.fetcher(settings))  # every URL answers 404
    with pytest.raises(Refused, match=f"The source {sid} cannot be read"):
        engine.query(f"select * from {sid.replace('-', '_')}")
