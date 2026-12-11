"""The HTTP API of the community features of the gallery, on the same service as /mcp (the Cloudflare Worker forwards
https://opendata.unytics.io/api/ here):

    GET  /api/counts                      {artifacts: {id: {votes, reports, hidden}}, mine: [id], threshold}: the
                                          published artifacts only, and those the caller voted for (`mine`, from their
                                          fingerprint: no token needed for a read); read from the store at each
                                          request (no cache anywhere: the server is the single source of truth of the
                                          page), no-store; a header Server-Timing (store, total), also logged
    POST /api/artifacts/{id}/vote         {token, vote: true|false} -> {voted, votes}; vote false takes it back. The
                                          answer carries the new count (the page asks nothing else) and a header
                                          Server-Timing (verify: siteverify, store: Firestore, total), also logged
    POST /api/artifacts/{id}/report       {token, reason} -> {reported, reports}; reason from REPORT_REASONS

Every POST needs the answer of the Turnstile challenge of the page (`token`), checked here with Cloudflare
(siteverify) before anything is written: no token, no vote. A reader is a fingerprint: an HMAC of their address,
their user agent and the id of the artifact, keyed with a secret of the server (derived from the Turnstile secret key).
Neither the address nor the user agent is stored or logged; there is no cookie. One vote and one report per
fingerprint (ArtifactStore). Limits per address (in memory, per instance) on top. CORS: the gallery only; a POST
from another origin is refused.

The page keeps no vote state of its own: it shows /api/counts at load, then the answer of each POST.

Latency: siteverify and Firestore are called on HTTPS connections kept open between requests (keepalive.py), and the
access token of Firestore is kept until it expires (firestore.MetadataToken): a vote costs one call to siteverify and
one commit to Firestore (same region as Cloud Run, europe-west1), nothing else; /api/counts costs one list of the
artifacts and one batchGet of the vote documents of the caller, sent at the same time.
"""

from __future__ import annotations

import asyncio
import hashlib
import http.client
import hmac
import json
import logging
import time
import urllib.parse
from typing import Callable, Iterable

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from .config import Settings
from .keepalive import Pool
from .limits import ALL, Limiter, RateLimited, client_address
from .repo import ID_RE
from .store import REPORT_REASONS, ArtifactStore, StoreUnavailable

log = logging.getLogger("oda_mcp.api")
SITEVERIFY = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
MAX_BODY = 4096
NO_STORE = {"Cache-Control": "no-store"}

# (secret, token, remote address) -> the answer of siteverify ({success, hostname, action, ...})
Verifier = Callable[[str, str, str], dict]


_POOL = Pool()


def siteverify(secret: str, token: str, remote: str) -> dict:
    """The answer of Cloudflare for a token, on a connection kept open between votes (keepalive.py)."""
    data = urllib.parse.urlencode({"secret": secret, "response": token, "remoteip": remote}).encode()
    try:
        answer = _POOL.request("POST", SITEVERIFY, data, {"Content-Type": "application/x-www-form-urlencoded"})
        return json.loads(answer.body)
    except (OSError, http.client.HTTPException, ValueError) as error:
        log.warning("siteverify failed: %s", type(error).__name__)
        return {"success": False, "error-codes": ["unreachable"]}


def fingerprint_key(turnstile_secret: str) -> bytes:
    """The key of the fingerprints: derived from the Turnstile secret key (a secret of the server), never stored.
    A rotation of that key gives new fingerprints: readers may then vote again, once."""
    return hmac.new(turnstile_secret.encode(), b"oda-fingerprint-v1", hashlib.sha256).digest()


def fingerprint(key: bytes, address: str, user_agent: str, artifact_id: str) -> str:
    return hmac.new(key, f"{address}\n{user_agent}\n{artifact_id}".encode(), hashlib.sha256).hexdigest()[:40]


def routes(settings: Settings, store: ArtifactStore | None, published: Callable[[], Iterable[str]], *,
           verifier: Verifier = siteverify, limiter: Limiter | None = None) -> list[Route]:
    """The routes of /api/. Off (503, nothing written) without a store or a Turnstile secret key."""
    limiter = limiter or Limiter()
    origin = settings.site_origin
    hostname = urllib.parse.urlparse(origin).hostname
    ready = store is not None and bool(settings.turnstile_secret)
    key = fingerprint_key(settings.turnstile_secret) if settings.turnstile_secret else b""

    def reader(request: Request, aid: str) -> str:
        """The fingerprint of the caller for an artifact: their address and user agent, no token."""
        address = client_address(dict(request.headers), request.client.host if request.client else None)
        return fingerprint(key, address, request.headers.get("user-agent", ""), aid)

    def cors(request: Request, headers: dict[str, str] | None = None) -> dict[str, str]:
        out = {**(headers or {}), "Vary": "Origin"}
        if request.headers.get("origin") == origin:
            out["Access-Control-Allow-Origin"] = origin
        return out

    def answer(request: Request, body: dict, status: int = 200, headers: dict[str, str] | None = None) -> JSONResponse:
        return JSONResponse(body, status_code=status, headers=cors(request, headers or NO_STORE))

    def off(request: Request) -> JSONResponse:
        return answer(request, {"error": "The votes and reports of the gallery are not available on this server yet."}, 503)

    async def counts(request: Request) -> Response:
        """Read from the store at each request: the counts, and the artifacts the caller voted for (one batch read of
        their vote documents, at the same time as the counts). Nothing kept between requests."""
        if not ready:
            return off(request)
        started = time.perf_counter()
        ids = sorted(set(published()))
        fingerprints = {aid: reader(request, aid) for aid in ids}
        try:
            every, voted = await asyncio.gather(run_in_threadpool(store.counts),  # type: ignore[union-attr]
                                                run_in_threadpool(store.voted, fingerprints))  # type: ignore[union-attr]
        except StoreUnavailable as error:
            log.warning("counts: %s", error)
            return off(request)
        timing = {"store": (time.perf_counter() - started) * 1000}
        body = {"artifacts": {aid: {"votes": c.votes, "reports": c.reports, "hidden": c.hidden}
                              for aid, c in sorted(every.items()) if aid in fingerprints},
                "mine": sorted(set(voted) & set(ids)),
                "threshold": settings.report_threshold}
        return timed(request, "counts", timing, started, body)

    async def checked(request: Request, action: str, timing: dict[str, float]) -> tuple[str, dict] | JSONResponse:
        """The id and the body of a POST, once every guard passed; or the refusal. `timing` gets the duration of
        siteverify (verify, in ms)."""
        if not ready:
            return off(request)
        sent_from = request.headers.get("origin")
        if sent_from and sent_from != origin:
            return answer(request, {"error": "Only the gallery may vote or report."}, 403)
        address = client_address(dict(request.headers), request.client.host if request.client else None)
        try:
            limiter.hit("community", address, settings.community_per_minute, 60)
            limiter.hit("community", ALL, settings.community_per_minute_all, 60)
        except RateLimited as error:
            return answer(request, {"error": str(error)}, 429, {**NO_STORE, "Retry-After": "60"})
        aid = request.path_params["artifact_id"]
        if not ID_RE.match(aid) or aid not in set(published()):
            return answer(request, {"error": "No such dashboard in the gallery."}, 404)
        raw = await request.body()
        if len(raw) > MAX_BODY:
            return answer(request, {"error": "Body too large."}, 413)
        try:
            body = json.loads(raw or b"{}")
            assert isinstance(body, dict)
        except (ValueError, AssertionError):
            return answer(request, {"error": "A JSON object is expected."}, 400)
        token = body.get("token")
        if not isinstance(token, str) or not token or len(token) > 2048:
            return answer(request, {"error": "The challenge of the page (Turnstile) is missing."}, 403)
        started = time.perf_counter()
        result = await run_in_threadpool(verifier, settings.turnstile_secret, token, address)  # type: ignore[arg-type]
        timing["verify"] = (time.perf_counter() - started) * 1000
        if (not result.get("success") or (result.get("hostname") and result.get("hostname") != hostname)
                or (result.get("action") and result.get("action") != action)):
            return answer(request, {"error": "The challenge of the page (Turnstile) failed: reload the page and try again."}, 403)
        return reader(request, aid), body

    def timed(request: Request, what: str, timing: dict[str, float], started: float, body: dict) -> JSONResponse:
        """An answer with where its time went: Server-Timing (verify: siteverify, store: the database, total) and one
        line of log (durations only: no address, no fingerprint)."""
        timing["total"] = (time.perf_counter() - started) * 1000
        log.info("%s %s: %s", what, request.path_params.get("artifact_id", ""), ", ".join(f"{k} {v:.0f} ms" for k, v in timing.items()))
        return answer(request, body, headers={**NO_STORE, "Server-Timing": ", ".join(f"{k};dur={v:.1f}" for k, v in timing.items())})

    async def vote(request: Request) -> Response:
        started, timing = time.perf_counter(), {}
        guard = await checked(request, "vote", timing)
        if isinstance(guard, Response):
            return guard
        fp, body = guard
        on = body.get("vote", True)
        if not isinstance(on, bool):
            return answer(request, {"error": "vote is true or false."}, 400)
        started_store = time.perf_counter()
        try:
            voted, votes = await run_in_threadpool(store.vote, request.path_params["artifact_id"], fp, on)  # type: ignore[union-attr]
        except StoreUnavailable as error:
            log.warning("vote: %s", error)
            return off(request)
        timing["store"] = (time.perf_counter() - started_store) * 1000
        # The state committed by the transaction: the page shows it as it is, without asking /api/counts again
        return timed(request, "vote", timing, started, {"voted": voted, "votes": votes})

    async def report(request: Request) -> Response:
        started, timing = time.perf_counter(), {}
        guard = await checked(request, "report", timing)
        if isinstance(guard, Response):
            return guard
        fp, body = guard
        reason = body.get("reason")
        if reason not in REPORT_REASONS:
            return answer(request, {"error": f"reason is one of {', '.join(REPORT_REASONS)}."}, 400)
        started_store = time.perf_counter()
        try:
            new, reports = await run_in_threadpool(store.report, request.path_params["artifact_id"], fp, reason)  # type: ignore[union-attr]
        except StoreUnavailable as error:
            log.warning("report: %s", error)
            return off(request)
        timing["store"] = (time.perf_counter() - started_store) * 1000
        return timed(request, "report", timing, started, {"reported": True, "new": new, "reports": reports})

    async def preflight(request: Request) -> Response:
        headers = cors(request, {"Access-Control-Allow-Methods": "GET, POST", "Access-Control-Allow-Headers": "Content-Type",
                                 "Access-Control-Max-Age": "86400", **NO_STORE})
        return Response(status_code=204 if "Access-Control-Allow-Origin" in headers else 403, headers=headers)

    return [
        Route("/api/counts", counts, methods=["GET", "HEAD"]),
        Route("/api/artifacts/{artifact_id}/vote", vote, methods=["POST"]),
        Route("/api/artifacts/{artifact_id}/report", report, methods=["POST"]),
        Route("/api/{rest:path}", preflight, methods=["OPTIONS"]),
    ]
