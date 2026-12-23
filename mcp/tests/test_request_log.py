"""The log line of each MCP request (requestlog.py): method and tool at the start, status, duration and error at the
end, never the arguments, an address or a user agent."""

from __future__ import annotations

import json
import logging

from oda_mcp.requestlog import describe, is_error
from oda_mcp.server import create_app
from starlette.testclient import TestClient

HEADERS = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
           "MCP-Protocol-Version": "2025-06-18", "User-Agent": "Claude-User", "CF-Connecting-IP": "203.0.113.7"}


def lines(caplog) -> list[dict]:
    return [json.loads(r.getMessage()) for r in caplog.records if r.name == "oda_mcp.requests"]


def test_a_tool_call_is_logged_at_its_start_and_its_end(settings, caplog):
    caplog.set_level(logging.INFO, logger="oda_mcp.requests")
    secret = "select 4242 as private_words"
    with TestClient(create_app(settings)) as client:
        answer = client.post("/mcp", headers=HEADERS, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                                            "params": {"name": "query", "arguments": {"sql": secret}}})
    assert answer.status_code == 200
    start, end = lines(caplog)
    assert start == {"event": "mcp", "rid": start["rid"], "method": "tools/call", "tool": "query", "phase": "start"}
    assert end["rid"] == start["rid"] and end["phase"] == "end" and end["tool"] == "query"
    assert end["status"] == 200 and end["done"] is True and end["error"] is False and end["bytes"] == len(answer.content)
    assert isinstance(end["ms"], int)
    text = " ".join(r.getMessage() for r in caplog.records)
    for private in ("4242", "private_words", "203.0.113.7", "Claude-User"):
        assert private not in text


def test_errors_notifications_and_other_paths(settings, caplog):
    caplog.set_level(logging.INFO, logger="oda_mcp.requests")
    with TestClient(create_app(settings)) as client:
        client.post("/mcp", headers=HEADERS, json={"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                                   "params": {"name": "query", "arguments": {"sql": "select * from nowhere"}}})
        client.post("/mcp", headers=HEADERS, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        client.post("/mcp", headers=HEADERS, json={"jsonrpc": "2.0", "id": 3, "method": "no/such/method"})
        client.get("/mcp/health")
    ends = [line for line in lines(caplog) if line["phase"] == "end"]
    assert [(e["method"], e["tool"], e["error"]) for e in ends] == [
        ("tools/call", "query", True), ("notifications/initialized", None, None), ("no/such/method", None, True)]
    assert ends[1]["status"] == 202


def test_describe_and_is_error_read_only_what_they_must():
    assert describe(b'{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"save_artifact","arguments":{"x":1}}}') \
        == {"method": "tools/call", "tool": "save_artifact"}
    assert describe(b"not json") == {"method": None, "tool": None}
    assert describe(b"[]") == {"method": "batch", "tool": None}
    assert is_error(b'{"jsonrpc":"2.0","id":1,"error":{"code":-1}}') is True
    assert is_error(b'{"jsonrpc":"2.0","id":1,"result":{"isError":false}}') is False
    assert is_error(b'{"jsonrpc":"2.0","id":1,"res') is None
