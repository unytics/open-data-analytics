"""Only the Cloudflare Worker of opendata.unytics.io may call the server (ORIGIN_AUTH).

The service also answers at its own address (*.run.app), where a client could write the headers the server reads to
know who calls (CF-Connecting-IP: the rate limits, limits.py, and the fingerprint of the votes, api.py). The Worker
(cloudflare/worker.js) adds a secret header, X-Origin-Auth, to every request it forwards: the value of its secret
ORIGIN_AUTH, which Cloud Run also hands to the server as ORIGIN_AUTH (Secret Manager, opendata-mcp-origin-auth,
managed by unytics/terraform). When ORIGIN_AUTH is set, any request without that exact value is refused (403), except
the health checks (no data, no address read): only then is CF-Connecting-IP trusted. Without ORIGIN_AUTH (local runs,
tests, or before Terraform created the secret) nothing is checked.

A pure ASGI middleware: nothing is buffered (the answers of /mcp may be Server-Sent Events).
"""

from __future__ import annotations

import hmac
from collections.abc import Iterable
from typing import Any

HEADER = b"x-origin-auth"
REFUSED = b"Forbidden: call this server through https://opendata.unytics.io\n"


class OriginAuth:
    def __init__(self, app: Any, secret: str | None, open_paths: Iterable[str] = ()) -> None:
        self.app = app
        self.secret = secret.encode() if secret else None
        self.open_paths = frozenset(open_paths)

    def allowed(self, scope: dict) -> bool:
        if self.secret is None or scope["type"] not in ("http", "websocket") or scope.get("path") in self.open_paths:
            return True
        given = next((value for name, value in scope.get("headers") or () if name == HEADER), b"")
        return hmac.compare_digest(given, self.secret)  # constant time

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if self.allowed(scope):
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        await send({"type": "http.response.start", "status": 403, "headers": [
            (b"content-type", b"text/plain; charset=utf-8"), (b"cache-control", b"no-store"),
            (b"content-length", str(len(REFUSED)).encode())]})
        await send({"type": "http.response.body", "body": REFUSED})


__all__ = ["HEADER", "OriginAuth"]
