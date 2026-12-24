"""What a client sees at initialize: the identity of the server, its icons and its instructions."""

from starlette.testclient import TestClient

from oda_mcp.server import create_app

HEADERS = {"accept": "application/json, text/event-stream"}
TOOLS = ("search_sources", "query", "bi_components_reference", "run_queries", "save_artifact", "add_source")


def initialize(client, version="2025-11-25"):
    answer = client.post("/mcp", headers=HEADERS, json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}})
    return answer.json()["result"]


def test_server_info_names_open_data_analytics_with_its_icons(settings):
    with TestClient(create_app(settings)) as client:
        for version in ("2025-06-18", "2025-11-25"):
            info = initialize(client, version)["serverInfo"]
            assert info["name"] == "open-data-analytics" and info["title"] == "Open Data Analytics"
            assert info["version"] and info["description"]
            assert info["websiteUrl"] == "https://opendata.unytics.io"
            assert info["icons"] == [
                {"src": "https://opendata.unytics.io/favicon.svg", "mimeType": "image/svg+xml", "sizes": ["any"]},
                {"src": "https://opendata.unytics.io/apple-touch-icon.png", "mimeType": "image/png", "sizes": ["180x180"]},
            ]


def test_the_icons_are_files_of_the_site():
    from conftest import MCP_DIR
    static = MCP_DIR.parent / "static"
    assert (static / "favicon.svg").read_text().startswith("<svg")
    assert (static / "apple-touch-icon.png").read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_instructions_cover_the_whole_workflow_with_the_real_tools(settings):
    with TestClient(create_app(settings)) as client:
        text = initialize(client)["instructions"]
        tools = {tool["name"] for tool in client.post("/mcp", headers=HEADERS, json={
            "jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}).json()["result"]["tools"]}
    assert set(TOOLS) == tools
    assert all(name in text for name in TOOLS)
    for words in ("github.com/unytics/open-data-analytics", "`artifact`", "https://opendata.unytics.io/artifacts/<id>/",
                  "Open Data Analytics", "public", "licence", "MIT"):
        assert words in text
    # A dashboard is an HTML page written with BI Components, never a built-in data or dashboard artifact of Claude
    assert "plain HTML page artifact written with BI Components" in text and "built-in data or dashboard artifact types" in text


def test_search_sources_says_when_to_call_the_connector(settings):
    with TestClient(create_app(settings)) as client:
        initialize(client)
        tools = {tool["name"]: tool for tool in client.post("/mcp", headers=HEADERS, json={
            "jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}).json()["result"]["tools"]}
    text = tools["search_sources"]["description"]
    # The topics and live feeds come from sources/*.yaml; the connector is not for every question
    for words in ("names this connector", "raw data", "live dashboard", "gallery", "web search", "energy", "earthquakes",
                  "Fuel prices in France"):
        assert words in text, words
    assert "full files" in tools["query"]["description"]
