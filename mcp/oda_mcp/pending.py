"""Pending sources: open datasets registered with the tool add_source, usable at once, before their pull request is
merged.

The catalog is `sources/*.yaml` of the repository, deployed with the server: a source added by a pull request reaches
the tools only once merged and deployed. A pending source is the same YAML, checked by the same rules
(scripts/validate.py), kept in the database of the server until then, so that `query`, `run_queries` (the dashboards
of Claude artifacts) and `search_sources` read it at once, by its table name, on every instance:

    pending_sources/{id}    id, source_json (the YAML of sources/<id>.yaml, as an object), pr_url, pr_number,
                            needs_mirror, created, expires

Its life: registered by add_source, which also opens its pull request (`sources/<id>.yaml`); then
- merged and deployed: `sources/<id>.yaml` is in the catalog, which wins over the pending entry (same id, same table:
  a dashboard written on it stays valid), and the entry is deleted;
- its pull request closed without merge, or PENDING_DAYS without merge: the entry is deleted, the table is gone.

Pending sources are open data proposed by someone, not private ones (the connector has no accounts): anyone who knows
the table name can read it, as any table of the catalog. They are read through fetch.py (https, public addresses,
size cap), as the URLs of `query` are. MAX_PENDING bounds how many are active, and so the tables every dashboard is
told about (capabilities).
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Protocol

log = logging.getLogger(__name__)

PENDING_DAYS = 30
MAX_PENDING = 100
REFRESH_S = 60          # how long an instance keeps the list it read from the database
PR_CHECK_S = 3600       # how often an instance asks GitHub whether the pull request of an entry was closed


def now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


@dataclass(frozen=True)
class Pending:
    id: str
    source: dict
    pr_url: str
    pr_number: int
    needs_mirror: str | None
    created: dt.datetime
    expires: dt.datetime


class PendingStore(Protocol):
    def add(self, entry: Pending) -> bool: ...          # False when an entry of this id exists (nothing written)
    def entries(self) -> list[Pending]: ...
    def remove(self, sid: str) -> None: ...


class MemoryPending:
    """The tests, and a server without database (its pending sources then last as long as the instance)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, Pending] = {}

    def add(self, entry: Pending) -> bool:
        with self._lock:
            if entry.id in self._entries:
                return False
            self._entries[entry.id] = entry
            return True

    def entries(self) -> list[Pending]:
        with self._lock:
            return list(self._entries.values())

    def remove(self, sid: str) -> None:
        with self._lock:
            self._entries.pop(sid, None)


class PendingCatalog:
    """The pending sources the tools see: those of the store not expired, not closed, not deployed yet; the list read
    again from the store every REFRESH_S at most (and at once after an add on this instance)."""

    def __init__(self, store: PendingStore, deployed: Callable[[], dict[str, dict]],
                 pr_state: Callable[[int], str | None] | None = None) -> None:
        self.store = store
        self.deployed = deployed
        self.pr_state = pr_state          # number -> "open" | "closed" | "merged" | None (unknown)
        self._lock = threading.Lock()
        self._read_at = 0.0
        self._entries: dict[str, Pending] = {}
        self._checked: dict[str, float] = {}

    def _refresh(self) -> None:
        if time.monotonic() - self._read_at < REFRESH_S:
            return
        try:
            entries = self.store.entries()
        except Exception as error:  # noqa: BLE001  the database is down: the last list, rather than none
            log.warning("pending sources: the database cannot be read: %s", error)
            self._read_at = time.monotonic()
            return
        deployed, today, kept = self.deployed(), now(), {}
        for entry in entries:
            if entry.id in deployed or entry.expires <= today or self._closed(entry):
                self._forget(entry.id)
                continue
            kept[entry.id] = entry
        self._entries, self._read_at = kept, time.monotonic()

    def _closed(self, entry: Pending) -> bool:
        """Whether its pull request was closed without merge (asked to GitHub once per PR_CHECK_S at most)."""
        if self.pr_state is None or time.monotonic() - self._checked.get(entry.id, -PR_CHECK_S) < PR_CHECK_S:
            return False
        self._checked[entry.id] = time.monotonic()
        try:
            return self.pr_state(entry.pr_number) == "closed"
        except Exception:  # noqa: BLE001  GitHub cannot say: keep it
            return False

    def _forget(self, sid: str) -> None:
        try:
            self.store.remove(sid)
        except Exception as error:  # noqa: BLE001
            log.warning("pending sources: %s cannot be removed: %s", sid, error)

    def entries(self) -> dict[str, Pending]:
        with self._lock:
            self._refresh()
            return dict(self._entries)

    def sources(self) -> dict[str, dict]:
        """{id: the YAML of the source}: what Repository adds to the catalog."""
        return {sid: entry.source for sid, entry in self.entries().items()}

    def add(self, entry: Pending) -> bool:
        with self._lock:
            added = self.store.add(entry)
            self._read_at = 0.0  # read again at the next call
            return added


def new_entry(sid: str, source: dict, pr: dict, needs_mirror: str | None) -> Pending:
    created = now()
    return Pending(sid, dict(source), str(pr.get("html_url") or ""), int(pr.get("number") or 0), needs_mirror, created,
                   created + dt.timedelta(days=PENDING_DAYS))


def to_fields(entry: Pending) -> dict[str, Any]:
    return {"id": entry.id, "source_json": json.dumps(entry.source, ensure_ascii=False, default=str),
            "pr_url": entry.pr_url, "pr_number": entry.pr_number, "needs_mirror": entry.needs_mirror or "",
            "created": entry.created, "expires": entry.expires}


def from_fields(f: dict[str, Any]) -> Pending | None:
    try:
        return Pending(str(f["id"]), json.loads(f["source_json"]), str(f.get("pr_url") or ""), int(f.get("pr_number") or 0),
                       f.get("needs_mirror") or None, f["created"], f["expires"])
    except (KeyError, TypeError, ValueError):
        return None


__all__ = ["MAX_PENDING", "PENDING_DAYS", "MemoryPending", "Pending", "PendingCatalog", "PendingStore", "new_entry"]
