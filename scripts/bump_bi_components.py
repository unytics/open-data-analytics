"""Move the gallery and the MCP server to another exact version of BI Components, in one command.

    python scripts/bump_bi_components.py 1.16.0

The version is written in one place, BI_COMPONENTS_VERSION in scripts/catalog.py: the build reads it for the Host of
the site (bi-components-host.js, and the bi-components.js its sandboxed frames load) and for the downloadable page of
each artifact, and the MCP server for the script line it tells models to write. Artifacts are fragments
(artifacts/<id>/dashboard.html) that name no version. This script checks that the files of the version exist on
jsDelivr, then rewrites the constant. Then run the checks of README.md ("Add an artifact", step 3) and read the
changelog of BI Components. The Python package of the MCP server (mcp/requirements.txt, bi-components==...) is pinned
on its own: bump it in the same pull request when the version exists on PyPI.
"""

from __future__ import annotations

import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "scripts" / "catalog.py"
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
FILES = ("bi-components.js", "bi-components-host.js", "bi-components-duckdb.js", "layout.css")


def published(version: str) -> list[str]:
    """The files of the gallery missing from jsDelivr for this version."""
    missing = []
    for name in FILES:
        url = f"https://cdn.jsdelivr.net/npm/bi-components@{version}/dist/{name}"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=60) as r:
                if r.status != 200:
                    missing.append(url)
        except Exception:  # noqa: BLE001
            missing.append(url)
    return missing


def main() -> int:
    if len(sys.argv) not in (2, 3) or not VERSION_RE.match(sys.argv[1]):
        print("usage: python scripts/bump_bi_components.py <exact version, such as 1.16.0> [--offline]")
        return 2
    new = sys.argv[1]
    if "--offline" not in sys.argv:
        missing = published(new)
        if missing:
            print("not on jsDelivr (yet?):\n  " + "\n  ".join(missing))
            return 1
    text = CATALOG.read_text(encoding="utf-8")
    old = re.search(r'^BI_COMPONENTS_VERSION = "([^"]+)"', text, re.M).group(1)
    CATALOG.write_text(text.replace(f'BI_COMPONENTS_VERSION = "{old}"', f'BI_COMPONENTS_VERSION = "{new}"'), encoding="utf-8")
    print(f"bi-components {old} -> {new}: scripts/catalog.py")
    req = ROOT / "mcp" / "requirements.txt"
    if req.exists() and f"bi-components[mcp,yaml,sqlglot]=={new}" not in req.read_text(encoding="utf-8"):
        print(f"Remember mcp/requirements.txt: bi-components[mcp,yaml,sqlglot]=={new} once it is on PyPI.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
