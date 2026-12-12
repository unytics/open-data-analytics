"""Only the Cloudflare Worker may call the server once ORIGIN_AUTH is set (origin.py); the health checks stay open."""

from dataclasses import replace

from oda_mcp.server import create_app
from starlette.testclient import TestClient

INIT = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}}
MCP_HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}


def test_without_origin_auth_nothing_is_checked(settings):
    with TestClient(create_app(settings)) as client:
        assert client.post("/mcp", json=INIT, headers=MCP_HEADERS).status_code == 200
        assert client.get("/healthz").status_code == 200


def test_with_origin_auth_only_the_worker_is_answered(settings):
    with TestClient(create_app(replace(settings, origin_auth="s3cret-value"))) as client:
        for headers in ({}, {"X-Origin-Auth": "wrong"}, {"X-Origin-Auth": ""}, {"X-Origin-Auth": "s3cret-value "},
                        {"CF-Connecting-IP": "203.0.113.7"}):
            refused = client.post("/mcp", json=INIT, headers={**MCP_HEADERS, **headers})
            assert refused.status_code == 403, headers
            assert refused.headers["cache-control"] == "no-store"
            assert "s3cret" not in refused.text
        assert client.get("/api/counts").status_code == 403
        assert client.post("/api/artifacts/x/vote", json={}).status_code == 403
        answered = client.post("/mcp", json=INIT, headers={**MCP_HEADERS, "X-Origin-Auth": "s3cret-value"})
        assert answered.status_code == 200
        assert answered.json()["result"]["serverInfo"]
        # the health checks of the deployment stay open: no data, no address read
        assert client.get("/healthz").json()["ok"] is True
        assert client.get("/mcp/health").status_code == 200


def test_the_secret_is_never_in_the_settings_repr(settings):
    assert "s3cret" not in repr(replace(settings, origin_auth="s3cret-value"))
