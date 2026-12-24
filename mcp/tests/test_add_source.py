"""add_source: an open dataset registered as a pending source, usable at once by query, run_queries and save_artifact,
with its pull request (pending.py)."""

from __future__ import annotations

import asyncio
import datetime as dt
import json

import pytest
import yaml
from conftest import FakeWriter, page
from fastmcp import Client

from oda_mcp import pending as pending_module
from oda_mcp.pending import MemoryPending, PendingCatalog, new_entry
from oda_mcp.server import create_server

URL = "https://data.example.org/cities.csv"
CSV = b"city,n\nLyon,3\nNantes,5\nLyon,4\n"
SOURCE = {
    "id": "city-counts", "title": "City counts", "description": "One row per city and count.", "publisher": "Example",
    "homepage": "https://data.example.org/", "original_url": URL, "format": "csv", "size": "1 KB",
    "licence": "CC BY 4.0", "licence_url": "https://creativecommons.org/licenses/by/4.0/",
    "attribution": "Example, CC BY 4.0", "update_frequency": "yearly", "tags": ["test"],
    "columns": [{"name": "city", "type": "VARCHAR", "description": "City"}, {"name": "n", "type": "BIGINT", "description": "Count"}],
}
BODY = '<bar-chart title="Counts" table="city_counts" measure="sum(n) as n" by="city"></bar-chart>'


class Session:
    """One server, called as Claude calls it; its pending sources in `self.pending`."""

    def __init__(self, settings, writer, net, store=None):
        net.pages[("GET", URL)] = (200, {"Access-Control-Allow-Origin": "*", "Content-Length": str(len(CSV))}, CSV)
        self.pending = store or MemoryPending()
        self.server = create_server(settings, writer=writer, fetcher=net.fetcher(settings), pending=self.pending)

    def call(self, tool, **arguments):
        async def main():
            async with Client(self.server) as client:
                return await client.call_tool(tool, arguments, raise_on_error=False)
        return asyncio.run(main())


def test_a_source_is_usable_at_once_and_proposed_by_a_pull_request(settings, writer, net):
    s = Session(settings, writer, net)
    result = s.call("add_source", source=SOURCE)
    assert not result.is_error, result.content[0].text
    out = result.structured_content
    assert out["table"] == "city_counts" and out["status"] == "pending"
    assert out["pull_request"] == "https://github.com/unytics/open-data-analytics/pull/1"
    pr = writer.pull_requests[0]
    assert pr["labels"] == ["artifact", "source"] and pr["base"] == "main" and not pr["merged"]
    files = writer.branches[pr["head"]]["files"]
    assert list(files) == ["sources/city-counts.yaml"]
    assert yaml.safe_load(files["sources/city-counts.yaml"])["licence"] == "CC BY 4.0"
    assert pr["head"].startswith("artifact/source-city-counts-")

    # query, search_sources and run_queries read it now
    rows = s.call("query", sql="select city, sum(n) as n from city_counts group by 1 order by 1").structured_content["rows"]
    assert rows == [["Lyon", 7], ["Nantes", 5]]
    found = s.call("search_sources", text="city counts").structured_content["sources"]
    assert found[0]["id"] == "city-counts" and found[0]["status"] == "pending" and found[0]["page"] is None
    answers = s.call("run_queries", queries={"a": {"contract": 2, "mode": "table", "table": "city_counts",
                                                   "measures": ["sum(n) as n"], "dimensions": ["city"]}})
    assert "error" not in json.dumps(answers.structured_content), answers.structured_content
    assert {r["city"]: r["sum(n) as n"] for r in answers.structured_content["answers"]["a"]["rows"]} == {"Lyon": 7, "Nantes": 5}

    # A dashboard on it: its pull request carries the source too, and says where it was proposed alone
    saved = s.call("save_artifact", title="City counts", description="Counts per city, from an example file.",
                   html=page(BODY), sources=["city-counts"])
    assert not saved.is_error, saved.content[0].text
    dashboard = writer.pull_requests[1]
    assert "sources/city-counts.yaml" in writer.branches[dashboard["head"]]["files"]
    assert "also proposed alone in https://github.com/unytics/open-data-analytics/pull/1" in dashboard["body"]

    # Twice the same: the same pending source, no second pull request
    again = s.call("add_source", source=SOURCE)
    assert not again.is_error and "already registered" in again.content[0].text and len(writer.pull_requests) == 2


@pytest.mark.parametrize("change, message", [
    ({"id": "owid-co2"}, "already in the catalog"),
    ({"id": "Bad Id"}, "lowercase words"),
    ({"licence": ""}, "licence"),
    ({"mirror": "data/x.parquet"}, "written by a maintainer"),
    ({"surprise": 1}, "unknown field"),
    ({"columns": [{"name": "town", "type": "VARCHAR", "description": "Town"}]}, "columns not in the file: town"),
    ({"original_url": "http://data.example.org/cities.csv"}, "https"),
])
def test_refused_sources(settings, writer, net, change, message):
    s = Session(settings, writer, net)
    result = s.call("add_source", source={**SOURCE, **change})
    assert result.is_error and message in result.content[0].text, result.content[0].text
    assert writer.pull_requests == [] and s.pending.entries() == []


def test_a_source_browsers_cannot_read_is_marked_needs_mirror(settings, writer, net):
    s = Session(settings, writer, net)
    net.pages[("GET", URL)] = (200, {"Content-Length": str(len(CSV))}, CSV)  # no CORS header
    out = s.call("add_source", source=SOURCE).structured_content
    assert out["needs_mirror"].startswith("no CORS")
    assert writer.pull_requests[0]["labels"] == ["artifact", "source", "needs-mirror"]
    saved = s.call("save_artifact", title="City counts", description="Counts per city.", html=page(BODY), sources=["city-counts"])
    assert writer.pull_requests[1]["labels"] == ["artifact", "needs-mirror"], saved.content[0].text


def test_without_github_add_source_says_so(settings, net):
    s = Session(settings, None, net)
    result = s.call("add_source", source=SOURCE)
    assert result.is_error and "not configured" in result.content[0].text


def test_the_life_of_a_pending_source(monkeypatch):
    store, deployed, states = MemoryPending(), {}, {}
    catalog = PendingCatalog(store, lambda: deployed, lambda n: states.get(n))
    assert catalog.add(new_entry("a", {"title": "A"}, {"html_url": "u1", "number": 1}, None))
    assert catalog.add(new_entry("b", {"title": "B"}, {"html_url": "u2", "number": 2}, None))
    assert not catalog.add(new_entry("a", {"title": "A2"}, {"html_url": "u3", "number": 3}, None))
    assert set(catalog.sources()) == {"a", "b"}
    # merged and deployed: the catalog wins and the entry goes; its pull request closed: it goes too
    deployed["a"] = {"title": "A"}
    states[2] = "closed"
    catalog._read_at, catalog._checked = 0.0, {}  # an hour later: GitHub is asked again
    assert catalog.sources() == {} and store.entries() == []
    # expired
    late = new_entry("c", {"title": "C"}, {"html_url": "u4", "number": 4}, None)
    store.add(pending_module.Pending(**{**late.__dict__, "expires": late.created - dt.timedelta(seconds=1)}))
    catalog._read_at = 0.0
    assert catalog.sources() == {} and store.entries() == []


def test_the_database_down_keeps_the_last_list():
    class Down(MemoryPending):
        broken = False

        def entries(self):
            if self.broken:
                raise RuntimeError("down")
            return super().entries()

    store = Down()
    catalog = PendingCatalog(store, dict)
    catalog.add(new_entry("a", {"title": "A"}, {"html_url": "u", "number": 1}, None))
    assert set(catalog.sources()) == {"a"}
    store.broken, catalog._read_at = True, 0.0
    assert set(catalog.sources()) == {"a"}


def test_a_dashboard_pull_request_without_add_source_is_unchanged(settings, net):
    writer = FakeWriter()
    s = Session(settings, writer, net)
    saved = s.call("save_artifact", title="City counts", description="Counts per city.", html=page(BODY),
                   new_sources=[{**SOURCE, "cors": True}])
    assert not saved.is_error, saved.content[0].text
    assert "also proposed alone" not in writer.pull_requests[0]["body"] and s.pending.entries() == []
