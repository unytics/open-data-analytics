"""One log line when each MCP request starts and one when it ends: what was asked, how long it took, how it ended.

The logs of Cloud Run give each request's path, status and duration, but not the JSON-RPC message: a request that
stays open until the timeout of the service (300 s), or the way people use the tools (search, query, reference,
save), cannot be told from them. This middleware reads the body of each POST to the MCP path and logs, as one JSON
object per line on the logger `oda_mcp.requests`:

- at the start: `{"event": "mcp", "phase": "start", "rid", "method", "tool"}`, so that a request that never ends is
  still known;
- at the end: the same with `"phase": "end"`, the HTTP `status`, `ms`, the `bytes` of the answer, `error` (the
  answer is a JSON-RPC error, or a tool result with isError; null when the answer was not read) and `done` (false when
  the request was cancelled before its answer was sent, e.g. by the timeout of Cloud Run or a client gone).

`rid` is random, per request, only to pair the two lines. Never logged: the arguments of a tool (they hold what people
ask), an address, a user agent, a header. A pure ASGI middleware: the body of the request is read once and given back
to the app as it came; the answer is passed on as it goes (it may be Server-Sent Events), only its first bytes kept
to tell an error.
"""

from __future__ import annotations

import json
import logging
import secrets
import time
from typing import Any

log = logging.getLogger("oda_mcp.requests")

MAX_BODY_READ = 2_000_000  # a request body larger than this is passed on without reading its message
MAX_ANSWER_KEPT = 262_144  # the first bytes of the answer kept to tell an error


def describe(body: bytes) -> dict[str, Any]:
    """The method and, for tools/call, the tool of a JSON-RPC message; nothing else of it."""
    try:
        message = json.loads(body)
    except ValueError:
        return {"method": None, "tool": None}
    if not isinstance(message, dict):
        return {"method": "batch" if isinstance(message, list) else None, "tool": None}
    method = message.get("method") if isinstance(message.get("method"), str) else None
    params = message.get("params") if isinstance(message.get("params"), dict) else {}
    tool = params.get("name") if method == "tools/call" and isinstance(params.get("name"), str) else None
    return {"method": method[:80] if method else None, "tool": tool[:80] if tool else None}


def is_error(answer: bytes) -> bool | None:
    """True when the answer is a JSON-RPC error or a tool result with isError; None when it cannot be read whole."""
    try:
        message = json.loads(answer)
    except ValueError:
        return None
    if not isinstance(message, dict):
        return None
    if "error" in message:
        return True
    result = message.get("result")
    return bool(isinstance(result, dict) and result.get("isError"))


class RequestLog:
    def __init__(self, app: Any, path: str) -> None:
        self.app = app
        self.paths = {path.rstrip("/") or "/", path.rstrip("/") + "/"}

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope.get("method") != "POST" or scope.get("path") not in self.paths:
            await self.app(scope, receive, send)
            return
        started = time.monotonic()
        chunks: list[bytes] = []
        size, more = 0, True
        first: list[dict] = []
        while more:
            message = await receive()
            if message["type"] != "http.request":  # the client went away before the body was read
                first.append(message)
                break
            first.append(message)
            body = message.get("body", b"")
            size += len(body)
            if size <= MAX_BODY_READ:
                chunks.append(body)
            more = message.get("more_body", False)
        entry = {"event": "mcp", "rid": secrets.token_hex(4),
                 **(describe(b"".join(chunks)) if size <= MAX_BODY_READ else {"method": None, "tool": None})}
        log.info(json.dumps({**entry, "phase": "start"}))

        pending = list(first)

        async def replay() -> dict:
            if pending:
                return pending.pop(0)
            return await receive()

        status, sent, kept, done = None, 0, bytearray(), False

        async def watch(message: dict) -> None:
            nonlocal status, sent, done
            if message["type"] == "http.response.start":
                status = message.get("status")
            elif message["type"] == "http.response.body":
                body = message.get("body", b"")
                sent += len(body)
                if len(kept) < MAX_ANSWER_KEPT:
                    kept.extend(body[:MAX_ANSWER_KEPT - len(kept)])
                if not message.get("more_body", False):
                    done = True
            await send(message)

        try:
            await self.app(scope, replay, watch)
        finally:
            if status is not None and status >= 400:
                error: bool | None = True
            else:
                error = is_error(bytes(kept)) if done and 0 < sent <= MAX_ANSWER_KEPT and status == 200 else None
            log.info(json.dumps({**entry, "phase": "end", "status": status, "ms": round((time.monotonic() - started) * 1000),
                                 "bytes": sent, "error": error, "done": done}))


__all__ = ["RequestLog", "describe", "is_error"]
