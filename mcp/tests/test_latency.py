"""What makes a vote fast on the server: connections kept open (keepalive.py) to siteverify and Firestore, the token
of the metadata server kept until it expires, one commit per vote, and the new count in the answer (Server-Timing)."""

from __future__ import annotations

import http.client
import io
import json
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from conftest import FakeWriter
from starlette.testclient import TestClient
from test_community import AID, SITE, FakeFirestore, Turnstile

from oda_mcp import firestore, keepalive
from oda_mcp.firestore import FirestoreRecords, MetadataToken
from oda_mcp.server import create_app
from oda_mcp.store import CompositeStore


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"  # keep-alive, as siteverify and Firestore
    connections: set = set()

    def do_POST(self):  # noqa: N802
        Handler.connections.add(self.client_address)
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        body = json.dumps({"success": True}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def local(monkeypatch):
    """A local keep-alive server, reached as https://local/ (plain HTTP under HTTPSConnection, for the test)."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]

    class Plain(http.client.HTTPConnection):
        def __init__(self, host, timeout=None, context=None):
            super().__init__("127.0.0.1", port, timeout=timeout)

    monkeypatch.setattr(keepalive.http.client, "HTTPSConnection", Plain)
    Handler.connections = set()
    yield server
    server.shutdown()


def test_one_connection_for_many_requests(local):
    pool = keepalive.Pool()
    for _ in range(5):
        answer = pool.request("POST", "https://local/siteverify", b"x=1", {"Content-Type": "application/x-www-form-urlencoded"})
        assert answer.status == 200 and json.loads(answer.body) == {"success": True}
    assert pool.opened == 1 and len(Handler.connections) == 1, "no new TCP/TLS handshake after the first request"


def test_a_connection_closed_while_idle_is_replaced_once(local):
    pool = keepalive.Pool()
    pool.request("POST", "https://local/a", b"")
    for _, connection in pool._idle["local"]:
        connection.sock.close()  # what a server does to an idle connection, seen from here
        connection.sock = None
        connection.request = lambda *a, **k: (_ for _ in ()).throw(http.client.RemoteDisconnected("closed"))
    assert pool.request("POST", "https://local/a", b"").status == 200
    assert pool.opened == 2


def test_an_old_idle_connection_is_not_reused(local):
    pool = keepalive.Pool(idle_s=0)
    pool.request("POST", "https://local/a", b"")
    pool.request("POST", "https://local/a", b"")
    assert pool.opened == 2


def test_the_token_of_the_metadata_server_is_kept_until_it_expires(monkeypatch):
    calls = []

    def urlopen(request, timeout):
        calls.append(request.full_url)
        return io.BytesIO(json.dumps({"access_token": f"t{len(calls)}", "expires_in": 3599}).encode())

    monkeypatch.setattr(firestore.urllib.request, "urlopen", urlopen)
    token = MetadataToken()
    assert [token() for _ in range(10)] == ["t1"] * 10 and len(calls) == 1
    monkeypatch.setattr(firestore.time, "time", lambda: 10**12)  # an hour later and more
    assert token() == "t2" and len(calls) == 2


def test_a_vote_is_one_commit_and_its_answer_carries_the_count_and_the_timings(settings):
    fake = FakeFirestore()
    store = CompositeStore(FirestoreRecords("p", "opendata", token=lambda: "token", transport=fake))
    app = create_app(replace(settings, turnstile_secret="s", community_per_minute=1000), writer=FakeWriter(), store=store,
                     verifier=Turnstile(), community_in_memory=True)
    client = TestClient(app, headers={"Origin": SITE, "User-Agent": "ua", "CF-Connecting-IP": "203.0.113.7"})
    response = client.post(f"/api/artifacts/{AID}/vote", json={"token": "good"})
    assert response.json() == {"voted": True, "votes": 1}
    assert [m for m, _, _ in fake.requests] == ["POST"], "one commit, no read before or after"
    timing = dict(part.split(";dur=") for part in response.headers["server-timing"].split(", "))
    assert set(timing) == {"verify", "store", "total"} and all(float(v) >= 0 for v in timing.values())
    report = client.post(f"/api/artifacts/{AID}/report", json={"token": "good:report", "reason": "spam"})
    assert "store;dur=" in report.headers["server-timing"]
    assert client.post(f"/api/artifacts/{AID}/vote", json={"token": "bad"}).headers.get("server-timing") is None


def test_siteverify_goes_through_the_kept_connections(monkeypatch):
    seen = []

    class FakePool:
        def request(self, method, url, body, headers):
            seen.append((method, url))
            return keepalive.Response(200, {}, b'{"success": true, "hostname": "opendata.unytics.io"}')

    from oda_mcp import api
    monkeypatch.setattr(api, "_POOL", FakePool())
    assert api.siteverify("s", "t", "203.0.113.7")["success"] is True
    assert seen == [("POST", api.SITEVERIFY)]
    monkeypatch.setattr(api, "_POOL", type("Down", (), {"request": lambda *a: (_ for _ in ()).throw(ConnectionResetError())})())
    assert api.siteverify("s", "t", "x") == {"success": False, "error-codes": ["unreachable"]}

