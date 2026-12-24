"""The repository as the server sees it: the catalog of sources, the artifacts, and the rules of the gallery.

The rules are those of scripts/validate.py and the helpers of scripts/catalog.py, imported as they are: the
pull requests the server opens are checked by the same code as the CI will run on them.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Callable

from .config import REPO_ROOT

sys.path.insert(0, str(REPO_ROOT / "scripts"))
import catalog  # noqa: E402  (scripts/catalog.py)
import validate  # noqa: E402  (scripts/validate.py)

BI_COMPONENTS_VERSION = catalog.BI_COMPONENTS_VERSION
BI_COMPONENTS_SCRIPT = catalog.BI_COMPONENTS_SCRIPT
ID_RE = catalog.ID_RE
table_name = catalog.table_name


@dataclass
class Repository:
    root: Path = REPO_ROOT
    # The pending sources of add_source (pending.py: PendingCatalog.sources), not merged yet: the tools read them as
    # the catalog, the deployed sources winning on the same id
    pending: Callable[[], dict[str, dict]] | None = field(default=None, repr=False)

    @cached_property
    def deployed(self) -> dict[str, dict]:
        """The sources of sources/*.yaml, as deployed with the server."""
        return catalog.load_sources()

    @property
    def sources(self) -> dict[str, dict]:
        """The catalog the tools see: the deployed sources, then the pending ones."""
        if self.pending is None:
            return self.deployed
        return {**{sid: s for sid, s in self.pending().items() if sid not in self.deployed}, **self.deployed}

    def is_pending(self, sid: str) -> bool:
        return sid not in self.deployed and sid in self.sources

    @cached_property
    def artifacts(self) -> dict[str, dict]:
        return catalog.load_artifacts()

    @property
    def tables(self) -> dict[str, str]:
        """Table name -> source id."""
        return {table_name(sid): sid for sid in self.sources}

    def mirror_path(self, sid: str) -> Path | None:
        mirror = self.deployed.get(sid, {}).get("mirror")
        path = self.root / mirror if mirror else None
        return path if path and path.exists() else None

    def mirror_url(self, sid: str, site_url: str) -> str | None:
        mirror = self.deployed.get(sid, {}).get("mirror")
        return f"{site_url.rstrip('/')}/{mirror}" if mirror else None

    def used_by(self, sid: str) -> list[str]:
        return [aid for aid, meta in self.artifacts.items() if sid in (meta.get("sources") or [])]

    def search(self, text: str, limit: int = 10) -> list[tuple[str, dict]]:
        """Sources whose title, description, publisher, tags, notes or columns hold the words of `text`, best
        first. Every source when `text` is empty."""
        words = [w for w in re.findall(r"\w+", (text or "").lower()) if len(w) > 1]
        scored = []
        every = self.sources
        for sid, s in every.items():
            if not words:
                scored.append((0, sid))
                continue
            fields = {
                3: " ".join([sid, s.get("title", ""), " ".join(s.get("tags") or [])]),
                2: " ".join([s.get("publisher", ""), " ".join(c.get("name", "") for c in s.get("columns") or [])]),
                1: " ".join([s.get("description", ""), s.get("notes", ""),
                             " ".join(c.get("description", "") for c in s.get("columns") or [])]),
            }
            score = 0
            for word in words:
                for weight, value in fields.items():
                    if word in value.lower():
                        score += weight
            if score:
                scored.append((-score, sid))
        return [(sid, every[sid]) for _, sid in sorted(scored)[:limit]]


def check_artifact(aid: str, meta: dict, html: str, sources: dict[str, dict]) -> list[str]:
    return validate.check_artifact(aid, meta, html, sources)


def author_problems(author: dict, where: str) -> list[str]:
    return validate.author_problems(author, where)


def check_source(sid: str, source: dict) -> list[str]:
    return validate.validate_source(sid, source)


SOURCE_FIELDS = {**validate.SOURCE_REQUIRED, **validate.SOURCE_OPTIONAL}
