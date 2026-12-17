"""End to end, over HTTP: the server runs (uvicorn), a client of FastMCP calls search_sources, query, run_queries and
save_artifact (on a fake GitHub). Then the same HTML is drawn on both sides, in Chromium:

- the gallery version save_artifact wrote, built into a site and rendered by scripts/render.mjs (DuckDB-WASM in
  the page, under the Content-Security-Policy of the gallery);
- the Claude version (no source tag), with a fake window.claude whose connector calls run_queries of this server
  (claude_render.mjs).

The browser part needs `npm ci` and `npx playwright install chromium` at the root of the repository (CI does both);
without them it is skipped.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest
import uvicorn
from conftest import CO2_BODY, FakeWriter, page
from fastmcp import Client

from oda_mcp.server import create_app

ROOT = Path(__file__).resolve().parents[2]
BROWSER = (ROOT / "node_modules" / "playwright").exists() and shutil.which("node")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def running(settings):
    port = free_port()
    settings = replace(settings, public_url=f"http://127.0.0.1:{port}/mcp")
    writer = FakeWriter()
    server = uvicorn.Server(uvicorn.Config(create_app(settings, writer=writer), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield settings.public_url, writer
    server.should_exit = True
    thread.join(10)


HTML = page(CO2_BODY)


def test_search_query_run_queries_save_artifact_then_both_renders(running, tmp_path):
    url, writer = running

    async def conversation():
        async with Client(url) as client:
            found = (await client.call_tool("search_sources", {"text": "co2 emissions"})).structured_content["sources"]
            assert any(s["table"] == "owid_co2" for s in found)
            rows = (await client.call_tool("query", {"sql": "select max(co2) from owid_co2 where country = 'World' and year = 2025"})).structured_content["rows"]
            assert rows[0][0] > 30_000
            reference = (await client.call_tool("bi_components_reference", {})).content[0].text
            assert "owid_co2" in reference and "<source-view" in reference
            answers = (await client.call_tool("run_queries", {"queries": {"a": {
                "contract": 2, "mode": "table", "table": "world", "measures": ["max(case when year = 2025 then co2 end)"],
                "view": {"sql": "select * from owid_co2 where country = 'World'"}}}})).structured_content["answers"]
            assert answers["a"]["rows"][0]["max(case when year = 2025 then co2 end)"] == pytest.approx(rows[0][0])
            saved = await client.call_tool("save_artifact", {
                "title": "World CO2 emissions", "description": "The emissions of the world and of the largest emitters, from Our World in Data.",
                "html": HTML, "sources": ["owid-co2"], "tags": ["climate"]})
            return saved.structured_content

    saved = asyncio.run(conversation())
    assert saved["pull_request"].endswith("/pull/1") and not writer.pull_requests[0]["merged"]
    files = writer.branches[saved["branch"]]["files"]

    # The health route, as the deploy checks it
    import urllib.request
    with urllib.request.urlopen(url + "/health") as response:
        assert b'"ok":true' in response.read()

    if not BROWSER:
        pytest.skip("no node_modules/playwright: npm ci && npx playwright install chromium")

    # The gallery version: the repository with the files of the pull request, built and rendered
    copy = tmp_path / "repo"
    for name in ("scripts", "static", "sources", "data", "artifacts"):
        shutil.copytree(ROOT / name, copy / name)
    (copy / "node_modules").symlink_to(ROOT / "node_modules")
    shutil.copy(ROOT / "package.json", copy / "package.json")
    for path, text in files.items():
        (copy / path).parent.mkdir(parents=True, exist_ok=True)
        (copy / path).write_text(text, encoding="utf-8")
    env = {**os.environ}
    subprocess.run([sys.executable, "scripts/validate.py"], cwd=copy, check=True)
    subprocess.run([sys.executable, "scripts/build_site.py"], cwd=copy, check=True)
    gallery = subprocess.run(["node", "scripts/render.mjs", "--only", saved["artifact_id"], "--retries", "0"], cwd=copy,
                             env=env, capture_output=True, text=True, timeout=240)
    assert gallery.returncode == 0, gallery.stdout + gallery.stderr
    assert (copy / "artifacts" / saved["artifact_id"] / "thumbnail.png").exists()

    # The Claude version: the HTML as written, its queries answered by run_queries of this server
    claude_html = tmp_path / "claude.html"
    claude_html.write_text(HTML, encoding="utf-8")
    claude = subprocess.run(["node", str(ROOT / "mcp" / "tests" / "claude_render.mjs"), "--html", str(claude_html), "--mcp", url,
                             "--screenshot", str(tmp_path / "claude.png")], cwd=ROOT, env=env, capture_output=True, text=True, timeout=240)
    assert claude.returncode == 0, claude.stdout + claude.stderr
    assert '"calls"' in claude.stdout


def claude_version(fragment: str) -> str:
    """The Claude version of a page of the gallery, as a model writes it for run_queries: each <source-table> on a
    mirror of the catalog becomes a <source-view> on its catalog table (its columns and date-column kept), or goes when
    it is named as that table (the components read the table of the catalog by its name), and a <source-view> that
    reads it (`select * from <name>`, a view may not read a view) reads the catalog table with those columns."""
    import re

    from oda_mcp.repo import table_name

    tables = {}

    def view(match: re.Match) -> str:
        attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', match.group(1)))
        sid = re.fullmatch(r"\.\./\.\./data/([a-z0-9-]+)\.parquet", attrs["url"]).group(1)
        if attrs["name"] == table_name(sid) and not attrs.get("columns"):
            return ""
        tables[attrs["name"]] = select = f'select {" ".join((attrs.get("columns") or "*").split())} from {table_name(sid)}'
        date = f' date-column="{attrs["date-column"]}"' if attrs.get("date-column") else ""
        return f'<source-view name="{attrs["name"]}"{date}>{select}</source-view>'

    body = re.sub(r"<source-table\b([^>]*)>\s*</source-table>", view, fragment, flags=re.S)
    for name, select in tables.items():
        body = re.sub(rf"(<source-view\b[^>]*>)select \* from {name}\b", lambda m: m.group(1) + select, body)
    return page(body)


# The dashboards of the gallery that read mirrors only (claude_version turns a mirror into its catalog table)
@pytest.mark.parametrize("artifact", ["abstention-presidentielle-france", "co2-emissions-world", "el-nino-2026-oni-roni",
                                      "paris-apartment-prices-2025", "paris-prix-m2-petits-grands-2025"])
def test_a_gallery_dashboard_renders_through_run_queries(running, tmp_path, artifact):
    """A dashboard of the gallery, as a Claude artifact: every query goes to run_queries of this server (the tool of
    bi_components.mcp) and every component draws."""
    if not BROWSER:
        pytest.skip("no node_modules/playwright: npm ci && npx playwright install chromium")
    url, _ = running
    html = tmp_path / "claude.html"
    html.write_text(claude_version((ROOT / "artifacts" / artifact / "dashboard.html").read_text(encoding="utf-8")), encoding="utf-8")
    claude = subprocess.run(["node", str(ROOT / "mcp" / "tests" / "claude_render.mjs"), "--html", str(html), "--mcp", url,
                             "--screenshot", str(tmp_path / "claude.png")],
                            cwd=ROOT, env={**os.environ}, capture_output=True, text=True, timeout=240)
    assert claude.returncode == 0, claude.stdout + claude.stderr
    assert '"calls"' in claude.stdout


def test_the_skeleton_of_the_reference_renders_through_run_queries(running, tmp_path):
    """The page skeleton bi_components_reference gives models (texts.RULES), as a Claude artifact: its queries go to
    run_queries of this server, with the pinned BI Components, and every component draws."""
    if not BROWSER:
        pytest.skip("no node_modules/playwright: npm ci && npx playwright install chromium")
    from oda_mcp.repo import catalog
    from oda_mcp.texts import RULES

    url, _ = running
    text = RULES.format(script=catalog.BI_COMPONENTS_SCRIPT, connector="x")
    html = tmp_path / "claude.html"
    html.write_text(text[text.index("<!DOCTYPE html>"):text.index("</html>") + len("</html>")], encoding="utf-8")
    claude = subprocess.run(["node", str(ROOT / "mcp" / "tests" / "claude_render.mjs"), "--html", str(html), "--mcp", url,
                             "--screenshot", str(tmp_path / "claude.png")],
                            cwd=ROOT, env={**os.environ}, capture_output=True, text=True, timeout=240)
    assert claude.returncode == 0, claude.stdout + claude.stderr
    assert '"calls"' in claude.stdout
