"""Settings of the server, from environment variables, and its limits. Nothing secret is logged."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

# The repository: scripts/, sources/, data/ and artifacts/ (copied into the image at the same places)
REPO_ROOT = Path(os.environ.get("ODA_REPO_ROOT") or Path(__file__).resolve().parents[2])


def _int(name: str, default: int) -> int:
    value = os.environ.get(name)
    return int(value) if value else default


@dataclass(frozen=True)
class Settings:
    # The public address of the MCP endpoint; the endpoint is served at its path (/mcp)
    public_url: str = "http://localhost:8080/mcp"
    site_url: str = "https://opendata.unytics.io"
    repository: str = "unytics/open-data-analytics"
    base_branch: str = "main"
    # A fine-grained token limited to the repository (Contents and Pull requests: read and write)
    github_token: str | None = field(default=None, repr=False)
    cache_dir: Path = Path(tempfile.gettempdir()) / "oda-mcp-cache"
    # The secret the Cloudflare Worker sends in X-Origin-Auth (origin.py): when set, the server answers only the Worker
    # (and the health checks); deploy-mcp.yml sets it from Secret Manager once Terraform has created it
    origin_auth: str | None = field(default=None, repr=False)

    # Community features of the gallery (api.py): votes, reports, counts. Off until both are set (deploy-mcp.yml sets
    # them once Terraform has created the database and the Turnstile widget): /api/ then answers 503 and the gallery
    # shows no button.
    turnstile_secret: str | None = field(default=None, repr=False)
    firestore_database: str | None = None
    gcp_project: str | None = None
    report_threshold: int = 3
    community_per_minute: int = 10      # votes and reports per client address
    community_per_minute_all: int = 300

    # query and run_queries: DuckDB
    duckdb_memory: str = "1GB"
    # The writable memory of the whole process (hardening.py), below the memory of the instance; None: no cap
    process_memory: str | None = None
    duckdb_threads: int = 2
    query_timeout_s: int = 30
    max_query_rows: int = 500           # rows query gives the model
    max_query_chars: int = 100_000      # characters of a result of query, as JSON
    # Files read from the internet (sources without mirror, URLs of query)
    max_download_bytes: int = 200_000_000
    download_timeout_s: int = 60
    cache_ttl_s: int = 600
    max_cache_bytes: int = 1024 * 1024 * 1024
    # A new source read directly by browsers must be light; heavier ones need a mirror
    light_source_bytes: int = 25_000_000

    # Calls per client address (in memory, per instance), and for every address together
    query_per_minute: int = 20
    run_queries_per_minute: int = 120
    search_per_minute: int = 60
    save_per_hour: int = 5
    save_per_day_all: int = 50
    add_source_per_day: int = 5
    add_source_per_day_all: int = 30
    downloads_per_hour: int = 40

    @property
    def mcp_path(self) -> str:
        return urlparse(self.public_url).path.rstrip("/") or "/mcp"

    @property
    def site_origin(self) -> str:
        return self.site_url.rstrip("/")


def from_env() -> Settings:
    defaults = Settings()
    return Settings(
        public_url=os.environ.get("PUBLIC_URL") or defaults.public_url,
        site_url=os.environ.get("SITE_URL") or defaults.site_url,
        repository=os.environ.get("GITHUB_REPOSITORY_ODA") or defaults.repository,
        base_branch=os.environ.get("GITHUB_BASE_BRANCH_ODA") or defaults.base_branch,
        github_token=os.environ.get("GITHUB_TOKEN_ODA") or None,
        origin_auth=os.environ.get("ORIGIN_AUTH") or None,
        turnstile_secret=os.environ.get("TURNSTILE_SECRET") or None,
        firestore_database=os.environ.get("ODA_FIRESTORE_DATABASE") or None,
        gcp_project=os.environ.get("ODA_GCP_PROJECT") or None,
        cache_dir=Path(os.environ.get("ODA_CACHE_DIR") or defaults.cache_dir),
        duckdb_memory=os.environ.get("ODA_DUCKDB_MEMORY") or defaults.duckdb_memory,
        process_memory=os.environ.get("ODA_PROCESS_MEMORY") or None,
        duckdb_threads=_int("ODA_DUCKDB_THREADS", defaults.duckdb_threads),
        query_timeout_s=_int("ODA_QUERY_TIMEOUT_S", defaults.query_timeout_s),
        max_download_bytes=_int("ODA_MAX_DOWNLOAD_BYTES", defaults.max_download_bytes),
    )
