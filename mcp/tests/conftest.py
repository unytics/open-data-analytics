"""Fixtures of the tests of the MCP server: settings with a cache of their own, a fake GitHub, fake networks."""

from __future__ import annotations

import sys
from dataclasses import replace
from pathlib import Path

import pytest

MCP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(MCP_DIR))

from oda_mcp.config import Settings  # noqa: E402
from oda_mcp.fetch import Fetcher, Response  # noqa: E402
from oda_mcp.repo import BI_COMPONENTS_SCRIPT  # noqa: E402


@pytest.fixture
def settings(tmp_path) -> Settings:
    return replace(Settings(), cache_dir=tmp_path / "cache", github_token=None)


class FakeWriter:
    """GitHub as save_artifact sees it: files of main, branches, pull requests. It has no merge, as the real one."""

    def __init__(self, main_files: dict[str, str] | None = None) -> None:
        self.main_files = dict(main_files or {})
        self.branches: dict[str, dict] = {}
        self.pull_requests: list[dict] = []
        self.calls: list[tuple] = []

    def read_file(self, path: str, ref: str) -> str | None:
        self.calls.append(("read_file", path, ref))
        return self.main_files.get(path) if ref == "main" else self.branches.get(ref, {}).get("files", {}).get(path)

    def branch_sha(self, branch: str) -> str | None:
        self.calls.append(("branch_sha", branch))
        if branch == "main":
            return "0" * 40
        return self.branches[branch]["sha"] if branch in self.branches else None

    def find_pull_request(self, branch: str) -> dict | None:
        self.calls.append(("find_pull_request", branch))
        return next((pr for pr in self.pull_requests if pr["head"] == branch and pr["state"] == "open"), None)

    def create_branch_with_files(self, branch: str, base: str, files: dict[str, str], message: str) -> str:
        self.calls.append(("create_branch_with_files", branch, base))
        assert branch != base and not branch.startswith("main")
        self.branches[branch] = {"sha": f"{len(self.branches) + 1:040d}", "files": dict(files), "message": message, "base": base}
        return self.branches[branch]["sha"]

    def open_pull_request(self, branch: str, base: str, title: str, body: str, labels=()) -> dict:
        self.calls.append(("open_pull_request", branch, base))
        number = len(self.pull_requests) + 1
        pr = {"number": number, "head": branch, "base": base, "title": title, "body": body, "labels": list(labels),
              "state": "open", "merged": False, "html_url": f"https://github.com/unytics/open-data-analytics/pull/{number}"}
        self.pull_requests.append(pr)
        return pr


@pytest.fixture
def writer() -> FakeWriter:
    return FakeWriter()


class FakeNet:
    """A fake internet: host -> addresses, and (method, url) -> (status, headers, body)."""

    def __init__(self) -> None:
        self.dns: dict[str, list[str]] = {}
        self.pages: dict[tuple[str, str], tuple[int, dict, bytes]] = {}
        self.requests: list[tuple[str, str, str, str]] = []

    def resolver(self, host: str, port: int) -> list[str]:
        return self.dns.get(host, ["93.184.216.34"])

    def opener(self, method, host, path, address, headers, timeout) -> Response:
        url = f"https://{host}{path}"
        self.requests.append((method, url, address, headers.get("Origin", "")))
        status, answer_headers, body = self.pages.get((method, url)) or self.pages.get(("GET", url)) or (404, {}, b"")
        if method == "HEAD":
            body = b""
        chunks = [body[i:i + 1000] for i in range(0, len(body), 1000)]
        return Response(status, {k.lower(): v for k, v in answer_headers.items()}, iter(chunks), lambda: None)

    def fetcher(self, settings: Settings, **kwargs) -> Fetcher:
        options = {"max_bytes": settings.max_download_bytes, "timeout": 10, "ttl": 600, "max_cache_bytes": 10_000_000, **kwargs}
        return Fetcher(settings.cache_dir, resolver=self.resolver, opener=self.opener, **options)


@pytest.fixture
def net() -> FakeNet:
    return FakeNet()


def page(body: str, lang: str = "en", head: str = "") -> str:
    """A Claude artifact as the reference tells the model to write it."""
    return f"""<!DOCTYPE html>
<html lang="{lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>World CO2</title>
<script src="{BI_COMPONENTS_SCRIPT}" defer></script>{head}
</head>
<body>
<h1>World CO₂ emissions</h1>
{body}
</body>
</html>
"""


CO2_BODY = """<source-view name="world">select *, make_date(year::int, 1, 1) as date from owid_co2 where country = 'World'</source-view>
<bi-row>
  <score-card title="World, 2025 (Mt)" table="world" measure="max(case when year = 2025 then co2 end)" format="int"></score-card>
  <score-card title="France, 2025 (Mt)" table="owid_co2" measure="max(case when country = 'France' and year = 2025 then co2 end)" format="int"></score-card>
</bi-row>
<line-chart title="World emissions (Mt)" table="world" measure="max(co2) as CO2" by="date" format="int" height="260px"></line-chart>
<bar-chart title="Largest emitters, 2025" table="owid_co2" measure="max(case when year = 2025 then co2 end) as CO2" by="country" horizontal sort-by="CO2 desc" limit="8" format="int"></bar-chart>"""
