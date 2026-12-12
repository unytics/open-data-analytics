"""Calls per client address, in memory: a public server without authentication, capped.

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
