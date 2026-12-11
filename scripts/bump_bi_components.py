"""Move the gallery and the MCP server to another exact version of BI Components, in one command.

    python scripts/bump_bi_components.py 1.13.0

Changes, together: BI_COMPONENTS_VERSION in scripts/catalog.py (read by the validator, the build and the MCP server,
which tells models the script line to write), the script and stylesheet lines of every artifacts/<id>/index.html,
and scripts/bi-components.tags.json (the attributes of each tag, from the manifest of that version on jsDelivr).
Then run the checks of README.md ("Add an artifact", step 3) and read the changelog of BI Components: a minor
version may change what a page must write. The Python package of the MCP server (mcp/requirements.txt,
bi-components==...) is pinned on its own: bump it in the same pull request when the version exists on PyPI.
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "scripts" / "catalog.py"
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")


def main() -> int:
    if len(sys.argv) != 2 or not VERSION_RE.match(sys.argv[1]):
        print("usage: python scripts/bump_bi_components.py <exact version, such as 1.13.0>")
        return 2
    new = sys.argv[1]
    text = CATALOG.read_text(encoding="utf-8")
    old = re.search(r'^BI_COMPONENTS_VERSION = "([^"]+)"', text, re.M).group(1)
    CATALOG.write_text(text.replace(f'BI_COMPONENTS_VERSION = "{old}"', f'BI_COMPONENTS_VERSION = "{new}"'), encoding="utf-8")
    changed = 0
    for page in sorted((ROOT / "artifacts").glob("*/index.html")):
        html = page.read_text(encoding="utf-8")
        bumped = html.replace(f"bi-components@{old}/", f"bi-components@{new}/")
        if bumped != html:
            page.write_text(bumped, encoding="utf-8")
            changed += 1
    req = ROOT / "mcp" / "requirements.txt"
    print(f"bi-components {old} -> {new}: catalog.py and {changed} artifact(s)")
    # The attributes of the new version, for the allowlist of the validator
    subprocess.run([sys.executable, str(ROOT / "scripts" / "validate.py"), "--update-manifest"], check=True)
    if req.exists() and f"bi-components[yaml,sqlglot]=={new}" not in req.read_text(encoding="utf-8"):
        print(f"Remember mcp/requirements.txt: bi-components[yaml,sqlglot]=={new} once it is on PyPI.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
