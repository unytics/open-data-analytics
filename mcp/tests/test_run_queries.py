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
    measure = "max(case when year = 2025 then co2 end)"
    return {"mode": "table", "table": "owid_co2", "measures": [measure], "dimensions": ["country"], "sort_by": measure,
            "sort_ascending": False, "limit": 3, **more}


def test_a_query_on_a_table_of_the_catalog(engine):
    answers = engine.run_queries({"a": by_country()})
    assert answers["a"]["rows"][0]["country"] == "World"
    assert len(answers["a"]["rows"]) == 3
    assert answers["a"]["meta"]["computed_at"].endswith("Z")


def test_a_query_on_a_source_view_of_the_page(engine):
    view = {"sql": "select *, make_date(year::int, 1, 1) as date from owid_co2 where country = 'France'", "date_column": "date"}
    answers = engine.run_queries({
        "trend": {"mode": "table", "table": "france", "measures": ["max(co2)"], "date_granularity": "year",
                  "date_range": ["2020-01-01", "2022-12-31"], "view": view},
        "card": {"mode": "table", "table": "france", "measures": ["max(case when year = 2025 then co2 end)"], "view": view},
    })
    assert [row["date"][:4] for row in answers["trend"]["rows"]] == ["2020", "2021", "2022"]
    assert answers["card"]["rows"][0]["max(case when year = 2025 then co2 end)"] > 100


@pytest.mark.parametrize("spec, message", [
    ({"mode": "table", "table": "nope", "measures": ["count(*)"]}, "Unknown table"),
    ({"mode": "table", "table": "owid_co2", "measures": ["count(*)"], "where": "1=1"}, "where"),
    ({"mode": "table", "table": "owid_co2", "measures": ["read_csv('/etc/passwd')"]}, ""),
    ({"mode": "table", "table": "owid_co2", "measures": ["sum(nope)"]}, "nope"),
    ({"mode": "table", "table": "v", "measures": ["count(*)"], "view": {"sql": "select * from read_csv('/etc/passwd')"}}, ""),
    ({"mode": "table", "table": "v", "measures": ["count(*)"], "view": {"sql": "select * from secret_table"}}, "secret_table"),
    ({"mode": "table", "table": "v", "measures": ["count(*)"], "view": {"sql": "delete from owid_co2"}}, ""),
    ({"mode": "semantic", "measures": ["revenue"]}, "table-mode queries only"),
    ({"mode": "table", "table": "owid_co2", "measures": ["max(co2) filter (where year = 2025)"]}, "filter"),
])
def test_refused_queries_do_not_refuse_the_others(engine, spec, message):
    answers = engine.run_queries({"bad": spec, "good": by_country()})
    assert "error" in answers["bad"] and message in answers["bad"]["error"]
    assert answers["good"]["rows"]


def test_a_dashboard_written_for_bi_components_1_17_still_runs(engine):
    """A Claude artifact keeps the version of the library its script line names: one written before BI Components
    1.18.0 sends "metrics". run_queries is a contract with published dashboards: the same answers as with "measures"."""
    legacy = {key if key != "measures" else "metrics": value for key, value in by_country().items()}
    view = {"sql": "select * from owid_co2 where country = 'France'"}
    answers = engine.run_queries({"legacy": legacy, "now": by_country(),
                                  "view": {"mode": "table", "table": "france", "metrics": ["max(co2)"], "view": view}})
    assert answers["legacy"]["rows"] == answers["now"]["rows"]
    assert answers["view"]["rows"][0]["max(co2)"] > 100
    # Only when "measures" is absent: a query that says both is a query of 1.18.0, its "metrics" an unknown field
    both = engine.run_queries({"both": {**by_country(), "metrics": ["count(*)"]}})["both"]
    assert both["rows"] == answers["now"]["rows"]


def test_rights_are_refused_never_ignored(engine):
    from oda_mcp.engine import DashboardEngine
    dashboards = DashboardEngine(engine)
    assert dashboards.answer({"a": by_country()}, rights=None)["answers"]["a"]["rows"]
    refused = dashboards.answer({"a": by_country()}, rights={"country": ["France"]})["answers"]["a"]
    assert refused["error"].startswith("Access denied")


def test_capabilities(engine):
    answer = engine.run_queries({"c": {"mode": "capabilities"}})["c"]["capabilities"]
    assert answer["modes"] == ["table"] and "owid_co2" in answer["tables"]


def test_limits_of_a_batch(engine):
    with pytest.raises(Refused):
        engine.run_queries({str(i): by_country() for i in range(MAX_QUERIES + 1)})
    with pytest.raises(Refused):
        engine.run_queries(["not", "a", "batch"])
    answers = engine.run_queries({"big": {"mode": "table", "table": "owid_co2", "measures": ["max(co2)"], "dimensions": ["country", "year"]}})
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


def test_run_queries_is_the_tool_of_bi_components_with_the_same_contract(settings):
    """The tool comes from bi_components.mcp (create_mcp_server), on the DuckDB of the catalog: the same name, input,
    annotations and answers as the tool this server had before."""
    async def main():
        server = create_server(settings)
        async with Client(server) as client:
            tools = {tool.name: tool for tool in await client.list_tools()}
            tool = tools["run_queries"]
            assert tool.annotations.read_only_hint and tool.annotations.open_world_hint is False
            assert "call query" in tool.description and "query_data" not in tool.description
            assert tool.input_schema["required"] == ["queries"] and tool.input_schema["properties"]["queries"]["type"] == "object"
            refused = await client.call_tool("run_queries", {"queries": {str(i): by_country() for i in range(MAX_QUERIES + 1)}},
                                             raise_on_error=False)
            assert refused.is_error and "at most 100 queries" in refused.content[0].text
            assert (await server.get_tool("run_queries")).fn.__module__ == "bi_components.mcp"
            both = await client.call_tool("run_queries", {"queries": {"a": by_country(), "c": {"mode": "capabilities"},
                                                                      "bad": {"mode": "table", "table": "nope", "measures": ["count(*)"]}}})
            return both
    both = asyncio.run(main())
    answers = both.structured_content["answers"]
    assert answers["a"]["meta"]["table"] == "owid_co2" and answers["a"]["meta"]["computed_at"].endswith("Z")
    assert "owid_co2" in answers["c"]["capabilities"]["tables"]
    assert answers["bad"]["error"].startswith("Unknown table: nope")
    assert both.content[0].text == "2 queries answered, 1 refused."


def test_the_limits_per_address_are_a_middleware(settings):
    """limits.RateLimits counts the calls of each tool before it runs; over a limit, the refusal of the tool."""
    from dataclasses import replace
    settings = replace(settings, search_per_minute=1, query_per_minute=1, run_queries_per_minute=1)

    async def main():
        async with Client(create_server(settings)) as client:
            calls = [("search_sources", {"text": "co2"}), ("query", {"sql": "select 1"}), ("run_queries", {"queries": {"a": by_country()}})]
            first = [await client.call_tool(name, args, raise_on_error=False) for name, args in calls]
            second = [await client.call_tool(name, args, raise_on_error=False) for name, args in calls]
            reference = await client.call_tool("bi_components_reference", {})
            again = await client.call_tool("bi_components_reference", {})
            return first, second, reference, again
    first, second, reference, again = asyncio.run(main())
    assert not any(result.is_error for result in first)
    assert all(result.is_error for result in second)
    texts = [result.content[0].text for result in second]
    assert texts[0].startswith("Too many calls of search_sources from this address: try again in")
    assert texts[1].startswith("query refused: Too many calls of query from this address")
    assert texts[2].startswith("Too many calls of run_queries from this address")
    assert not reference.is_error and not again.is_error, "the reference has no limit"
