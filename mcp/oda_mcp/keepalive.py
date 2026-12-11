"""HTTPS connections kept open between requests, for the fixed hosts the server calls on each vote or report
(Cloudflare siteverify, the Firestore REST API): a new connection costs a TCP and TLS handshake (tens of milliseconds
each time from Cloud Run); a kept one, nothing. Standard library only (http.client), thread-safe (the calls run in the
thread pool of Starlette). Never for an address given by a user: those go through fetch.py and its SSRF guards.

A connection idle longer than IDLE_S is closed rather than reused (servers close idle connections after a while). A
request sent on a reused connection that the server had already closed (the error comes before any answer) is sent
again once on a new connection: the callers (siteverify; Firestore commits with preconditions and reads) give the same
result when a request is repeated.
"""

from __future__ import annotations

import http.client
import ssl
import threading
import time
import urllib.parse

IDLE_S = 50.0
MAX_IDLE_PER_HOST = 8
# What a connection closed by the server while idle raises at the next request, before any answer
STALE = (http.client.RemoteDisconnected, http.client.BadStatusLine, ConnectionResetError, BrokenPipeError,
         ConnectionAbortedError)


class Response:
    def __init__(self, status: int, headers: dict[str, str], body: bytes) -> None:
        self.status, self.headers, self.body = status, headers, body


class Pool:
    def __init__(self, context: ssl.SSLContext | None = None, *, idle_s: float = IDLE_S) -> None:
        self._context = context
        self._idle_s = idle_s
        self._idle: dict[str, list[tuple[float, http.client.HTTPSConnection]]] = {}
        self._lock = threading.Lock()
        self.opened = 0  # connections opened (tests, logs)

    def _take(self, host: str, timeout: float) -> tuple[http.client.HTTPSConnection, bool]:
        with self._lock:
            idle = self._idle.get(host, [])
            while idle:
                at, connection = idle.pop()
                if time.monotonic() - at < self._idle_s:
                    connection.timeout = timeout
                    if connection.sock is not None:
                        connection.sock.settimeout(timeout)
                    return connection, True
                connection.close()
            self.opened += 1
        return http.client.HTTPSConnection(host, timeout=timeout, context=self._context or ssl.create_default_context()), False

    def _give_back(self, host: str, connection: http.client.HTTPSConnection) -> None:
        with self._lock:
            idle = self._idle.setdefault(host, [])
            if len(idle) < MAX_IDLE_PER_HOST:
                idle.append((time.monotonic(), connection))
                return
        connection.close()

    def request(self, method: str, url: str, body: bytes | None = None, headers: dict[str, str] | None = None,
                timeout: float = 10.0) -> Response:
        """One request; raises OSError (socket.timeout, ConnectionError, ssl.SSLError...) or http.client.HTTPException
        when no answer came."""
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            raise ValueError("keepalive: https URLs only")
        host = parts.netloc
        target = parts.path + (f"?{parts.query}" if parts.query else "")
        for attempt in (0, 1):
            connection, reused = self._take(host, timeout)
            try:
                connection.request(method, target, body=body, headers=headers or {})
                answer = connection.getresponse()
                data = answer.read()
            except STALE:
                connection.close()
                if reused and attempt == 0:
                    continue  # closed by the server while idle: once more on a new connection
                raise
            except (OSError, http.client.HTTPException):
                connection.close()
                raise
            if answer.will_close:
                connection.close()
            else:
                self._give_back(host, connection)
            return Response(answer.status, {k.lower(): v for k, v in answer.getheaders()}, data)
        raise ConnectionError("keepalive: unreachable")  # not reached

    def close(self) -> None:
        with self._lock:
            for idle in self._idle.values():
                for _, connection in idle:
                    connection.close()
            self._idle.clear()


__all__ = ["Pool", "Response", "IDLE_S"]
