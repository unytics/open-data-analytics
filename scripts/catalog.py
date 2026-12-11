"""Shared helpers: load the catalog of sources and the artifacts of the repository."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlparse

import yaml

ROOT = Path(__file__).resolve().parent.parent
SOURCES_DIR = ROOT / "sources"
ARTIFACTS_DIR = ROOT / "artifacts"
DATA_DIR = ROOT / "data"

# The one version of BI Components of the gallery: the Host of the site (bi-components-host.js, which gives each
# sandboxed frame the bi-components.js of the same folder), the downloadable pages, and the script line the MCP server
# (mcp/) tells models to write. Artifacts are fragments (artifacts/<id>/dashboard.html) that name no version.
# Bump it with `python scripts/bump_bi_components.py <version>`.
BI_COMPONENTS_VERSION = "1.14.0"
BI_COMPONENTS_BASE = f"https://cdn.jsdelivr.net/npm/bi-components@{BI_COMPONENTS_VERSION}/dist/"
BI_COMPONENTS_SCRIPT = BI_COMPONENTS_BASE + "bi-components.js"
BI_COMPONENTS_HOST = BI_COMPONENTS_BASE + "bi-components-host.js"

SITE_URL = "https://opendata.unytics.io"
# Where the Parquet mirrors (data/<id>.parquet) are published: the site itself for now. Every absolute address of a
# mirror (structured data, catalog.json, source pages, downloadable pages) comes from mirror_public_url, so moving the
# mirrors elsewhere (an R2 bucket) is a change of this line only.
MIRROR_BASE_URL = SITE_URL + "/data"
ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def load_yaml(path: Path) -> dict:
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data if isinstance(data, dict) else {}


def load_sources() -> dict[str, dict]:
    """All sources, by id (the file name without .yaml)."""
    return {p.stem: load_yaml(p) for p in sorted(SOURCES_DIR.glob("*.yaml"))}


def artifact_dirs(root: Path = ARTIFACTS_DIR) -> list[Path]:
    return sorted(p for p in root.iterdir() if p.is_dir()) if root.exists() else []


def load_artifacts(root: Path = ARTIFACTS_DIR) -> dict[str, dict]:
    """All artifacts, by id (the folder name), with their meta.yaml."""
    return {d.name: load_yaml(d / "meta.yaml") for d in artifact_dirs(root) if (d / "meta.yaml").exists()}


def mirror_url_from_artifact(source_id: str) -> str:
    """How an artifact (artifacts/<id>/dashboard.html, shown at /artifacts/<id>/) addresses the mirror of a source."""
    return f"../../data/{source_id}.parquet"


def mirror_public_url(source: dict) -> str | None:
    """The absolute address of the mirror of a source (None without one)."""
    return f"{MIRROR_BASE_URL}/{Path(source['mirror']).name}" if source.get("mirror") else None


def browser_urls(source_id: str, source: dict) -> dict[str, str]:
    """The URLs an artifact may give to <source-table url>, with the format each one needs."""
    urls = {}
    if source.get("mirror"):
        urls[mirror_url_from_artifact(source_id)] = "parquet"
    if source.get("original_url"):
        urls[source["original_url"]] = source.get("format", "")
    return urls


def table_name(source_id: str) -> str:
    """The name a page and an SQL query give the table of a source: its id with underscores (owid-co2 ->
    owid_co2), since a table name of BI Components is a plain SQL identifier. <source-table name="..."> of the
    gallery and table="..." of a Claude artifact both use it."""
    return source_id.replace("-", "_")


def host_of(url: str) -> str:
    return urlparse(url).netloc
