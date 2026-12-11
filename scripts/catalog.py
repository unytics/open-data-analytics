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

# The one version of BI Components that artifacts may load, and that the MCP server (mcp/) tells models to write.
# Bump it with `python scripts/bump_bi_components.py <version>`: this constant, the script and stylesheet lines of
# every artifact and scripts/bi-components.tags.json (from the npm package) change together.
BI_COMPONENTS_VERSION = "1.13.0"
BI_COMPONENTS_BASE = f"https://cdn.jsdelivr.net/npm/bi-components@{BI_COMPONENTS_VERSION}/dist/"
BI_COMPONENTS_SCRIPT = BI_COMPONENTS_BASE + "bi-components.js"
BI_COMPONENTS_CSS = BI_COMPONENTS_BASE + "layout.css"

SITE_URL = "https://opendata.unytics.io"
ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def load_yaml(path: Path) -> dict:
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return data if isinstance(data, dict) else {}


def load_sources() -> dict[str, dict]:
    """All sources, by id (the file name without .yaml)."""
    return {p.stem: load_yaml(p) for p in sorted(SOURCES_DIR.glob("*.yaml"))}


def artifact_dirs() -> list[Path]:
    return sorted(p for p in ARTIFACTS_DIR.iterdir() if p.is_dir()) if ARTIFACTS_DIR.exists() else []


def load_artifacts() -> dict[str, dict]:
    """All artifacts, by id (the folder name), with their meta.yaml."""
    return {d.name: load_yaml(d / "meta.yaml") for d in artifact_dirs() if (d / "meta.yaml").exists()}


def mirror_url_from_artifact(source_id: str) -> str:
    """How an artifact page (artifacts/<id>/index.html) addresses the mirror of a source."""
    return f"../../data/{source_id}.parquet"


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
