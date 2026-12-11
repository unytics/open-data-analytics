"""The sitemap of the site (/sitemap.xml, https://www.sitemaps.org/protocol.html), made from the pages the build wrote.

Every `index.html` of the built site is a page, at the address of its folder (/, /vision/, /artifacts/<id>/...); a page
that says `noindex` is left out, and so is everything else: 404.html, fragments (dashboard.html), pages to download
(<id>.html), data, assets. A page added to the build is in the sitemap with nothing to declare here.

`lastmod` is the date of the last commit that changed what a page shows, never the date of the build:
- /artifacts/<id>/: its folder (artifacts/<id>/), or its `created` date when git knows nothing of it;
- /sources/<id>/: its file (sources/<id>.yaml);
- the pages that list the artifacts or the sources (/, /sources/): those folders, and the code that writes them;
- any other page (/vision/, /how-it-works/, a new one): the code that writes it (scripts/build_site.py).
A change of the shared layout alone does not move the date of an artifact or a source. Without the history of git (a
shallow clone), `lastmod` is left out rather than wrong: deploy.yml checks out the whole history.
"""

from __future__ import annotations

import datetime as dt
import re
import subprocess
from pathlib import Path
from xml.sax.saxutils import escape

from catalog import ARTIFACTS_DIR, ROOT, SITE_URL

NOINDEX = re.compile(r"""<meta\s+name=["']robots["']\s+content=["'][^"']*noindex""", re.I)
BUILD_CODE = ["scripts/build_site.py"]
LISTINGS = {"": ["artifacts", "sources", *BUILD_CODE], "sources/": ["sources", *BUILD_CODE]}


def pages(site: Path) -> list[str]:
    """The paths of the indexable pages of the built site: '' for the home page, 'vision/', 'artifacts/<id>/'..."""
    found = []
    for f in sorted(site.rglob("index.html")):
        if NOINDEX.search(f.read_text(encoding="utf-8", errors="replace")):
            continue
        folder = f.parent.relative_to(site).as_posix()
        found.append("" if folder == "." else folder + "/")
    return sorted(found)


def _git_date(paths: list[Path]) -> str | None:
    rel = [str(p.relative_to(ROOT)) for p in paths if p.is_relative_to(ROOT) and p.exists()]
    if not rel:
        return None
    try:
        if subprocess.run(["git", "rev-parse", "--is-shallow-repository"], cwd=ROOT, capture_output=True,
                          text=True, check=True).stdout.strip() != "false":
            return None
        out = subprocess.run(["git", "log", "-1", "--format=%cI", "--", *rel], cwd=ROOT, capture_output=True,
                             text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None
    return out[:10] or None


def lastmod(path: str, src: Path = ARTIFACTS_DIR, artifacts: dict[str, dict] | None = None) -> str | None:
    parts = path.strip("/").split("/")
    if len(parts) == 2 and parts[0] == "artifacts":
        created = (artifacts or {}).get(parts[1], {}).get("created")
        return _git_date([src / parts[1]]) or (str(created) if created else None)
    if len(parts) == 2 and parts[0] == "sources":
        return _git_date([ROOT / "sources" / f"{parts[1]}.yaml"])
    return _git_date([ROOT / p for p in LISTINGS.get(path, BUILD_CODE)])


def sitemap_xml(site: Path, src: Path = ARTIFACTS_DIR, artifacts: dict[str, dict] | None = None) -> str:
    entries = []
    for path in pages(site):
        date = lastmod(path, src, artifacts)
        entries.append(f"  <url><loc>{escape(SITE_URL + '/' + path)}</loc>"
                       + (f"<lastmod>{dt.date.fromisoformat(date).isoformat()}</lastmod>" if date else "")
                       + "</url>")
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' + "\n".join(entries) + "\n</urlset>\n")
