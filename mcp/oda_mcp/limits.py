"""Calls per client address, in memory: a public server without authentication, capped. `RateLimits` is the
middleware of FastMCP that counts the calls of the tools of the MCP server (`/api/` counts its own, api.py).

Each instance counts on its own (Cloud Run runs two at most), in sliding windows. The address is the one
Cloudflare saw (CF-Connecting-IP, set by the Worker of opendata.unytics.io/mcp), else the last address of
X-Forwarded-For (the one Google's front end appended for a call made straight to *.run.app), else the peer.
A client could write CF-Connecting-IP itself if it called *.run.app directly: in production the server answers only
the Worker (ORIGIN_AUTH, origin.py), which passes on the address Cloudflare saw. Without ORIGIN_AUTH (local runs), the
limits that hold for every address together (`ALL`) bound what such a client can do.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from typing import TYPE_CHECKING, Any

from fastmcp.server.dependencies import get_http_request
from fastmcp.server.middleware import Middleware, MiddlewareContext
from fastmcp.tools.base import ToolResult
from mcp.types import TextContent

if TYPE_CHECKING:
    from .config import Settings

ALL = "*"


class RateLimited(ValueError):
    pass


class Limiter:
    def __init__(self) -> None:
        self._calls: dict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, kind: str, key: str, limit: int, window_s: float) -> None:
        """Counts one call; raises RateLimited when `key` made `limit` calls of `kind` in the last `window_s`."""
        now = time.monotonic()
        with self._lock:
            calls = self._calls[(kind, key)]
            while calls and now - calls[0] > window_s:
                calls.popleft()
            if len(calls) >= limit:
                wait = int(window_s - (now - calls[0])) + 1
                raise RateLimited(f"Too many calls of {kind} from this address: try again in {wait} s.")
            calls.append(now)
            if len(self._calls) > 50_000:  # forget idle addresses
                for k in [k for k, v in self._calls.items() if not v or now - v[-1] > 86_400]:
                    del self._calls[k]


def client_address(headers: dict[str, str], peer: str | None) -> str:
    lower = {k.lower(): v for k, v in headers.items()}
    if lower.get("cf-connecting-ip"):
        return lower["cf-connecting-ip"].strip()
    forwarded = [part.strip() for part in lower.get("x-forwarded-for", "").split(",") if part.strip()]
    if forwarded:
        return forwarded[-1]
    return peer or "unknown"


def caller() -> str:
    """The address of whoever calls a tool: of its HTTP request; "local" without one (a client in memory)."""
    try:
        request = get_http_request()
    except RuntimeError:
        return "local"
    return client_address(dict(request.headers), request.client.host if request.client else None)


class RateLimits(Middleware):
    """The limits of the tools, per client address and for every address together (Settings), checked before the
    tool runs. A call over a limit gets the refusal of the tool (isError, the text says when to try again)."""

    def __init__(self, settings: Settings, limiter: Limiter | None = None) -> None:
        self.settings = settings
        self.limiter = limiter or Limiter()

    def check(self, tool: str, arguments: dict[str, Any], address: str) -> None:
        """Counts one call of `tool`; raises RateLimited when a limit is reached."""
        s, hit = self.settings, self.limiter.hit
        if tool == "search_sources":
            hit(tool, address, s.search_per_minute, 60)
        elif tool == "query":
            hit(tool, address, s.query_per_minute, 60)
            hit(tool, ALL, s.query_per_minute * 30, 60)
            if "://" in str(arguments.get("sql") or ""):
                hit("download", address, s.downloads_per_hour, 3600)
        elif tool == "run_queries":
            hit(tool, address, s.run_queries_per_minute, 60)
            hit(tool, ALL, s.run_queries_per_minute * 20, 60)
        elif tool == "save_artifact":
            hit(tool, address, s.save_per_hour, 3600)
            hit(tool, ALL, s.save_per_day_all, 86_400)
        elif tool == "add_source":
            hit(tool, address, s.add_source_per_day, 86_400)
            hit(tool, ALL, s.add_source_per_day_all, 86_400)

    async def on_call_tool(self, context: MiddlewareContext, call_next: Any) -> ToolResult:
        tool = context.message.name
        try:
            self.check(tool, context.message.arguments or {}, caller())
        except RateLimited as error:
            # The words of the tool's own refusals: query prefixes its refusals with "query refused: "
            text = f"query refused: {error}" if tool == "query" else str(error)
            return ToolResult(content=[TextContent(type="text", text=text)], is_error=True)
        return await call_next(context)
