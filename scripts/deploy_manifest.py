"""The manifest of a deployment of the site, and the Cloudflare purge it calls for.

    python scripts/deploy_manifest.py write [--site _site]
        writes _site/deploy-manifest.json: the sha256 of every file served by GitHub Pages (path -> sha256), and the
        commit; published with the site.
    python scripts/deploy_manifest.py plan --previous previous.json --current _site/deploy-manifest.json
        prints the purge (JSON): {"mode": "files", "files": [URLs]}, or {"mode": "prefixes", "prefixes": [...],
        "files": [...]} when the previous manifest is missing or the list too long.

opendata.unytics.io is GitHub Pages behind Cloudflare, which keeps the pages and assets at its edge for hours. After a
deployment, only the files whose URL is stable and whose content changed (added, modified or removed) are purged:
- never the data (/data/: the Parquet mirrors, large and versioned by their own updates; not in the manifest) nor
  /mcp (the MCP server, behind a Worker, never cached);
- never the assets whose address carries a hash of their content (?v=<hash> in the pages: a new content is a new
  address), nor the files of the search index that Pagefind names after their content.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

SITE_URL = "https://opendata.unytics.io"
HOST = "opendata.unytics.io"
NAME = "deploy-manifest.json"

# Never purged, never in the manifest: the data, and the MCP server (not served by Pages)
EXCLUDED = ("data/", "mcp")
# Pagefind names these after their content (fragment/en_1a2b3c.pf_fragment, wasm.en.pagefind...): new content, new name
CONTENT_ADDRESSED = re.compile(r"^pagefind/(fragment|index|filter)/|^pagefind/.*\.(pf_meta|pagefind)$")
# The assets that the pages load by an address with a hash of their content (build_site.versioned)
VERSIONED = re.compile(r'(?:src|href)="/([^"?#]+)\?v=[0-9a-f]+"')

# Above this many URLs, purge by prefix (a handful of requests) rather than by URL
MAX_FILES = 300


def excluded(path: str) -> bool:
    return path.startswith(EXCLUDED)


def build(site: Path, version: str = "") -> dict:
    """The manifest of the site in `site`: {"version": commit, "files": {path: sha256}}, sorted."""
    files = {}
    for f in sorted(site.rglob("*")):
        path = f.relative_to(site).as_posix()
        if f.is_file() and not excluded(path) and path != NAME:
            files[path] = hashlib.sha256(f.read_bytes()).hexdigest()
    versioned = sorted({m for f in site.rglob("*.html") for m in VERSIONED.findall(f.read_text(encoding="utf-8"))})
    return {"version": version, "files": files, "versioned": versioned}


def diff(previous: dict[str, str], current: dict[str, str]) -> tuple[list[str], list[str], list[str]]:
    """(added, modified, removed) paths between two {path: sha256}."""
    added = sorted(p for p in current if p not in previous)
    modified = sorted(p for p in current if p in previous and previous[p] != current[p])
    removed = sorted(p for p in previous if p not in current)
    return added, modified, removed


def urls(path: str, site_url: str = SITE_URL) -> list[str]:
    """The public URLs of a file of the site: a page dir/index.html is also served at dir/ (and the home page at /)."""
    if path == "index.html":
        return [f"{site_url}/", f"{site_url}/index.html"]
    if path.endswith("/index.html"):
        folder = path[: -len("index.html")]
        return [f"{site_url}/{folder}", f"{site_url}/{path}"]
    return [f"{site_url}/{path}"]


def purgeable(path: str, versioned: set[str]) -> bool:
    return not excluded(path) and path not in versioned and not CONTENT_ADDRESSED.search(path)


def fallback(current: dict) -> dict:
    """Every page and asset, but the data: one prefix per folder of the site, the files at its root by URL."""
    top = sorted({p.split("/", 1)[0] for p in current["files"] if "/" in p})
    root = sorted(p for p in current["files"] if "/" not in p) + [NAME]
    return {"mode": "prefixes",
            "prefixes": [f"{HOST}/{d}" for d in top if not excluded(d + "/")],
            "files": [u for p in sorted(set(root)) for u in urls(p)]}


def plan(previous: dict | None, current: dict, max_files: int = MAX_FILES) -> dict:
    """What to purge after deploying `current` over `previous` (None: unknown, purge every page and asset)."""
    if not previous or not isinstance(previous.get("files"), dict):
        return {**fallback(current), "reason": "no previous manifest"}
    added, modified, removed = diff(previous["files"], current["files"])
    versioned = set(current.get("versioned", [])) | set(previous.get("versioned", []))
    paths = [p for p in added + modified + removed if purgeable(p, versioned)]
    # the manifest itself: always, so that the next deployment reads this one
    files = sorted({u for p in paths for u in urls(p)} | {f"{SITE_URL}/{NAME}"})
    if len(files) > max_files:
        return {**fallback(current), "reason": f"{len(files)} URLs to purge"}
    return {"mode": "files", "files": files,
            "changes": {"added": len(added), "modified": len(modified), "removed": len(removed)}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    w = sub.add_parser("write")
    w.add_argument("--site", type=Path, default=Path("_site"))
    w.add_argument("--version", default="")
    p = sub.add_parser("plan")
    p.add_argument("--previous", type=Path, required=True)
    p.add_argument("--current", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "write":
        (args.site / NAME).write_text(json.dumps(build(args.site, args.version), indent=1) + "\n", encoding="utf-8")
    else:
        try:
            previous = json.loads(args.previous.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = None
        print(json.dumps(plan(previous, json.loads(args.current.read_text(encoding="utf-8")))))


if __name__ == "__main__":
    main()
