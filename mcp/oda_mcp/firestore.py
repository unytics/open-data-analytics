"""FirestoreRecords: the records of the ArtifactStore (store.py) in Firestore, through its REST API (no client library:
kept-open HTTPS connections, keepalive.py, and the token of the runtime account, from the metadata server of Cloud Run).
Its versions are kept by FirestoreArtifactStore, an ArtifactStore of BI Components (`bi_components.store`) on the
same documents.

Documents (database ODA_FIRESTORE_DATABASE, `opendata`, created by Terraform in unytics/terraform):

    artifacts/{id}                      id, title, owner?, published_version, versions, votes, reports, moderation
    artifacts/{id}/versions/{n}         n, status, content_json (drafts, proposals), content_ref, author?, created,
                                        pr_url, commit_sha; html and metadata_json when they say more than that
    artifacts/{id}/votes/{fingerprint}  created
    artifacts/{id}/reports/{fingerprint} reason, created

A fingerprint is a salted hash (api.py): no address, no user agent, nothing that names a person is stored.

Each vote or report is ONE atomic commit of two writes: the document of the fingerprint, with the precondition that it
does not exist yet (or exists, to take a vote back), and the increment of the counter of the artifact. A second vote
of the same fingerprint fails the precondition and changes nothing: one vote per fingerprint, counters always equal to
the number of documents. Which artifacts a reader voted for (/api/counts, `mine`) is one batchGet of their vote
documents (their fingerprints are known: one per artifact), never a query on the fingerprint.
"""

from __future__ import annotations

import datetime as dt
import http.client
import json
import os
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

from bi_components import ArtifactStore as VersionStore
from bi_components import ArtifactVersion
from bi_components.store import check_id, new_id

from .keepalive import Pool
from .store import PUBLISHED, Artifact, StoredVersions, StoreUnavailable, Version, VersionConflict, now, page_of

API = "https://firestore.googleapis.com/v1"
METADATA = "http://metadata.google.internal/computeMetadata/v1"

BATCH_GET = 100  # documents per batchGet

# (method, url, body or None, headers) -> (status, parsed JSON or None)
Transport = Callable[[str, str, dict | None, dict], tuple[int, Any]]


def _context() -> ssl.SSLContext:
    cafile = os.environ.get("SSL_CERT_FILE") or os.environ.get("REQUESTS_CA_BUNDLE")
    return ssl.create_default_context(cafile=cafile if cafile and Path(cafile).exists() else None)


_POOL = Pool(_context())


def urllib_transport(method: str, url: str, body: dict | None, headers: dict) -> tuple[int, Any]:
    """One call of the REST API, on a connection kept open between calls (keepalive.py): no TCP and TLS handshake
    with firestore.googleapis.com on each vote."""
    data = json.dumps(body).encode() if body is not None else None
    try:
        answer = _POOL.request(method, url, data, {**headers, **({"Content-Type": "application/json"} if data is not None else {})})
    except (OSError, http.client.HTTPException) as error:
        raise StoreUnavailable(f"Firestore cannot be reached: {type(error).__name__}") from None
    try:
        return answer.status, json.loads(answer.body) if answer.body else None
    except ValueError:
        return answer.status, None


class MetadataToken:
    """The access token of the runtime account (Cloud Run metadata server), kept until a minute before it expires
    (about an hour): one call to the metadata server per hour and instance, none on a vote."""

    def __init__(self) -> None:
        self._token: str | None = None
        self._expires = 0.0
        self._lock = threading.Lock()

    def __call__(self) -> str:
        with self._lock:
            if not self._token or time.time() > self._expires - 60:
                request = urllib.request.Request(f"{METADATA}/instance/service-accounts/default/token",
                                                 headers={"Metadata-Flavor": "Google"})
                try:
                    with urllib.request.urlopen(request, timeout=5) as response:
                        answer = json.load(response)
                except (urllib.error.URLError, OSError, ValueError) as error:
                    raise StoreUnavailable(f"no token for Firestore (metadata server): {error}") from None
                self._token, self._expires = answer["access_token"], time.time() + int(answer.get("expires_in", 300))
            return self._token


def metadata_project() -> str | None:
    request = urllib.request.Request(f"{METADATA}/project/project-id", headers={"Metadata-Flavor": "Google"})
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.read().decode().strip() or None
    except (urllib.error.URLError, OSError):
        return None


# --- values -----------------------------------------------------------------------------------------------------


def encode(value: Any) -> dict:
    if value is None:
        return {"nullValue": None}
    if isinstance(value, bool):
        return {"booleanValue": value}
    if isinstance(value, int):
        return {"integerValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, dt.datetime):
        return {"timestampValue": value.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")}
    if isinstance(value, str):
        return {"stringValue": value}
    raise TypeError(f"cannot store {type(value).__name__}")


def decode(value: dict) -> Any:
    kind, raw = next(iter(value.items()))
    if kind == "integerValue":
        return int(raw)
    if kind == "timestampValue":
        return dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if kind in ("stringValue", "booleanValue", "doubleValue"):
        return raw
    return None


def fields_of(document: dict | None) -> dict[str, Any]:
    return {k: decode(v) for k, v in ((document or {}).get("fields") or {}).items()}


def _error(answer: Any) -> dict:
    if isinstance(answer, list) and answer and isinstance(answer[0], dict):
        answer = answer[0]
    return answer.get("error") or {} if isinstance(answer, dict) else {}


class _Firestore:
    def __init__(self, project: str, database: str, *, token: Callable[[], str] | None = None,
                 transport: Transport = urllib_transport) -> None:
        self.root = f"projects/{project}/databases/{database}/documents"
        self._token = token or MetadataToken()
        self._transport = transport

    # --- HTTP ---

    def _call(self, method: str, path: str, body: dict | None = None, *, ok: tuple[int, ...] = (200,)) -> tuple[int, Any]:
        status, answer = self._transport(method, f"{API}/{path}", body, {"Authorization": f"Bearer {self._token()}"})
        error = _error(answer)
        kind, message = str(error.get("status", "")), str(error.get("message", ""))
        # A missing database is also a 404: never taken for a missing document
        missing_database = status == 404 and "database" in message.lower()
        if status in ok and not missing_database:
            return status, answer
        if status in (400, 409) and kind in ("ALREADY_EXISTS", "FAILED_PRECONDITION"):
            return status, answer
        raise StoreUnavailable(f"Firestore answered {status} ({kind or 'no detail'}) to {method} "
                               f"{path.split('?')[0].split('/documents')[-1] or '/'}")

    def _name(self, *parts: str) -> str:
        return "/".join([self.root, *(urllib.parse.quote(p, safe="") for p in parts)])

    def _get(self, *parts: str) -> dict | None:
        status, answer = self._call("GET", self._name(*parts), ok=(200, 404))
        return answer if status == 200 else None

    def _commit(self, writes: list[dict]) -> tuple[bool, dict]:
        """One atomic commit; (False, answer) when a precondition failed (nothing written)."""
        status, answer = self._call("POST", f"{self.root}:commit", {"writes": writes}, ok=(200, 404))
        return status == 200, answer or {}

    def _counter(self, artifact_id: str, field: str, delta: int, extra: dict[str, Any] | None = None) -> dict:
        values = {"id": artifact_id, **(extra or {})}
        return {"update": {"name": self._name("artifacts", artifact_id), "fields": {k: encode(v) for k, v in values.items()}},
                "updateMask": {"fieldPaths": sorted(values)},
                "updateTransforms": [{"fieldPath": field, "increment": {"integerValue": str(delta)}}]}

    @staticmethod
    def _increment_result(answer: dict) -> int:
        results = answer.get("writeResults") or []
        transformed = (results[-1].get("transformResults") or [{}]) if results else [{}]
        return int(decode(transformed[0]) or 0) if transformed[0] else 0

    def _count(self, artifact_id: str, field: str) -> int:
        return int(fields_of(self._get("artifacts", artifact_id)).get(field) or 0)


# The fields of a version document that hold its metadata (the rest of it is in metadata_json)
_FIELDS = ("status", "content_ref", "pr_url", "commit_sha")


class FirestoreArtifactStore(_Firestore, VersionStore):
    """The versions of the artifacts, an ArtifactStore of BI Components, in artifacts/{id}/versions/{n}: the
    documents FirestoreRecords always wrote. The metadata `content` is content_json, `status`, `content_ref`, `pr_url`
    and `commit_sha` are fields, any other key is in metadata_json. The page of a version is artifacts/<id>/dashboard.html
    of its content: stored apart (html) only when it is another. A version number is taken with the precondition that
    its document does not exist, in the same commit as the counter `versions` of the artifact (and its title)."""

    def _fields(self, metadata: dict) -> dict[str, Any]:
        rest = {k: v for k, v in metadata.items() if k not in (*_FIELDS, "content")}
        return {**{k: metadata.get(k) for k in _FIELDS if k in metadata},
                "content_json": json.dumps(metadata["content"], ensure_ascii=False) if metadata.get("content") is not None else None,
                "metadata_json": json.dumps(rest, ensure_ascii=False) if rest else None}

    def save(self, html: str, *, title: str, artifact_id: str | None = None, author: str | None = None,
             metadata: dict | None = None) -> ArtifactVersion:
        artifact_id = check_id(artifact_id) if artifact_id is not None else new_id()
        metadata = {"status": "draft", **(metadata or {})}
        for _ in range(5):
            n = self._count(artifact_id, "versions") + 1
            created = now()
            version = {"n": n, **{k: v for k, v in self._fields(metadata).items() if v is not None}, "author": author, "created": created}
            if html != page_of(artifact_id, metadata.get("content")):
                version["html"] = html
            done, _ = self._commit([
                {"update": {"name": self._name("artifacts", artifact_id, "versions", str(n)),
                            "fields": {k: encode(v) for k, v in version.items()}},
                 "currentDocument": {"exists": False}},
                self._counter(artifact_id, "versions", 1, {"title": title} if title else None),
            ])
            if done:
                return ArtifactVersion(artifact_id, n, title, html, author,
                                       created.astimezone(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"), metadata)
        raise VersionConflict(f"{artifact_id}: could not take a version number")

    def _saved(self, artifact_id: str, document: dict, title: str = "") -> ArtifactVersion:
        f = fields_of(document)
        metadata: dict[str, Any] = json.loads(f["metadata_json"]) if f.get("metadata_json") else {}
        metadata.update({k: f[k] for k in _FIELDS if f.get(k) is not None})
        if f.get("content_json"):
            metadata["content"] = json.loads(f["content_json"])
        created = f.get("created")
        created_at = created.astimezone(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z") if isinstance(created, dt.datetime) else ""
        return ArtifactVersion(artifact_id, int(f["n"]), title, f.get("html") or page_of(artifact_id, metadata.get("content")),
                               f.get("author"), created_at, metadata)

    def get(self, artifact_id: str, version: int | None = None) -> ArtifactVersion | None:
        artifact = fields_of(self._get("artifacts", check_id(artifact_id)))
        if version is None:
            version = int(artifact.get("versions") or 0)
        if not isinstance(version, int) or version < 1:
            return None
        document = self._get("artifacts", artifact_id, "versions", str(version))
        return self._saved(artifact_id, document, artifact.get("title") or "") if document else None

    def versions(self, artifact_id: str) -> list[ArtifactVersion]:
        status, answer = self._call("GET", self._name("artifacts", check_id(artifact_id), "versions") + "?pageSize=300", ok=(200, 404))
        answer = answer if status == 200 else None  # no version: an empty collection
        return sorted((self._saved(artifact_id, d) for d in (answer or {}).get("documents", [])), key=lambda v: v.version)

    def list(self) -> list[ArtifactVersion]:
        _, answer = self._call("GET", f"{self._name('artifacts')}?pageSize=300&mask.fieldPaths=id")
        found = [self.get(d["name"].rsplit("/", 1)[-1]) for d in (answer or {}).get("documents", [])]
        return sorted((v for v in found if v is not None), key=lambda v: v.created_at, reverse=True)

    def update_metadata(self, artifact_id: str, version: int, changes: dict) -> ArtifactVersion:
        current = self.get(artifact_id, version)
        if current is None:
            raise KeyError(f"{artifact_id} has no version {version}")
        metadata = {k: v for k, v in {**current.metadata, **changes}.items() if v is not None}
        values = self._fields(metadata)
        values.update({k: None for k in _FIELDS if k in changes and changes[k] is None})
        done, _ = self._commit([{"update": {"name": self._name("artifacts", artifact_id, "versions", str(version)),
                                            "fields": {k: encode(v) for k, v in values.items()}},
                                 "updateMask": {"fieldPaths": sorted(values)}, "currentDocument": {"exists": True}}])
        if not done:
            raise KeyError(f"{artifact_id} has no version {version}")
        return ArtifactVersion(current.id, current.version, current.title, current.html, current.author, current.created_at, metadata)

    def delete(self, artifact_id: str) -> bool:
        """Deletes the versions (the votes and reports of the artifact stay)."""
        versions = self.versions(artifact_id)
        if versions:
            self._commit([{"delete": self._name("artifacts", artifact_id, "versions", str(v.version))} for v in versions])
        return bool(versions)


class FirestoreRecords(_Firestore, StoredVersions):
    def __init__(self, project: str, database: str, *, token: Callable[[], str] | None = None,
                 transport: Transport = urllib_transport) -> None:
        super().__init__(project, database, token=token, transport=transport)
        self.versions_store = FirestoreArtifactStore(project, database, token=self._token, transport=transport)

    # --- Records ---

    def add_version(self, artifact_id: str, content: dict, author: str | None, title: str) -> int:
        return self._save_version(artifact_id, content, author, title)

    def artifact(self, artifact_id: str) -> Artifact | None:
        document = self._get("artifacts", artifact_id)
        return self._artifact(document) if document else None

    @staticmethod
    def _artifact(document: dict) -> Artifact:
        f = fields_of(document)
        return Artifact(f.get("id") or document["name"].rsplit("/", 1)[-1], f.get("owner"), f.get("title") or "",
                        f.get("published_version"), int(f.get("votes") or 0), int(f.get("reports") or 0),
                        f.get("moderation") or "")

    def set_status(self, artifact_id: str, n: int, status: str, *, pr_url: str | None = None,
                   commit_sha: str | None = None) -> Version:
        updated = self._set_status(artifact_id, n, status, pr_url, commit_sha)
        if status == PUBLISHED:
            self._commit([{"update": {"name": self._name("artifacts", artifact_id), "fields": {"published_version": encode(n)}},
                           "updateMask": {"fieldPaths": ["published_version"]}}])
        return updated

    def vote(self, artifact_id: str, fingerprint: str, on: bool) -> tuple[bool, int]:
        doc = self._name("artifacts", artifact_id, "votes", fingerprint)
        first = ({"update": {"name": doc, "fields": {"created": encode(now())}}, "currentDocument": {"exists": False}}
                 if on else {"delete": doc, "currentDocument": {"exists": True}})
        done, answer = self._commit([first, self._counter(artifact_id, "votes", 1 if on else -1)])
        if done:
            return on, self._increment_result(answer)
        return on, self._count(artifact_id, "votes")  # already as asked: nothing changed

    def report(self, artifact_id: str, fingerprint: str, reason: str) -> tuple[bool, int]:
        doc = self._name("artifacts", artifact_id, "reports", fingerprint)
        done, answer = self._commit([
            {"update": {"name": doc, "fields": {"reason": encode(reason), "created": encode(now())}},
             "currentDocument": {"exists": False}},
            self._counter(artifact_id, "reports", 1),
        ])
        if done:
            return True, self._increment_result(answer)
        return False, self._count(artifact_id, "reports")

    def voted(self, fingerprints: dict[str, str]) -> set[str]:
        """The artifacts whose vote document of the reader exists: one batchGet (by BATCH_GET documents), whatever the
        number of artifacts, the field `created` only."""
        names = {self._name("artifacts", aid, "votes", fp): aid for aid, fp in fingerprints.items()}
        found: set[str] = set()
        every = list(names)
        for start in range(0, len(every), BATCH_GET):
            _, answer = self._call("POST", f"{self.root}:batchGet",
                                   {"documents": every[start:start + BATCH_GET], "mask": {"fieldPaths": ["created"]}})
            for item in answer if isinstance(answer, list) else []:
                name = (item.get("found") or {}).get("name")
                if name in names:
                    found.add(names[name])
        return found

    def artifacts(self) -> list[Artifact]:
        mask = "&".join(f"mask.fieldPaths={f}" for f in ("id", "votes", "reports", "moderation", "title", "published_version"))
        found: list[Artifact] = []
        token = ""
        for _ in range(20):
            _, answer = self._call("GET", f"{self._name('artifacts')}?pageSize=300&{mask}"
                                   + (f"&pageToken={urllib.parse.quote(token)}" if token else ""))
            found += [self._artifact(d) for d in (answer or {}).get("documents", [])]
            token = (answer or {}).get("nextPageToken") or ""
            if not token:
                break
        return found
