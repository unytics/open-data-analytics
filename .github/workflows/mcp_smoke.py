"""Smoke test of a deployed MCP server: health, initialize, the five tools, one query.

    python3 .github/workflows/mcp_smoke.py https://opendata.unytics.io/mcp

Standard library only (run by the deploy workflows). Prints no address: the one of Cloud Run is masked.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request

TOOLS = {"query", "run_queries", "search_sources", "save_artifact", "bi_components_reference"}


def post(url: str, payload: dict) -> dict:
    request = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-06-18", "User-Agent": "oda-smoke-test"})
    with urllib.request.urlopen(request, timeout=90) as response:
        body = response.read().decode()
    if body.lstrip().startswith("event:") or body.lstrip().startswith("data:"):
        body = next(line[5:] for line in body.splitlines() if line.startswith("data:"))
    answer = json.loads(body)
    if "error" in answer:
        raise SystemExit(f"{payload['method']}: {answer['error']}")
    return answer["result"]


def main(url: str) -> int:
    url = url.rstrip("/")
    for attempt in range(6):  # a new revision or a cold start
        try:
            with urllib.request.urlopen(urllib.request.Request(f"{url}/health", headers={"User-Agent": "oda-smoke-test"}), timeout=60) as r:
                health = json.loads(r.read())
            break
        except Exception as error:  # noqa: BLE001
            if attempt == 5:
                print(f"health: {type(error).__name__}: {error}".replace(url, "<server>"))
                return 1
            time.sleep(10)
    print(f"health: {health}")
    info = post(url, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "smoke", "version": "1"}}})
    server = info["serverInfo"]
    print(f"server: {server['name']} {server.get('version', '')} ({server.get('title', '')}, {len(server.get('icons') or [])} icon(s))")
    tools = {tool["name"] for tool in post(url, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})["tools"]}
    if not TOOLS <= tools:
        print(f"missing tools: {sorted(TOOLS - tools)}")
        return 1
    result = post(url, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
        "name": "query", "arguments": {"sql": "select max(year) as last_year from owid_co2"}}})
    if result.get("isError"):
        print(f"query: {json.dumps(result)[:500]}")
        return 1
    print(f"query: {json.dumps(result.get('structuredContent') or result)[:300]}")
    print("smoke test passed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
