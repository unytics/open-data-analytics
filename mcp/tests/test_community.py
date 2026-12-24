"""The community features of the gallery: the ArtifactStore (memory and Firestore over a fake transport) and the API
of /api/ (Turnstile simulated): no token no vote, one vote per fingerprint, reports and the hidden threshold."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from conftest import FakeWriter
from starlette.testclient import TestClient

from bi_components import Artifact as BIArtifact
from bi_components import ArtifactStore as VersionStore
from bi_components import FileSystemArtifactStore
from bi_components import __version__ as LIBRARY_VERSION

from oda_mcp import api
from oda_mcp.firestore import FirestoreArtifactStore, FirestoreRecords, decode, encode
from oda_mcp.repo import Repository
from oda_mcp.server import create_app
from oda_mcp.store import (DRAFT, PROPOSED, PUBLISHED, CompositeStore, GitHubPublisher, MemoryRecords, StoreUnavailable,
                           Version)

SITE = "https://opendata.unytics.io"
AID = sorted(Repository().artifacts)[0]


def content(n: int = 1) -> dict:
    return {"id": "x", "title": f"X {n}", "files": {"artifacts/x/dashboard.html": f"<p>{n}</p>"}, "branch": f"artifact/x-{n:07d}",
            "commit_message": "Add x", "pr_title": "Add dashboard: X", "pr_body": "body", "labels": ["artifact"]}


# --- the store --------------------------------------------------------------------------------------------------


def test_versions_are_numbered_immutable_and_proposed_as_a_pull_request():
    writer = FakeWriter()
    store = CompositeStore(MemoryRecords(), GitHubPublisher(writer))
    assert store.save_version("x", content(1)) == ("x", 1)
    assert store.save_version(None, content(2)) == ("x", 2)
    assert [v.n for v in store.list_versions("x")] == [1, 2] and store.get("x", 1).status == DRAFT
    pr = store.promote("x", 2)
    assert pr["html_url"].endswith("/pull/1") and writer.pull_requests[0]["labels"] == ["artifact"]
    assert store.get("x", 2).status == PROPOSED and store.get("x", 2).pr_url == pr["html_url"]
    assert store.promote("x", 2) == pr and len(writer.pull_requests) == 1, "the same content, the same pull request"
    assert store.get("x", 1).content == content(1), "version 1 is untouched"
    # The decision of the review: the published content is in Git, the version keeps its commit
    published = store.mark("x", 2, PUBLISHED, commit_sha="abc123")
    assert published.content is None and published.content_ref == "git:abc123" and published.commit_sha == "abc123"
    assert store.get("x").n == 2, "get without n: the published version"
    with pytest.raises(ValueError):
        store.mark("x", 1, "draft")
    with pytest.raises(ValueError):
        store.promote("x", 2)  # published: not a draft any more


def test_the_versions_are_an_artifact_store_of_bi_components(tmp_path):
    """MemoryRecords keeps its versions in a FileSystemArtifactStore: the page is the version's HTML, the status, the
    content and the pull request its metadata."""
    versions = FileSystemArtifactStore(tmp_path)
    store = CompositeStore(MemoryRecords(versions), GitHubPublisher(FakeWriter()))
    store.save_version("x", content(1), author="someone")
    saved = versions.get("x", 1)
    assert (saved.html, saved.title, saved.author) == ("<p>1</p>", "X 1", "someone")
    # BI Components (1.17.0+) records the version of its library with each version: that of the Python package
    # installed (mcp/requirements.txt), not BI_COMPONENTS_VERSION, the version the site loads from jsDelivr
    assert saved.metadata == {"status": DRAFT, "content": content(1), "library_version": LIBRARY_VERSION}
    assert (tmp_path / "x" / "1.json").exists()
    pr = store.promote("x", 1)
    assert versions.get("x", 1).metadata["pr_url"] == pr["html_url"] and versions.get("x", 1).metadata["status"] == PROPOSED
    store.mark("x", 1, PUBLISHED, commit_sha="abc123")
    assert versions.get("x", 1).metadata == {"status": PUBLISHED, "pr_url": pr["html_url"], "commit_sha": "abc123", "content_ref": "git:abc123",
                                             "library_version": LIBRARY_VERSION}
    assert isinstance(MemoryRecords().versions_store, FileSystemArtifactStore)


def test_one_vote_per_fingerprint_which_can_be_taken_back():
    store = CompositeStore(MemoryRecords())
    assert store.vote("x", "fp1") == (True, 1)
    assert store.vote("x", "fp1") == (True, 1), "a second vote of the same fingerprint changes nothing"
    assert store.vote("x", "fp2") == (True, 2)
    assert store.vote("x", "fp1", on=False) == (False, 1)
    assert store.vote("x", "fp1", on=False) == (False, 1)
    assert store.counts()["x"].votes == 1


def test_reports_hide_an_artifact_until_a_maintainer_decides():
    records = MemoryRecords()
    store = CompositeStore(records, report_threshold=3)
    with pytest.raises(ValueError):
        store.report("x", "fp1", "because")
    assert store.report("x", "fp1", "spam") == (True, 1)
    assert store.report("x", "fp1", "spam") == (False, 1), "one report per fingerprint"
    store.report("x", "fp2", "licence")
    assert not store.counts()["x"].hidden
    store.report("x", "fp3", "wrong-data")
    assert store.counts()["x"].hidden and store.counts()["x"].reports == 3
    records.moderate("x", "kept")
    assert not store.counts()["x"].hidden, "kept by a maintainer"
    records.moderate("x", "hidden")
    store2 = CompositeStore(MemoryRecords())
    store2.records.moderate("y", "hidden")  # type: ignore[attr-defined]
    assert store.counts()["x"].hidden and store2.counts()["y"].hidden


class Down(MemoryRecords):
    def add_version(self, *args, **kwargs):
        raise StoreUnavailable("down")

    def set_status(self, *args, **kwargs):
        raise StoreUnavailable("down")


def test_save_and_promote_work_when_the_database_is_down():
    writer = FakeWriter()
    store = CompositeStore(Down(), GitHubPublisher(writer))
    aid, n = store.save_version("x", content())
    assert store.last_error == "down"
    assert store.promote(aid, n)["html_url"].endswith("/pull/1")


# --- Firestore, over a fake transport ----------------------------------------------------------------------------


class FakeFirestore:
    """The answers of Firestore to the requests of FirestoreRecords: documents by name, preconditions, increments."""

    def __init__(self, database_exists: bool = True) -> None:
        self.docs: dict[str, dict] = {}
        self.requests: list[tuple[str, str, dict | None]] = []
        self.database_exists = database_exists

    def __call__(self, method, url, body, headers):
        assert headers["Authorization"] == "Bearer token"
        self.requests.append((method, url, body))
        if not self.database_exists:
            return 404, {"error": {"status": "NOT_FOUND", "message": "The database opendata does not exist for project p"}}
        path = url.split("/documents", 1)[1]
        if method == "POST" and path == ":commit":
            return self.commit(body["writes"])
        if method == "POST" and path == ":batchGet":
            return 200, [{"found": {"name": n, "fields": self.docs[n]}, "readTime": "t"} if n in self.docs
                         else {"missing": n, "readTime": "t"} for n in body["documents"]]
        name = url.split("/v1/", 1)[1].split("?")[0]
        if method == "GET" and name in self.docs:
            return 200, {"name": name, "fields": self.docs[name]}
        if method == "GET" and name.endswith("/artifacts"):
            return 200, {"documents": [{"name": k, "fields": v} for k, v in self.docs.items() if k.count("/") == 6]}
        if method == "GET" and name.endswith("/pending_sources"):
            return 200, {"documents": [{"name": k, "fields": v} for k, v in self.docs.items() if k.startswith(name + "/")]}
        if method == "DELETE":
            self.docs.pop(name, None)
            return 200, {}
        if method == "GET" and name.endswith("/versions"):
            return 200, {"documents": [{"name": k, "fields": v} for k, v in self.docs.items() if k.startswith(name + "/")]}
        return 404, {"error": {"status": "NOT_FOUND", "message": "no document"}}

    def commit(self, writes):
        for w in writes:
            name = w.get("delete") or w["update"]["name"]
            exists = w.get("currentDocument", {}).get("exists")
            if exists is False and name in self.docs:
                return 409, {"error": {"status": "ALREADY_EXISTS", "message": "exists"}}
            if exists is True and name not in self.docs:
                return 404, {"error": {"status": "NOT_FOUND", "message": "No document to update"}}
        results = []
        for w in writes:
            if "delete" in w:
                self.docs.pop(w["delete"], None)
                results.append({})
                continue
            doc = self.docs.setdefault(w["update"]["name"], {})
            doc.update(w["update"]["fields"])
            transformed = []
            for t in w.get("updateTransforms", []):
                value = int(doc.get(t["fieldPath"], {"integerValue": "0"})["integerValue"]) + int(t["increment"]["integerValue"])
                doc[t["fieldPath"]] = {"integerValue": str(value)}
                transformed.append({"integerValue": str(value)})
            results.append({"transformResults": transformed} if transformed else {})
        return 200, {"writeResults": results}


def test_values_round_trip():
    for value in ["a", 3, True, None]:
        assert decode(encode(value)) == value


def test_firestore_votes_are_one_commit_with_a_precondition():
    fake = FakeFirestore()
    records = FirestoreRecords("p", "opendata", token=lambda: "token", transport=fake)
    assert records.vote("x", "fp1", True) == (True, 1)
    method, url, body = fake.requests[-1]
    assert url.endswith("/projects/p/databases/opendata/documents:commit")
    assert body["writes"][0]["currentDocument"] == {"exists": False}
    assert body["writes"][1]["updateTransforms"] == [{"fieldPath": "votes", "increment": {"integerValue": "1"}}]
    assert records.vote("x", "fp1", True) == (True, 1), "the precondition fails: nothing counted twice"
    assert records.vote("x", "fp2", True) == (True, 2)
    assert records.vote("x", "fp2", False) == (False, 1)
    assert records.vote("x", "fp2", False) == (False, 1)
    assert records.report("x", "fp1", "spam") == (True, 1) and records.report("x", "fp1", "spam") == (False, 1)
    store = CompositeStore(records)
    assert store.counts()["x"].votes == 1 and store.counts()["x"].reports == 1
    assert store.save_version("x", content(1)) == ("x", 1) and store.save_version("x", content(2)) == ("x", 2)
    assert store.get("x", 2).content == content(2)
    assert isinstance(store.get("x", 1), Version)


def test_firestore_versions_are_an_artifact_store_on_the_same_documents():
    fake = FakeFirestore()
    records = FirestoreRecords("p", "opendata", token=lambda: "token", transport=fake)
    assert isinstance(records.versions_store, FirestoreArtifactStore) and isinstance(records.versions_store, VersionStore)
    store = CompositeStore(records, GitHubPublisher(FakeWriter()))
    assert store.save_version("x", content(1), author="someone") == ("x", 1)
    doc = fake.docs["projects/p/databases/opendata/documents/artifacts/x/versions/1"]
    # The fields FirestoreRecords always wrote, with the title of the version and the version of the library BI
    # Components records (metadata_json): the page is that of content_json, not stored twice
    assert sorted(doc) == ["author", "content_json", "created", "metadata_json", "n", "status", "title"]
    assert json.loads(decode(doc["metadata_json"])) == {"library_version": LIBRARY_VERSION}
    assert decode(doc["status"]) == DRAFT and json.loads(decode(doc["content_json"])) == content(1)
    saved = records.versions_store.get("x")
    assert (saved.version, saved.html, saved.title, saved.author) == (1, "<p>1</p>", "X 1", "someone")
    pr = store.promote("x", 1)
    assert decode(doc["pr_url"]) == pr["html_url"] and store.get("x", 1).status == PROPOSED
    published = store.mark("x", 1, PUBLISHED, commit_sha="abc123")
    assert published.content is None and published.content_ref == "git:abc123"
    assert decode(doc["content_json"]) is None and decode(doc["commit_sha"]) == "abc123"
    assert decode(fake.docs["projects/p/databases/opendata/documents/artifacts/x"]["published_version"]) == 1
    assert store.get("x").n == 1
    # Another page than that of its content, and metadata of another application: kept too
    other = records.versions_store.save(BIArtifact(html="<h1>x</h1>", title="Y", id="y", metadata={"status": DRAFT, "note": "a"}))
    library = {"library_version": LIBRARY_VERSION}
    assert records.versions_store.get("y", 1).html == "<h1>x</h1>" and records.versions_store.get("y").metadata == {"status": DRAFT, "note": "a", **library}
    assert other.version == 1 and records.versions_store.update_metadata("y", 1, {"note": None}).metadata == {"status": DRAFT, **library}
    assert records.versions_store.get("y", 1).metadata == {"status": DRAFT, **library} and records.versions_store.get("y", 1).title == "Y"
    # A version written before its title was kept with it: the title of the artifact
    del fake.docs["projects/p/databases/opendata/documents/artifacts/y/versions/1"]["title"]
    assert records.versions_store.get("y", 1).title == "Y"
    assert {summary.id: summary.version for summary in records.versions_store.list()} == {"x": 1, "y": 1}
    assert records.versions_store.delete("y") and records.versions_store.versions("y") == []


def test_firestore_voted_is_one_batch_get_of_the_vote_documents():
    fake = FakeFirestore()
    records = FirestoreRecords("p", "opendata", token=lambda: "token", transport=fake)
    records.vote("x", "fp-x", True)
    records.vote("z", "fp-z", True)
    records.vote("z", "fp-z", False)
    before = len(fake.requests)
    assert records.voted({"x": "fp-x", "y": "fp-y", "z": "fp-z", "w": "other"}) == {"x"}
    assert len(fake.requests) == before + 1, "one request for every artifact"
    method, url, body = fake.requests[-1]
    assert (method, url.rsplit("/", 1)[-1]) == ("POST", "documents:batchGet")
    assert body["documents"][0] == "projects/p/databases/opendata/documents/artifacts/x/votes/fp-x"
    assert body["mask"] == {"fieldPaths": ["created"]}
    assert CompositeStore(records).voted({}) == set() and len(fake.requests) == before + 1, "nothing to read: no request"


def test_a_missing_database_is_unavailable_not_an_empty_one():
    records = FirestoreRecords("p", "opendata", token=lambda: "token", transport=FakeFirestore(database_exists=False))
    with pytest.raises(StoreUnavailable):
        records.vote("x", "fp", True)
    with pytest.raises(StoreUnavailable):
        records.artifacts()


# --- the API -----------------------------------------------------------------------------------------------------


class Turnstile:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.ok = True

    def __call__(self, secret, token, remote):
        self.calls.append((secret, token, remote))
        action = token.split(":", 1)[1] if ":" in token else "vote"
        return {"success": self.ok and token.startswith("good"), "hostname": "opendata.unytics.io", "action": action}


@pytest.fixture
def community(settings):
    settings = replace(settings, turnstile_secret="secret-key", community_per_minute=1000)
    records = MemoryRecords()
    turnstile = Turnstile()
    app = create_app(settings, writer=FakeWriter(), store=CompositeStore(records, report_threshold=3), verifier=turnstile,
                     community_in_memory=True)
    client = TestClient(app, headers={"Origin": SITE, "User-Agent": "test-browser", "CF-Connecting-IP": "203.0.113.7"})
    return client, records, turnstile


def test_no_token_no_vote(community):
    client, records, turnstile = community
    for body in ({}, {"token": ""}, {"token": "bad"}):
        response = client.post(f"/api/artifacts/{AID}/vote", json=body)
        assert response.status_code == 403, body
    assert records.artifacts() == [], "nothing written"
    assert client.post(f"/api/artifacts/{AID}/vote", json={"token": "good:report"}).status_code == 403, "a token of another action"


def test_one_vote_per_reader_and_counts(community):
    client, records, turnstile = community
    url = f"/api/artifacts/{AID}/vote"
    assert client.post(url, json={"token": "good"}).json() == {"voted": True, "votes": 1}
    assert client.post(url, json={"token": "good"}).json() == {"voted": True, "votes": 1}, "the same reader again"
    other = client.post(url, json={"token": "good"}, headers={"User-Agent": "another-browser"})
    assert other.json() == {"voted": True, "votes": 2}
    assert client.post(url, json={"token": "good", "vote": False}).json() == {"voted": False, "votes": 1}
    counts = client.get("/api/counts")
    assert counts.status_code == 200 and counts.json()["artifacts"][AID] == {"votes": 1, "reports": 0, "hidden": False}
    assert counts.headers["cache-control"] == "no-store", "never kept by Cloudflare nor by browsers"
    assert counts.headers["access-control-allow-origin"] == SITE
    # The address goes to siteverify, never into the store
    assert turnstile.calls[0] == ("secret-key", "good", "203.0.113.7")
    stored = repr(records.__dict__)
    assert "203.0.113.7" not in stored and "test-browser" not in stored


def test_counts_say_which_dashboards_the_caller_voted_for(community):
    """`mine`: from the fingerprint of the caller (address and user agent), with no token; another reader has their own."""
    client, records, turnstile = community
    url = f"/api/artifacts/{AID}/vote"
    assert client.get("/api/counts").json()["mine"] == []
    assert client.post(url, json={"token": "good"}).json() == {"voted": True, "votes": 1}
    calls = len(turnstile.calls)
    counts = client.get("/api/counts")
    assert counts.json()["mine"] == [AID] and counts.json()["artifacts"][AID]["votes"] == 1
    assert len(turnstile.calls) == calls, "no challenge for a read"
    assert counts.headers["cache-control"] == "no-store"
    assert "store;dur=" in counts.headers["server-timing"] and "total;dur=" in counts.headers["server-timing"]
    assert client.get("/api/counts", headers={"User-Agent": "another-browser"}).json()["mine"] == []
    assert client.get("/api/counts", headers={"CF-Connecting-IP": "198.51.100.1"}).json()["mine"] == []
    assert client.post(url, json={"token": "good", "vote": False}).json() == {"voted": False, "votes": 0}
    assert client.get("/api/counts").json()["mine"] == []
    # Only published artifacts, whatever the store holds
    records.vote("not-published", api.fingerprint(api.fingerprint_key("secret-key"), "203.0.113.7", "test-browser", "not-published"), True)
    body = client.get("/api/counts").json()
    assert "not-published" not in body["mine"] and "not-published" not in body["artifacts"]


def test_counts_are_read_from_the_store_at_each_request(community):
    """No cache: a change the instance did not write itself (another instance, a maintainer) is in the next answer."""
    client, records, _ = community
    assert not hasattr(api, "COUNTS_CACHE_S")
    assert client.get("/api/counts").json()["artifacts"].get(AID, {}).get("votes", 0) == 0
    records.vote(AID, "written-by-another-instance", True)
    assert client.get("/api/counts").json()["artifacts"][AID]["votes"] == 1, "seen at once"
    records.vote(AID, "written-by-another-instance", False)
    assert client.get("/api/counts").json()["artifacts"][AID]["votes"] == 0
    records.moderate(AID, "hidden")
    assert client.get("/api/counts").json()["artifacts"][AID]["hidden"] is True


def test_reports_hide_the_artifact_in_counts(community):
    client, records, _ = community
    url = f"/api/artifacts/{AID}/report"
    assert client.post(url, json={"token": "good:report", "reason": "because"}).status_code == 400
    for i in range(3):
        response = client.post(url, json={"token": "good:report", "reason": "spam"}, headers={"User-Agent": f"browser-{i}"})
        assert response.status_code == 200 and response.json()["reports"] == i + 1
    assert client.get("/api/counts").json()["artifacts"][AID]["hidden"] is True
    records.moderate(AID, "kept")
    assert client.get("/api/counts").json()["artifacts"][AID]["hidden"] is False


def test_guards(community, settings):
    client, records, _ = community
    assert client.post("/api/artifacts/no-such-dashboard/vote", json={"token": "good"}).status_code == 404
    foreign = client.post(f"/api/artifacts/{AID}/vote", json={"token": "good"}, headers={"Origin": "https://evil.example"})
    assert foreign.status_code == 403 and "access-control-allow-origin" not in foreign.headers
    assert client.options(f"/api/artifacts/{AID}/vote").status_code == 204
    assert client.options(f"/api/artifacts/{AID}/vote", headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.post(f"/api/artifacts/{AID}/vote", content=b"x" * 5000).status_code == 413
    assert client.post(f"/api/artifacts/{AID}/vote", json={"token": "good", "vote": "yes"}).status_code == 400
    assert records.artifacts() == []


def test_rate_limit(settings):
    settings = replace(settings, turnstile_secret="s", community_per_minute=2)
    client = TestClient(create_app(settings, writer=FakeWriter(), store=CompositeStore(MemoryRecords()), verifier=Turnstile(),
                                   community_in_memory=True), headers={"Origin": SITE})
    codes = [client.post(f"/api/artifacts/{AID}/vote", json={"token": "good"}).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_off_without_turnstile_or_database(settings):
    client = TestClient(create_app(settings, writer=FakeWriter()))
    assert client.get("/api/counts").status_code == 503
    assert client.get("/api/counts").headers["cache-control"] == "no-store"
    assert client.post(f"/api/artifacts/{AID}/vote", json={"token": "good"}).status_code == 503
    assert client.get("/healthz").json()["community"] is False
    # A secret but no database: off too (a memory store would lose the votes)
    client = TestClient(create_app(replace(settings, turnstile_secret="s"), writer=FakeWriter()))
    assert client.get("/api/counts").status_code == 503


def test_the_fingerprint_is_salted_and_per_artifact():
    key = api.fingerprint_key("secret")
    a = api.fingerprint(key, "203.0.113.7", "ua", "x")
    assert a != api.fingerprint(key, "203.0.113.7", "ua", "y") != api.fingerprint(api.fingerprint_key("other"), "203.0.113.7", "ua", "x")
    assert "203" not in a and len(a) == 40


def test_firestore_pending_sources():
    from oda_mcp.firestore import FirestorePending
    from oda_mcp.pending import new_entry
    fake = FakeFirestore()
    store = FirestorePending("p", "opendata", token=lambda: "token", transport=fake)
    entry = new_entry("city-counts", {"title": "City counts", "columns": [{"name": "n"}]},
                      {"html_url": "https://github.com/o/r/pull/7", "number": 7}, "no CORS header")
    assert store.add(entry) is True
    assert store.add(entry) is False  # one document per id: the precondition refuses a second one
    [read] = store.entries()
    assert read == entry
    store.remove("city-counts")
    assert store.entries() == []
