"""save_artifact: the rules of the gallery (scripts/validate.py), the gallery version of the page, a branch and a pull
request on a fake GitHub, and never a merge."""

import asyncio
import re
from pathlib import Path

import pytest
import yaml
from conftest import CO2_BODY, FakeWriter, page
from fastmcp import Client

from oda_mcp import gallery, repo as repo_module
from oda_mcp.server import create_server


def call(settings, writer, net=None, **arguments):
    server = create_server(settings, writer=writer, **({"fetcher": net.fetcher(settings)} if net else {}))

    async def main():
        async with Client(server) as client:
            return await client.call_tool("save_artifact", arguments, raise_on_error=False)
    return asyncio.run(main())


ARGS = {"title": "World CO2 emissions since 1900", "description": "Annual CO2 emissions of the world and the largest emitters, from Our World in Data.",
        "html": page(CO2_BODY), "sources": ["owid-co2"], "tags": ["climate"]}


def test_a_pull_request_with_the_gallery_version(settings, writer):
    result = call(settings, writer, **ARGS)
    assert not result.is_error, result.content[0].text
    out = result.structured_content
    assert out["artifact_id"] == "world-co2-emissions-since-1900"
    assert re.fullmatch(r"artifact/world-co2-emissions-since-1900-[0-9a-f]{7}", out["branch"])
    assert out["pull_request"] == "https://github.com/unytics/open-data-analytics/pull/1"
    assert out["gallery_url"] == "https://opendata.unytics.io/artifacts/world-co2-emissions-since-1900/"
    branch = writer.branches[out["branch"]]
    assert branch["base"] == "main"
    files = branch["files"]
    assert sorted(files) == ["artifacts/world-co2-emissions-since-1900/dashboard.html", "artifacts/world-co2-emissions-since-1900/meta.yaml"]
    html = files["artifacts/world-co2-emissions-since-1900/dashboard.html"]
    # A fragment: the <source-table> of the gallery, then the content of <body>; no document, no script file
    assert html.startswith('<source-table name="owid_co2" url="../../data/owid-co2.parquet" format="parquet"></source-table>\n<h1>')
    assert CO2_BODY in html
    for absent in ("<html", "<head", "<body", "<title", "<script src", "<!DOCTYPE"):
        assert absent not in html, absent
    meta = yaml.safe_load(files["artifacts/world-co2-emissions-since-1900/meta.yaml"])
    assert meta["sources"] == ["owid-co2"] and meta["lang"] == "en" and meta["tags"] == ["climate"]
    pr = writer.pull_requests[0]
    assert pr["base"] == "main" and pr["labels"] == ["artifact"] and not pr["merged"]
    assert "owid-co2" in pr["body"] and "An automated review checks this pull request" in pr["body"]
    # Never a merge, never main
    assert {c[0] for c in writer.calls} <= {"read_file", "branch_sha", "find_pull_request", "create_branch_with_files", "open_pull_request"}
    assert all(c[1] != "main" for c in writer.calls if c[0] == "create_branch_with_files")


def test_the_files_pass_the_validator_of_the_repository(settings, writer):
    out = call(settings, writer, **ARGS).structured_content
    files = writer.branches[out["branch"]]["files"]
    repo = repo_module.Repository()
    meta = yaml.safe_load(files[f"artifacts/{out['artifact_id']}/meta.yaml"])
    assert repo_module.validate.check_artifact(out["artifact_id"], meta, files[f"artifacts/{out['artifact_id']}/dashboard.html"], repo.sources) == []
    # One set of rules: the server imports scripts/validate.py of the repository, not a copy
    assert Path(repo_module.validate.__file__).resolve() == Path(__file__).resolve().parents[2] / "scripts" / "validate.py"


def test_the_same_call_twice_gives_the_same_pull_request(settings, writer):
    first = call(settings, writer, **ARGS).structured_content
    second = call(settings, writer, **ARGS).structured_content
    assert first["pull_request"] == second["pull_request"] and len(writer.pull_requests) == 1


def test_sources_are_found_from_the_tables_of_the_page(settings, writer):
    out = call(settings, writer, **{**ARGS, "sources": []}).structured_content
    assert out["files"] and yaml.safe_load(writer.branches[out["branch"]]["files"][f"artifacts/{out['artifact_id']}/meta.yaml"])["sources"] == ["owid-co2"]


@pytest.mark.parametrize("html, message", [
    (page(CO2_BODY + '<source-table name="x" url="https://example.org/x.csv" format="csv"></source-table>'), "write no source tag"),
    (page(CO2_BODY + '<bar-chart table="owid_co2" measure="max(co2)" by="country" where="year = 2025"></bar-chart>'), "where"),
    (page(CO2_BODY, lang="de"), "lang"),
    (page("<p>No data</p>"), "reads no table"),
])
def test_refused_pages(settings, writer, html, message):
    result = call(settings, writer, **{**ARGS, "html": html, "sources": []})
    assert result.is_error and message in result.content[0].text, result.content[0].text
    assert not writer.branches and not writer.pull_requests


def test_style_and_inline_scripts_are_kept_the_head_is_dropped(settings, writer):
    # In the gallery, the fragment runs in a sandboxed frame: inline scripts and any HTML are allowed
    head = '<link rel="stylesheet" href="https://example.org/x.css"><style>.note{font-size:13px}</style><script>window.x = 1;</script>'
    body = CO2_BODY + '<p class="note">Note</p><script>document.querySelector(".note").textContent += "!";</script><img src="data:image/png;base64,AA==" alt="">'
    result = call(settings, writer, **{**ARGS, "html": page(body, head=head)})
    assert not result.is_error, result.content[0].text
    html = writer.branches[result.structured_content["branch"]]["files"][f"artifacts/{result.structured_content['artifact_id']}/dashboard.html"]
    assert html.startswith("<style>.note{font-size:13px}</style>\n<script>window.x = 1;</script>\n<source-table ")
    assert 'textContent += "!"' in html and "<img" in html
    assert "example.org/x.css" not in html and "<script src" not in html and "<title" not in html


def test_an_unknown_source_is_refused(settings, writer):
    result = call(settings, writer, **{**ARGS, "sources": ["owid-co2", "not-in-catalog"]})
    assert result.is_error and "not-in-catalog" in result.content[0].text


def test_an_existing_id_needs_artifact_id_and_an_update_keeps_created(settings):
    writer = FakeWriter({"artifacts/co2-emissions-world/meta.yaml": "id: co2-emissions-world\ncreated: 2026-01-02\n"})
    refused = call(settings, writer, **{**ARGS, "title": "CO2 emissions world"})
    assert refused.is_error and 'artifact_id="co2-emissions-world"' in refused.content[0].text
    out = call(settings, writer, **{**ARGS, "artifact_id": "co2-emissions-world"}).structured_content
    assert out["update"] is True
    meta = yaml.safe_load(writer.branches[out["branch"]]["files"]["artifacts/co2-emissions-world/meta.yaml"])
    assert str(meta["created"]) == "2026-01-02"
    assert writer.pull_requests[0]["title"].startswith("Update dashboard")


NEW = {
    "id": "city-counts", "title": "City counts", "description": "One row per city.", "publisher": "Example",
    "homepage": "https://data.example.org/", "original_url": "https://data.example.org/cities.csv", "format": "csv",
    "cors": True, "size": "1 KB", "licence": "CC BY 4.0", "licence_url": "https://creativecommons.org/licenses/by/4.0/",
    "attribution": "Example, CC BY 4.0", "update_frequency": "yearly", "tags": ["test"],
    "columns": [{"name": "city", "type": "VARCHAR", "description": "City"}, {"name": "n", "type": "BIGINT", "description": "Count"}],
}
NEW_BODY = '<bar-chart title="Counts" table="city_counts" measure="sum(n) as n" by="city"></bar-chart>'


def test_a_new_source_readable_by_browsers(settings, writer, net):
    net.pages[("HEAD", NEW["original_url"])] = (200, {"Access-Control-Allow-Origin": "*", "Content-Length": "40"}, b"")
    result = call(settings, writer, net, title="Cities", description="Counts per city.", html=page(NEW_BODY),
                  sources=["city-counts"], new_sources=[NEW])
    assert not result.is_error, result.content[0].text
    out = result.structured_content
    files = writer.branches[out["branch"]]["files"]
    assert "sources/city-counts.yaml" in files and not out["needs_mirror"]
    assert "id" not in yaml.safe_load(files["sources/city-counts.yaml"])
    assert f'url="{NEW["original_url"]}" format="csv"' in files["artifacts/cities/dashboard.html"]
    assert ("HEAD", NEW["original_url"], "93.184.216.34", "https://opendata.unytics.io") in net.requests


def test_a_new_source_without_cors_is_marked_needs_mirror(settings, writer, net):
    net.pages[("HEAD", NEW["original_url"])] = (200, {"Content-Length": "40"}, b"")
    result = call(settings, writer, net, title="Cities", description="Counts per city.", html=page(NEW_BODY), new_sources=[NEW])
    assert not result.is_error, result.content[0].text
    pr = writer.pull_requests[0]
    assert "needs-mirror" in pr["labels"] and "[needs mirror]" in pr["title"] and "Needs a mirror" in pr["body"]
    source = yaml.safe_load(writer.branches[result.structured_content["branch"]]["files"]["sources/city-counts.yaml"])
    assert source["cors"] is False  # what the server saw, whatever was written: the CI then asks for the mirror


def test_a_heavy_new_source_is_marked_needs_mirror(settings, writer, net):
    net.pages[("HEAD", NEW["original_url"])] = (200, {"Access-Control-Allow-Origin": "*", "Content-Length": str(90_000_000)}, b"")
    result = call(settings, writer, net, title="Cities", description="Counts per city.", html=page(NEW_BODY), new_sources=[NEW])
    assert "90 MB" in result.structured_content["needs_mirror"]["city-counts"]


@pytest.mark.parametrize("change, message", [
    ({"id": "owid-co2"}, "already in the catalog"),
    ({"id": "Bad_Id"}, "lowercase"),
    ({"original_url": "http://data.example.org/cities.csv"}, "https"),
    ({"licence": ""}, "missing licence"),
    ({"mirror": "data/city-counts.parquet"}, "maintainer"),
    ({"surprise": 1}, "unknown field"),
])
def test_refused_new_sources(settings, writer, net, change, message):
    net.pages[("HEAD", NEW["original_url"])] = (200, {"Access-Control-Allow-Origin": "*"}, b"")
    result = call(settings, writer, net, title="Cities", description="Counts.", html=page(NEW_BODY), new_sources=[{**NEW, **change}])
    assert result.is_error and message in result.content[0].text, result.content[0].text


def test_without_a_token_save_artifact_says_so(settings):
    result = call(settings, None, **ARGS)
    assert result.is_error and "not configured" in result.content[0].text


def test_the_gallery_fragment_helper():
    html = page('<score-card table="owid_co2" measure="count(*)"></score-card>')
    sources = repo_module.Repository().sources
    out = gallery.gallery_fragment(html, sources, ["owid-co2", "usgs-earthquakes-month"])
    assert out.index('name="owid_co2"') < out.index('name="usgs_earthquakes_month"') < out.index("<h1>")
    assert 'url="https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/all_month.csv" format="csv"' in out
    assert "<body" not in out and "<script" not in out


def test_the_page_of_the_reference_is_accepted(settings, writer):
    """The skeleton that bi_components_reference gives models passes save_artifact as it is."""
    from oda_mcp.texts import RULES
    from oda_mcp.repo import BI_COMPONENTS_SCRIPT
    text = RULES.format(script=BI_COMPONENTS_SCRIPT, connector="x")
    skeleton = text[text.index("<!DOCTYPE html>"):text.index("</html>") + len("</html>")] + "\n"
    assert "data-theme" not in skeleton and "layout.css" not in skeleton
    result = call(settings, writer, **{**ARGS, "html": skeleton})
    assert not result.is_error, result.content[0].text


def test_the_credit_the_author_chose(settings, writer):
    out = call(settings, writer, **ARGS, author_name="  Ada  L. ", author_url="https://github.com/example").structured_content
    meta = yaml.safe_load(writer.branches[out["branch"]]["files"][f"artifacts/{out['artifact_id']}/meta.yaml"])
    assert meta["author"] == {"name": "Ada L.", "url": "https://github.com/example"}
    # No credit unless given; a link needs a name; a link is https; an update keeps the credit of the page
    plain = FakeWriter()
    assert "author" not in yaml.safe_load(plain.branches[call(settings, plain, **ARGS).structured_content["branch"]]["files"][
        f"artifacts/{out['artifact_id']}/meta.yaml"])
    for bad in ({"author_url": "https://github.com/example"}, {"author_name": "x", "author_url": "javascript:alert(1)"},
                {"author_name": "<b>x</b>"}):
        result = call(settings, FakeWriter(), **ARGS, **bad)
        assert result.is_error and "author" in result.content[0].text, bad
    main = FakeWriter({f"artifacts/{out['artifact_id']}/meta.yaml": gallery.meta_yaml({**meta, "created": meta["created"]})})
    again = call(settings, main, **ARGS, artifact_id=out["artifact_id"]).structured_content
    kept = yaml.safe_load(main.branches[again["branch"]]["files"][f"artifacts/{out['artifact_id']}/meta.yaml"])
    assert kept["author"] == meta["author"]
