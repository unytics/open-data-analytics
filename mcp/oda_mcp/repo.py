"""The repository as the server sees it: the catalog of sources, the artifacts, and the rules of the gallery.

The rules are those of scripts/validate.py and the helpers of scripts/catalog.py, imported as they are: the
pull requests the server opens are checked by the same code as the CI will run on them.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from .config import REPO_ROOT

sys.path.insert(0, str(REPO_ROOT / "scripts"))
import catalog  # noqa: E402  (scripts/catalog.py)
import validate  # noqa: E402  (scripts/validate.py)

BI_COMPONENTS_VERSION = catalog.BI_COMPONENTS_VERSION
BI_COMPONENTS_SCRIPT = catalog.BI_COMPONENTS_SCRIPT
BI_COMPONENTS_CSS = catalog.BI_COMPONENTS_CSS
ID_RE = catalog.ID_RE
table_name = catalog.table_name


@dataclass
class Repository:
    root: Path = REPO_ROOT

    @cached_property
    def sources(self) -> dict[str, dict]:
        return catalog.load_sources()

    @cached_property
    def artifacts(self) -> dict[str, dict]:
        return catalog.load_artifacts()

    @cached_property
    def tags(self) -> dict[str, set[str]]:
        return validate.bi_tags()

    @cached_property
    def tables(self) -> dict[str, str]:
        """Table name -> source id."""
        return {table_name(sid): sid for sid in self.sources}

    def mirror_path(self, sid: str) -> Path | None:
        mirror = self.sources.get(sid, {}).get("mirror")
        path = self.root / mirror if mirror else None
        return path if path and path.exists() else None

    def mirror_url(self, sid: str, site_url: str) -> str | None:
        mirror = self.sources.get(sid, {}).get("mirror")
        return f"{site_url.rstrip('/')}/{mirror}" if mirror else None

    def used_by(self, sid: str) -> list[str]:
        return [aid for aid, meta in self.artifacts.items() if sid in (meta.get("sources") or [])]

    def search(self, text: str, limit: int = 10) -> list[tuple[str, dict]]:
        """Sources whose title, description, publisher, tags, notes or columns hold the words of `text`, best
        first. Every source when `text` is empty."""
        words = [w for w in re.findall(r"\w+", (text or "").lower()) if len(w) > 1]
        scored = []
        for sid, s in self.sources.items():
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
        return [(sid, self.sources[sid]) for _, sid in sorted(scored)[:limit]]


def check_artifact(aid: str, meta: dict, html: str, sources: dict[str, dict], tags: dict[str, set[str]]) -> list[str]:
    return validate.check_artifact(aid, meta, html, sources, tags)


def check_source(sid: str, source: dict) -> list[str]:
    return validate.validate_source(sid, source)


SOURCE_FIELDS = {**validate.SOURCE_REQUIRED, **validate.SOURCE_OPTIONAL}
