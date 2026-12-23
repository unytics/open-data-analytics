"""No subscriptions/listen (MCP 2026-07-28): the server sends no change notification, so it does not keep a stream
open for them; served, each one stayed open until the timeout of Cloud Run (server.py, create_server)."""

from __future__ import annotations

import threading

from oda_mcp.server import create_app
from starlette.testclient import TestClient

META = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {}}


def test_subscriptions_listen_is_answered_at_once_as_not_found(settings):
    answer: dict = {}

    def listen():
        with TestClient(create_app(settings)) as client:
            answer["r"] = client.post("/mcp", headers={
                "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": "2026-07-28", "Mcp-Method": "subscriptions/listen"},
                json={"jsonrpc": "2.0", "id": 1, "method": "subscriptions/listen",
                      "params": {"notifications": {"toolsListChanged": True}, "_meta": META}})

    thread = threading.Thread(target=listen, daemon=True)
    thread.start()
    thread.join(20)
    assert not thread.is_alive(), "subscriptions/listen kept the request open"
    assert answer["r"].json()["error"]["code"] == -32601
