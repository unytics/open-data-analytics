"""ArtifactStore: the life of an artifact of the gallery, behind one interface with neutral names (no word of the
gallery in it). Its versions are kept by an ArtifactStore of BI Components (`bi_components.store`): immutable versions
numbered from 1, with a metadata that may change; this module adds the gallery's part on top of it: the status of a
version and its pull request (in that metadata), the votes, the reports and the moderation.

    save_version(artifact_id | None, content) -> (artifact_id, n)   a new immutable version, status draft
    list_versions(artifact_id) -> [Version]                         oldest first
    get(artifact_id, n=None) -> Version | None                      n=None: the published version (else the last one)
    promote(artifact_id, n) -> pull request                         proposes the version for review: status proposed
    mark(artifact_id, n, published | rejected, commit_sha=None)     the decision of the review
    vote(artifact_id, fingerprint, on=True) -> (voted, votes)       one vote per fingerprint, which can be taken back
    report(artifact_id, fingerprint, reason) -> (new, reports)      one report per fingerprint
    counts() -> {artifact_id: Counts}                               votes, reports and whether it is hidden
    voted({artifact_id: fingerprint}) -> {artifact_id}              those this reader voted for (one batch read)

Model:
- Artifact {id, owner?, title, published_version, votes, reports, moderation};
- Version {artifact_id, n (immutable, 1, 2...), content or content_ref, author?, created, status
  draft -> proposed -> published | rejected, pr_url, commit_sha}.
Votes and reports belong to the artifact, not to a version.

One source of truth per state: drafts and proposals live in the database (their content with them); the published
content lives in Git (the version keeps its commit_sha and a reference, content_ref, not a copy).

A version of BI Components (`bi_components.Artifact`, once saved) holds the page (`html`: the fragment of
artifacts/<id>/dashboard.html) and, in its metadata, the `status`, the `content` (what save_artifact prepared: files,
branch, pull request), `content_ref`, `pr_url` and `commit_sha`: `version_of` reads it as a `Version`.

Implementations:
- `CompositeStore(records, publisher)`: the records (versions, votes, reports, counts) in a `Records` backend, the
  content proposed as a pull request by a `Publisher` (`GitHubPublisher`: GitHubWriter, which never merges);
- `MemoryRecords`: votes and reports in memory, versions in a `FileSystemArtifactStore` of BI Components (a temporary
  folder by default: the tests; and the server when no database is configured: save_artifact then works as before,
  its versions are only kept for the life of the instance);
- `FirestoreRecords` (firestore.py): Firestore, the database of the server on Cloud Run; its versions in
  `FirestoreArtifactStore`, an ArtifactStore of BI Components on the same documents.

Moderation: an artifact with REPORT_THRESHOLD reports or more is `hidden` in counts() until a maintainer decides:
`moderation: "kept"` on its document (shown again, whatever the reports) or `"hidden"` (hidden whatever the reports).
See README.md, "Community".
"""

from __future__ import annotations

import datetime as dt
import tempfile
import threading
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from bi_components import ArtifactStore as VersionStore
from bi_components import Artifact as BIArtifact
from bi_components import FileSystemArtifactStore

DRAFT, PROPOSED, PUBLISHED, REJECTED = "draft", "proposed", "published", "rejected"
DECISIONS = (PUBLISHED, REJECTED)
REPORT_THRESHOLD = 3
# The reasons a reader may give for a report (the buttons of the gallery say the same)
REPORT_REASONS = ("wrong-data", "licence", "personal-data", "offensive", "spam", "other")


class StoreUnavailable(RuntimeError):
    """The database cannot be reached or refuses the account (not configured yet, down...): never the caller's fault."""


class VersionConflict(RuntimeError):
    """Two writers took the same version number at the same time: try again."""


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


@dataclass(frozen=True)
class Version:
    artifact_id: str
    n: int
    status: str = DRAFT
    content: dict | None = None        # drafts and proposals; None once published (the content is in Git)
    content_ref: str | None = None     # once published: git:<commit_sha>
    author: str | None = None
    created: dt.datetime = field(default_factory=now)
    pr_url: str | None = None
    commit_sha: str | None = None


@dataclass(frozen=True)
class Artifact:
    id: str
    owner: str | None = None
    title: str = ""
    published_version: int | None = None
    votes: int = 0
    reports: int = 0
    moderation: str = ""               # "" (the reports decide), "kept" or "hidden": the decision of a maintainer


@dataclass(frozen=True)
class Counts:
    votes: int
    reports: int
    hidden: bool


def is_hidden(reports: int, moderation: str, threshold: int = REPORT_THRESHOLD) -> bool:
    if moderation == "kept":
        return False
    return moderation == "hidden" or reports >= threshold


class ArtifactStore(Protocol):
    def save_version(self, artifact_id: str | None, content: dict, *, author: str | None = None) -> tuple[str, int]: ...
    def list_versions(self, artifact_id: str) -> list[Version]: ...
    def get(self, artifact_id: str, n: int | None = None) -> Version | None: ...
    def promote(self, artifact_id: str, n: int) -> dict: ...
    def mark(self, artifact_id: str, n: int, status: str, commit_sha: str | None = None) -> Version: ...
    def vote(self, artifact_id: str, fingerprint: str, on: bool = True) -> tuple[bool, int]: ...
    def report(self, artifact_id: str, fingerprint: str, reason: str) -> tuple[bool, int]: ...
    def counts(self) -> dict[str, Counts]: ...
    def voted(self, fingerprints: dict[str, str]) -> set[str]: ...


class Records(Protocol):
    """What a database keeps: versions, votes, reports. No content is published from here."""

    def add_version(self, artifact_id: str, content: dict, author: str | None, title: str) -> int: ...
    def versions(self, artifact_id: str) -> list[Version]: ...
    def version(self, artifact_id: str, n: int) -> Version | None: ...
    def artifact(self, artifact_id: str) -> Artifact | None: ...
    def set_status(self, artifact_id: str, n: int, status: str, *, pr_url: str | None = None,
                   commit_sha: str | None = None) -> Version: ...
    def vote(self, artifact_id: str, fingerprint: str, on: bool) -> tuple[bool, int]: ...
    def report(self, artifact_id: str, fingerprint: str, reason: str) -> tuple[bool, int]: ...
    def artifacts(self) -> list[Artifact]: ...
    def voted(self, fingerprints: dict[str, str]) -> set[str]: ...


class Publisher(Protocol):
    def publish(self, artifact_id: str, version: Version) -> dict: ...


def _title(content: dict) -> str:
    return str(content.get("title") or "")[:200]


# --- versions, in an ArtifactStore of BI Components ---------------------------------------------------------------

def page_of(artifact_id: str, content: dict | None) -> str:
    """The page a version proposes: artifacts/<id>/dashboard.html of its files ("" when it has none)."""
    return str(((content or {}).get("files") or {}).get(f"artifacts/{artifact_id}/dashboard.html") or "")


def _datetime(value: str) -> dt.datetime:
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return now()


def version_of(saved: BIArtifact) -> Version:
    """A version of the gallery, from a version of BI Components and its metadata."""
    m = saved.metadata
    return Version(saved.id, saved.version, m.get("status") or DRAFT, m.get("content"), m.get("content_ref"), saved.author,
                   _datetime(saved.created_at), m.get("pr_url"), m.get("commit_sha"))


def status_changes(status: str, pr_url: str | None = None, commit_sha: str | None = None) -> dict[str, Any]:
    """What a change of status writes in the metadata of a version: once published, its content is in Git (the version
    keeps a reference, not a copy)."""
    changes: dict[str, Any] = {"status": status}
    if pr_url:
        changes["pr_url"] = pr_url
    if commit_sha:
        changes["commit_sha"] = commit_sha
    if status == PUBLISHED:
        changes.update(content=None, content_ref=f"git:{commit_sha}" if commit_sha else "git")
    return changes


class StoredVersions:
    """The versions of `Records`, kept by `self.versions_store`, an ArtifactStore of BI Components."""

    versions_store: VersionStore

    def _save_version(self, artifact_id: str, content: dict, author: str | None, title: str) -> int:
        saved = self.versions_store.save(BIArtifact(html=page_of(artifact_id, content), title=title, id=artifact_id, author=author,
                                                    metadata={"status": DRAFT, "content": dict(content)}))
        return saved.version

    def versions(self, artifact_id: str) -> list[Version]:
        return [version_of(saved) for saved in self.versions_store.versions(artifact_id)]

    def version(self, artifact_id: str, n: int) -> Version | None:
        saved = self.versions_store.get(artifact_id, n)
        return version_of(saved) if saved else None

    def _set_status(self, artifact_id: str, n: int, status: str, pr_url: str | None, commit_sha: str | None) -> Version:
        """Raises KeyError when there is no such version."""
        return version_of(self.versions_store.update_metadata(artifact_id, n, status_changes(status, pr_url, commit_sha)))


class MemoryRecords(StoredVersions):
    """Votes and reports in memory, behind one lock, and versions in `versions` (a FileSystemArtifactStore of BI
    Components in a temporary folder by default): the tests, and a server without database."""

    def __init__(self, versions: VersionStore | None = None) -> None:
        self._lock = threading.Lock()
        self.versions_store = versions if versions is not None else FileSystemArtifactStore(tempfile.mkdtemp(prefix="oda-versions-"))
        self._artifacts: dict[str, Artifact] = {}
        self._votes: dict[str, set[str]] = {}
        self._reports: dict[str, dict[str, str]] = {}

    def _artifact(self, artifact_id: str) -> Artifact:
        return self._artifacts.setdefault(artifact_id, Artifact(artifact_id))

    def add_version(self, artifact_id: str, content: dict, author: str | None, title: str) -> int:
        n = self._save_version(artifact_id, content, author, title)
        with self._lock:
            self._artifacts[artifact_id] = replace(self._artifact(artifact_id), title=title or self._artifact(artifact_id).title)
        return n

    def artifact(self, artifact_id: str) -> Artifact | None:
        return self._artifacts.get(artifact_id)

    def set_status(self, artifact_id: str, n: int, status: str, *, pr_url: str | None = None,
                   commit_sha: str | None = None) -> Version:
        updated = self._set_status(artifact_id, n, status, pr_url, commit_sha)
        if status == PUBLISHED:
            with self._lock:
                self._artifacts[artifact_id] = replace(self._artifact(artifact_id), published_version=n)
        return updated

    def vote(self, artifact_id: str, fingerprint: str, on: bool) -> tuple[bool, int]:
        with self._lock:
            voters = self._votes.setdefault(artifact_id, set())
            (voters.add if on else voters.discard)(fingerprint)
            self._artifacts[artifact_id] = replace(self._artifact(artifact_id), votes=len(voters))
            return fingerprint in voters, len(voters)

    def report(self, artifact_id: str, fingerprint: str, reason: str) -> tuple[bool, int]:
        with self._lock:
            reports = self._reports.setdefault(artifact_id, {})
            new = fingerprint not in reports
            if new:
                reports[fingerprint] = reason
            self._artifacts[artifact_id] = replace(self._artifact(artifact_id), reports=len(reports))
            return new, len(reports)

    def voted(self, fingerprints: dict[str, str]) -> set[str]:
        with self._lock:
            return {aid for aid, fp in fingerprints.items() if fp in self._votes.get(aid, set())}

    def moderate(self, artifact_id: str, moderation: str) -> None:
        """What a maintainer does by hand on the database (tests)."""
        with self._lock:
            self._artifacts[artifact_id] = replace(self._artifact(artifact_id), moderation=moderation)

    def artifacts(self) -> list[Artifact]:
        return list(self._artifacts.values())


class CompositeStore:
    """ArtifactStore: records in a database (`Records`), content proposed by a `Publisher` (a pull request).

    If the database cannot be reached, save_version and promote still work (the external behaviour of save_artifact
    does not depend on the database): the version is then kept in memory, for the life of the instance, and the
    failure is logged by the caller."""

    def __init__(self, records: Records, publisher: Publisher | None = None, *,
                 report_threshold: int = REPORT_THRESHOLD) -> None:
        self.records = records
        self.publisher = publisher
        self.report_threshold = report_threshold
        self._fallback = MemoryRecords()
        self._in_fallback: set[tuple[str, int]] = set()
        self.last_error: str | None = None

    def _for(self, artifact_id: str, n: int) -> Records:
        return self._fallback if (artifact_id, n) in self._in_fallback else self.records

    def save_version(self, artifact_id: str | None, content: dict, *, author: str | None = None) -> tuple[str, int]:
        artifact_id = artifact_id or str(content.get("id") or "")
        if not artifact_id:
            raise ValueError("save_version: no artifact id")
        try:
            return artifact_id, self.records.add_version(artifact_id, content, author, _title(content))
        except StoreUnavailable as error:
            self.last_error = str(error)
            n = self._fallback.add_version(artifact_id, content, author, _title(content))
            self._in_fallback.add((artifact_id, n))
            return artifact_id, n

    def list_versions(self, artifact_id: str) -> list[Version]:
        return self.records.versions(artifact_id)

    def get(self, artifact_id: str, n: int | None = None) -> Version | None:
        if n is None:
            artifact = self.records.artifact(artifact_id)
            if artifact and artifact.published_version:
                return self.records.version(artifact_id, artifact.published_version)
            versions = self.records.versions(artifact_id)
            return versions[-1] if versions else None
        return self._for(artifact_id, n).version(artifact_id, n)

    def promote(self, artifact_id: str, n: int) -> dict:
        if self.publisher is None:
            raise RuntimeError("promote: no publisher configured")
        records = self._for(artifact_id, n)
        version = records.version(artifact_id, n)
        if version is None:
            raise KeyError(f"{artifact_id} has no version {n}")
        if version.status not in (DRAFT, PROPOSED) or version.content is None:
            raise ValueError(f"{artifact_id} version {n} is {version.status}: only a draft is proposed")
        pr = self.publisher.publish(artifact_id, version)
        try:
            records.set_status(artifact_id, n, PROPOSED, pr_url=pr.get("html_url"))
        except StoreUnavailable as error:
            self.last_error = str(error)  # the pull request exists: that is what counts
        return pr

    def mark(self, artifact_id: str, n: int, status: str, commit_sha: str | None = None) -> Version:
        """The decision of the review. Not called automatically yet: a workflow on the merge of a pull request
        labelled `artifact` would call it with the merge commit (README.md, "Community")."""
        if status not in DECISIONS:
            raise ValueError(f"mark: status is one of {', '.join(DECISIONS)}")
        return self._for(artifact_id, n).set_status(artifact_id, n, status, commit_sha=commit_sha)

    def vote(self, artifact_id: str, fingerprint: str, on: bool = True) -> tuple[bool, int]:
        return self.records.vote(artifact_id, fingerprint, on)

    def report(self, artifact_id: str, fingerprint: str, reason: str) -> tuple[bool, int]:
        if reason not in REPORT_REASONS:
            raise ValueError(f"reason is one of {', '.join(REPORT_REASONS)}")
        return self.records.report(artifact_id, fingerprint, reason)

    def counts(self) -> dict[str, Counts]:
        return {a.id: Counts(max(a.votes, 0), max(a.reports, 0), is_hidden(a.reports, a.moderation, self.report_threshold))
                for a in self.records.artifacts()}

    def voted(self, fingerprints: dict[str, str]) -> set[str]:
        """The artifacts of `fingerprints` ({artifact_id: fingerprint of the reader}) that this reader voted for."""
        return self.records.voted(fingerprints) if fingerprints else set()


class GitHubPublisher:
    """Proposes a version as a pull request, with GitHubWriter (which has no merge). The content of the version is
    what save_artifact prepared: files, branch, commit message, title, body and labels of the pull request. Calling it
    twice with the same content gives the same pull request."""

    def __init__(self, writer: Any, base_branch: str = "main") -> None:
        self.writer = writer
        self.base_branch = base_branch

    def publish(self, artifact_id: str, version: Version) -> dict:
        c = version.content or {}
        branch = c["branch"]
        pr = self.writer.find_pull_request(branch)
        if pr is None:
            if self.writer.branch_sha(branch) is None:
                self.writer.create_branch_with_files(branch, self.base_branch, c["files"], c["commit_message"])
            pr = self.writer.open_pull_request(branch, self.base_branch, c["pr_title"], c["pr_body"], c.get("labels", []))
        return pr
