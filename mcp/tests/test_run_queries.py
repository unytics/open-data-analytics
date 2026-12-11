"""run_queries: the contract of BI Components (<source-api>, the Claude connector), on the tables of the catalog."""

import asyncio

import pytest
from fastmcp import Client

from oda_mcp.engine import MAX_QUERIES, Engine, Refused
from oda_mcp.repo import Repository
from oda_mcp.server import create_server


@pytest.fixture
def engine(settings, net):
    return Engine(settings, Repository(), net.fetcher(settings))


def by_country(**more):
    metric = "max(case when year = 2025 then co2 end)"
    return {"mode": "table", "table": "owid_co2", "metrics": [metric], "dimensions": ["country"], "sort_by": metric,
            "sort_ascending": False, "limit": 3, **more}


def test_a_query_on_a_table_of_the_catalog(engine):
    answers = engine.run_queries({"a": by_country()})
    assert answers["a"]["rows"][0]["country"] == "World"
    assert len(answers["a"]["rows"]) == 3
    assert answers["a"]["meta"]["computed_at"].endswith("Z")


def test_a_query_on_a_source_view_of_the_page(engine):
    view = {"sql": "select *, make_date(year::int, 1, 1) as date from owid_co2 where country = 'France'", "date_column": "date"}
    answers = engine.run_queries({
        "trend": {"mode": "table", "table": "france", "metrics": ["max(co2)"], "date_granularity": "year",
                  "date_range": ["2020-01-01", "2022-12-31"], "view": view},
        "card": {"mode": "table", "table": "france", "metrics": ["max(case when year = 2025 then co2 end)"], "view": view},
    })
    assert [row["date"][:4] for row in answers["trend"]["rows"]] == ["2020", "2021", "2022"]
    assert answers["card"]["rows"][0]["max(case when year = 2025 then co2 end)"] > 100


@pytest.mark.parametrize("spec, message", [
    ({"mode": "table", "table": "nope", "metrics": ["count(*)"]}, "Unknown table"),
    ({"mode": "table", "table": "owid_co2", "metrics": ["count(*)"], "where": "1=1"}, "where"),
    ({"mode": "table", "table": "owid_co2", "metrics": ["read_csv('/etc/passwd')"]}, ""),
    ({"mode": "table", "table": "owid_co2", "metrics": ["sum(nope)"]}, "nope"),
    ({"mode": "table", "table": "v", "metrics": ["count(*)"], "view": {"sql": "select * from read_csv('/etc/passwd')"}}, ""),
    ({"mode": "table", "table": "v", "metrics": ["count(*)"], "view": {"sql": "select * from secret_table"}}, "secret_table"),
    ({"mode": "table", "table": "v", "metrics": ["count(*)"], "view": {"sql": "delete from owid_co2"}}, ""),
    ({"mode": "semantic", "metrics": ["revenue"]}, "table-mode queries only"),
    ({"mode": "table", "table": "owid_co2", "metrics": ["max(co2) filter (where year = 2025)"]}, "filter"),
])
def test_refused_queries_do_not_refuse_the_others(engine, spec, message):
    answers = engine.run_queries({"bad": spec, "good": by_country()})
    assert "error" in answers["bad"] and message in answers["bad"]["error"]
    assert answers["good"]["rows"]


def test_capabilities(engine):
    answer = engine.run_queries({"c": {"mode": "capabilities"}})["c"]["capabilities"]
    assert answer["modes"] == ["table"] and "owid_co2" in answer["tables"]


def test_limits_of_a_batch(engine):
    with pytest.raises(Refused):
        engine.run_queries({str(i): by_country() for i in range(MAX_QUERIES + 1)})
    with pytest.raises(Refused):
        engine.run_queries(["not", "a", "batch"])
    answers = engine.run_queries({"big": {"mode": "table", "table": "owid_co2", "metrics": ["max(co2)"], "dimensions": ["country", "year"]}})
    assert "more than 2000 rows" in answers["big"]["error"]


def test_the_tool_answers_structured_content(settings):
    async def main():
        async with Client(create_server(settings)) as client:
            tools = {tool.name: tool for tool in await client.list_tools()}
            assert tools["run_queries"].annotations.read_only_hint
            result = await client.call_tool("run_queries", {"queries": {"a": by_country()}})
            return result.structured_content
    content = asyncio.run(main())
    assert set(content) == {"answers"} and content["answers"]["a"]["rows"][0]["country"] == "World"
