"""Downloads of public files for DuckDB, with the guards of a public server.

DuckDB itself never reaches the network (see engine.py): the server downloads the file, and DuckDB reads the
local copy. Each download:

- is https only, on port 443, without user name or password in the address;
- resolves the host, and refuses it when any of its addresses is not a public one (private, loopback,
  link-local, metadata 169.254.169.254, carrier-grade NAT, multicast, reserved...), then connects to the address
  it checked (no second resolution that a DNS rebinding could change), with TLS verified for the host name;
- follows at most 5 redirections, each checked the same way;
- stops above `max_bytes` (Content-Length announced by HEAD or GET, then the bytes actually read) and after
  `timeout` seconds in all;
- is kept in a cache on disk for `ttl` seconds, whose size is bounded (least recently used out first).

Behind an HTTPS proxy (HTTPS_PROXY, a developer's machine), the proxy connects: the host is still resolved and
checked here, but the connection cannot be pinned to the checked address. The server on Cloud Run has no proxy.
"""

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import os
import re
import socket
import ssl
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import urljoin, urlparse

BLOCKED_HOSTS = {"metadata", "metadata.google.internal", "metadata.goog", "localhost"}
CHUNK = 64 * 1024
USER_AGENT = "open-data-analytics-mcp/1.0 (+https://github.com/unytics/open-data-analytics)"


class FetchError(ValueError):
    """A download refused or failed: its message is for the model."""


Resolver = Callable[[str, int], list[str]]


def system_resolver(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as error:
        raise FetchError(f"{host} cannot be resolved ({error.strerror or error})") from None
    return sorted({info[4][0] for info in infos})


def is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return bool(ip.is_global) and not (ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local
                                       or ip.is_private or ip.is_unspecified)


def check_url(url: str, resolver: Resolver = system_resolver) -> tuple[str, str, list[str]]:
    """(host, path with query, checked addresses) of an address the server may download. Raises FetchError."""
    if not isinstance(url, str) or len(url) > 2000:
        raise FetchError("A URL is text of at most 2000 characters.")
    parsed = urlparse(url.strip())
    if parsed.scheme != "https":
        raise FetchError(f"Only https:// addresses can be read (not {parsed.scheme or 'a relative path'}): {url[:120]}")
    if parsed.username or parsed.password:
        raise FetchError("A URL with a user name or a password is refused.")
    if parsed.port not in (None, 443):
        raise FetchError("Only the standard https port (443) is allowed.")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or host in BLOCKED_HOSTS or host.endswith((".internal", ".local", ".localhost")):
        raise FetchError(f"The host {host or '(none)'} is not a public one.")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    addresses = [str(literal)] if literal else resolver(host, 443)
    if not addresses:
        raise FetchError(f"{host} has no address.")
    for address in addresses:
        if not is_public(address):
            raise FetchError(f"{host} resolves to a private or reserved address: refused.")
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    return host, path, addresses


@dataclass
class Response:
    status: int
    headers: dict[str, str]
    body: Iterable[bytes]
    close: Callable[[], None]


def _proxy() -> tuple[str, int] | None:
    value = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if not value:
        return None
    parsed = urlparse(value if "://" in value else f"http://{value}")
    return parsed.hostname or "", parsed.port or 3128


def _ssl_context() -> ssl.SSLContext:
    cafile = os.environ.get("SSL_CERT_FILE") or os.environ.get("REQUESTS_CA_BUNDLE")
    return ssl.create_default_context(cafile=cafile if cafile and Path(cafile).exists() else None)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """An HTTPS connection to `address`, with TLS (SNI and certificate) for `host`."""

    def __init__(self, host: str, address: str, timeout: float, context: ssl.SSLContext) -> None:
        super().__init__(host, 443, timeout=timeout, context=context)
        self._address = address

    def connect(self) -> None:  # noqa: D102
        sock = socket.create_connection((self._address, 443), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def http_open(method: str, host: str, path: str, address: str, headers: dict[str, str], timeout: float) -> Response:
    """One request, no redirection followed."""
    context = _ssl_context()
    proxy = _proxy()
    if proxy:
        conn: http.client.HTTPSConnection = http.client.HTTPSConnection(proxy[0], proxy[1], timeout=timeout, context=context)
        conn.set_tunnel(host, 443)
    else:
        conn = _PinnedHTTPSConnection(host, address, timeout, context)
    try:
        conn.request(method, path, headers={"Host": host, **headers})
        raw = conn.getresponse()
    except (OSError, http.client.HTTPException, ssl.SSLError) as error:
        conn.close()
        raise FetchError(f"https://{host}{path[:80]} could not be read: {error}") from None

    def chunks():
        while True:
            data = raw.read(CHUNK)
            if not data:
                return
            yield data

    return Response(raw.status, {k.lower(): v for k, v in raw.getheaders()}, chunks(), conn.close)


Opener = Callable[[str, str, str, str, dict, float], Response]


@dataclass
class Fetched:
    url: str           # the address asked
    final_url: str     # after redirections
    path: Path         # the local copy
    size: int
    headers: dict[str, str]


def extension_of(url: str, fmt: str | None = None) -> str:
    """The extension of the local copy: the format given, else that of the URL path, else none."""
    if fmt in ("parquet", "csv", "tsv", "json", "csv.gz"):
        return "." + fmt
    path = urlparse(url).path.lower()
    match = re.search(r"\.(csv\.gz|tsv\.gz|json\.gz|parquet|csv|tsv|json|ndjson|jsonl|txt|gz)$", path)
    return "." + match.group(1) if match else ""


class Fetcher:
    def __init__(self, cache_dir: Path, *, max_bytes: int, timeout: float, ttl: float, max_cache_bytes: int,
                 resolver: Resolver = system_resolver, opener: Opener = http_open) -> None:
        self.cache_dir = Path(cache_dir) / "downloads"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.max_bytes = max_bytes
        self.timeout = timeout
        self.ttl = ttl
        self.max_cache_bytes = max_cache_bytes
        self.resolver = resolver
        self.opener = opener
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    def _lock(self, key: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())

    def _request(self, method: str, url: str, headers: dict[str, str], deadline: float) -> tuple[Response, str]:
        """The answer after the redirections, each address checked; and the final URL."""
        for _ in range(6):
            host, path, addresses = check_url(url, self.resolver)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise FetchError(f"Reading {url[:120]} took more than {self.timeout:.0f} s.")
            response = self.opener(method, host, path, addresses[0], headers, min(remaining, 30))
            if response.status in (301, 302, 303, 307, 308):
                location = response.headers.get("location")
                response.close()
                if not location:
                    raise FetchError(f"{url[:120]} redirects nowhere.")
                url = urljoin(url, location)
                continue
            return response, url
        raise FetchError(f"{url[:120]}: more than 5 redirections.")

    def head(self, url: str, origin: str | None = None) -> dict[str, str]:
        """The headers of a HEAD request (after redirections), {} when the server refuses HEAD."""
        headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity", **({"Origin": origin} if origin else {})}
        response, _ = self._request("HEAD", url, headers, time.monotonic() + self.timeout)
        response.close()
        return response.headers if response.status < 400 else {}

    def fetch(self, url: str, fmt: str | None = None) -> Fetched:
        """A local copy of `url`, from the cache when it is recent."""
        key = hashlib.sha256(url.encode()).hexdigest()[:32]
        target = self.cache_dir / f"{key}{extension_of(url, fmt)}"
        with self._lock(key):
            if target.exists() and time.time() - target.stat().st_mtime < self.ttl:
                os.utime(target, (time.time(), target.stat().st_mtime))  # recently used
                return Fetched(url, url, target, target.stat().st_size, {})
            deadline = time.monotonic() + self.timeout
            headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
            # HEAD first: a file announced too big is refused before any byte of it is read
            try:
                announced = self.head(url).get("content-length")
            except FetchError:
                raise
            except Exception:  # noqa: BLE001 - a server that does not answer HEAD: GET says
                announced = None
            self._check_size(url, announced)
            response, final = self._request("GET", url, headers, deadline)
            try:
                if response.status >= 400:
                    raise FetchError(f"{url[:120]} answers HTTP {response.status}.")
                self._check_size(url, response.headers.get("content-length"))
                if response.headers.get("content-encoding", "identity").lower() not in ("identity", ""):
                    raise FetchError(f"{url[:120]} is sent with Content-Encoding {response.headers['content-encoding']}.")
                partial = target.with_suffix(target.suffix + ".part")
                size = 0
                with open(partial, "wb") as out:
                    for chunk in response.body:
                        size += len(chunk)
                        if size > self.max_bytes:
                            out.close()
                            partial.unlink(missing_ok=True)
                            raise FetchError(f"{url[:120]} is larger than {self.max_bytes // 1_000_000} MB: refused.")
                        if time.monotonic() > deadline:
                            out.close()
                            partial.unlink(missing_ok=True)
                            raise FetchError(f"Reading {url[:120]} took more than {self.timeout:.0f} s.")
                        out.write(chunk)
                partial.replace(target)
            finally:
                response.close()
            self._evict()
            return Fetched(url, final, target, size, response.headers)

    def _check_size(self, url: str, value: str | None) -> None:
        if value and value.isdigit() and int(value) > self.max_bytes:
            raise FetchError(f"{url[:120]} is {int(value) / 1e6:.0f} MB, more than {self.max_bytes // 1_000_000} MB: refused.")

    def _evict(self) -> None:
        files = sorted((p for p in self.cache_dir.iterdir() if p.is_file()), key=lambda p: p.stat().st_atime, reverse=True)
        total = 0
        for path in files:
            total += path.stat().st_size
            if total > self.max_cache_bytes:
                path.unlink(missing_ok=True)
