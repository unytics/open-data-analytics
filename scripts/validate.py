"""Validate the catalog of sources and every artifact of the gallery.

    python scripts/validate.py                   # everything; exit code 1 on any error
    python scripts/validate.py --pending-mirror  # a pull request labelled needs-mirror (ci.yml): "needs mirror" is
                                                 # reported as waiting for a maintainer, not as an error

The main branch, the deployment and any pull request without the label run it without --pending-mirror: a source
that browsers cannot read and that has no mirror stays an error there.

Checks:
- sources/<id>.yaml: required fields and types, https URLs, mirror at data/<id>.parquet, small, with mirror_sql;
- data/: every file is the mirror of a source;
- artifacts/<id>/: dashboard.html and meta.yaml (thumbnail.png optional), nothing else; meta.yaml schema; every
  source it cites exists and is read by the page;
- dashboard.html: a fragment (no <html>, <head>, <body>, no script file: the Host of the site loads BI Components),
  at most MAX_HTML_BYTES, whose <source-table> read only the mirrors and original files of the sources of meta.yaml.

What the HTML may do otherwise is not checked here: the site shows each artifact in a sandboxed frame of
BI Components (embedDashboard: opaque origin, no network, no access to the page), so tags, attributes and inline
scripts are free. Its queries go through the Host, which accepts only safe SQL on the tables of the artifact
(validateTableSpec); scripts/render.mjs renders every artifact and fails on any error, in the frame or in the Host.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import sys
import urllib.parse
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from catalog import (  # noqa: E402
    ARTIFACTS_DIR,
    BI_COMPONENTS_VERSION,
    DATA_DIR,
    ID_RE,
    ROOT,
    artifact_dirs,
    browser_urls,
    load_sources,
    load_yaml,
)

MAX_MIRROR_BYTES = 5_000_000
MAX_THUMBNAIL_BYTES = 300_000
MAX_HTML_BYTES = 200_000
LANGS = {"en", "fr"}
ARTIFACT_FILE = "dashboard.html"
ARTIFACT_FILES = (ARTIFACT_FILE, "meta.yaml", "thumbnail.png")

# Tags of a whole document: the build writes them around the fragment (the page of the site, the downloadable page),
# and the Host writes the document of the frame
DOCUMENT_TAGS = {"html", "head", "body", "title", "meta", "link", "base"}
# BI Components tags that send queries or credentials to a server: the Host of the gallery answers <source-table> only
FORBIDDEN_BI = {"source-api", "source-cube", "source-supabase"}
# Attributes of <source-table> whose value is an address the Host would download
BI_FORBIDDEN_ATTRS = {("source-table", "measures-file")}


class Page(HTMLParser):
    """Collects the elements of a page, in order, with their attributes and the text of style and script."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.elements: list[tuple[str, list[tuple[str, str | None]], int]] = []
        self.stack: list[str] = []
        self.raw: dict[int, str] = {}  # index of a style/script element -> its text
        self.declarations: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, attrs, self.getpos()[0]))
        if tag in ("style", "script"):
            self.raw[len(self.elements) - 1] = ""
        self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.elements.append((tag, attrs, self.getpos()[0]))

    def handle_endtag(self, tag):
        if tag in self.stack:
            while self.stack and self.stack.pop() != tag:
                pass

    def handle_data(self, data):
        if self.stack and self.stack[-1] in ("style", "script"):
            idx = max(self.raw)
            self.raw[idx] += data

    def handle_decl(self, decl):
        self.declarations.append(decl)


# Light or dark is the reader's choice, kept by the site (theme.js) and given to the frame of each artifact
# (setState({ theme })). A fragment that paints the page itself (html, body or :root) stays light around components
# that turned dark.
PAGE_SELECTOR_RE = re.compile(r"^(html|body|:root)(?![\w-])[^\s>+~]*$", re.I)
PAGE_COLOR_PROPS = {"color", "background", "background-color", "background-image"}


def page_style_errors(css: str, where: str) -> list[str]:
    """Colours and backgrounds set on html, body or :root in a <style>."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    errors = []
    for selectors, declarations in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        targets = [sel.strip() for sel in selectors.split(",") if PAGE_SELECTOR_RE.match(sel.strip())]
        if not targets:
            continue
        for declaration in declarations.split(";"):
            prop = declaration.split(":", 1)[0].strip().lower()
            if prop in PAGE_COLOR_PROPS:
                errors.append(f"{where} sets {prop} on {', '.join(targets)}: light or dark is the reader's choice (the"
                              " button of the site switches the theme of the frame); remove it, and write secondary"
                              " text with color-mix(in srgb, CanvasText 65%, transparent) or the --bic-* variables")
    return errors


def validate_html(html: str, meta: dict, sources: dict[str, dict]) -> list[str]:
    """Errors of one artifact fragment (dashboard.html)."""
    errors: list[str] = []
    size = len(html.encode("utf-8"))
    if size > MAX_HTML_BYTES:
        errors.append(f"is {size // 1000} KB, over {MAX_HTML_BYTES // 1000} KB")
    page = Page()
    page.feed(html)
    page.close()
    if page.declarations:
        errors.append("is a fragment: no <!DOCTYPE> (the build writes the document around it)")

    allowed_urls: dict[str, str] = {}
    url_to_source: dict[str, str] = {}
    for sid in meta.get("sources") or []:
        if sid in sources:
            for url, fmt in browser_urls(sid, sources[sid]).items():
                allowed_urls[url] = fmt
                url_to_source[url] = sid

    used_sources: set[str] = set()
    tables = 0
    for index, (tag, attrs, line) in enumerate(page.elements):
        where = f"line {line}: <{tag}>"
        values = {a: (v or "") for a, v in attrs}
        if tag in DOCUMENT_TAGS:
            errors.append(f"{where}: dashboard.html is a fragment (the content of <body>, with its <style> and inline"
                          " scripts): no <html>, <head>, <body>, <title>, <meta>, <link> or <base>")
            continue
        if tag == "script" and "src" in values:
            errors.append(f"{where}: no script file: the site loads BI Components {BI_COMPONENTS_VERSION} itself"
                          " (inline scripts are allowed)")
        if tag in FORBIDDEN_BI:
            errors.append(f"{where} is not allowed in the gallery (only <source-table> and <source-view> read data)")
        if tag == "style":
            errors += page_style_errors(page.raw.get(index, ""), where)
        if tag == "source-table":
            tables += 1
            for name in values:
                if (tag, name) in BI_FORBIDDEN_ATTRS:
                    errors.append(f"{where} attribute {name} is not allowed in the gallery")
            url = values.get("url", "")
            for required in ("name", "url", "format"):
                if not values.get(required):
                    errors.append(f"{where} needs {required}= (format is required: the library guesses it"
                                  " from the extension only)")
            if url and url not in allowed_urls:
                errors.append(f"{where} url {url} is neither the mirror (../../data/<source>.parquet) nor the"
                              " original_url of a source listed in meta.yaml")
            elif url:
                used_sources.add(url_to_source[url])
                expected = allowed_urls[url]
                if values.get("format") and values.get("format") != expected:
                    errors.append(f"{where} format=\"{values.get('format')}\" but {url} is {expected}")
                if expected not in ("parquet", "csv", "tsv", "json"):
                    errors.append(f"{where} {url} is {expected}, which the browser cannot read: use the mirror")

    if not tables:
        errors.append("reads no data: add the <source-table> of each source of meta.yaml")
    for sid in meta.get("sources") or []:
        if sid in sources and sid not in used_sources:
            errors.append(f"source {sid} is listed in meta.yaml but no <source-table> reads it")
    return errors


# --- meta.yaml and sources ------------------------------------------------------------------------------------

META_REQUIRED = {"id": str, "title": str, "description": str, "lang": str, "sources": list, "created": dt.date}
META_OPTIONAL = {"tags": list, "author": dict}
# The credit the author of a dashboard chose (save_artifact, author_name and author_url): a name or pseudonym shown on
# its page, and the https address it links to. Both public; optional.
AUTHOR_FIELDS = {"name": str, "url": str}
AUTHOR_NAME_MAX = 60
AUTHOR_URL_MAX = 200
SOURCE_REQUIRED = {
    "title": str, "description": str, "publisher": str, "homepage": str, "original_url": str, "format": str,
    "licence": str, "licence_url": str, "attribution": str, "update_frequency": str, "columns": list,
}
SOURCE_OPTIONAL = {"cors": bool, "size": str, "tags": list, "mirror": str, "mirror_sql": str,
                   "mirror_refreshed": dt.date, "notes": str, "temporal_coverage": str, "spatial_coverage": str}
SOURCE_FORMATS = {"parquet", "csv", "tsv", "json", "csv.gz"}


def check_fields(data: dict, required: dict, optional: dict, where: str) -> list[str]:
    errors = []
    for key, kind in required.items():
        if key not in data or data[key] in (None, "", []):
            errors.append(f"{where}: missing {key}")
        elif not isinstance(data[key], kind) or (kind is dt.date and isinstance(data[key], dt.datetime)):
            errors.append(f"{where}: {key} must be a {kind.__name__}")
    for key, kind in optional.items():
        if key in data and not isinstance(data[key], kind):
            errors.append(f"{where}: {key} must be a {kind.__name__}")
    for key in set(data) - set(required) - set(optional):
        errors.append(f"{where}: unknown field {key}")
    return errors


def validate_source(sid: str, source: dict) -> list[str]:
    where = f"sources/{sid}.yaml"
    errors = check_fields(source, SOURCE_REQUIRED, SOURCE_OPTIONAL, where)
    if not ID_RE.match(sid):
        errors.append(f"{where}: the file name must be a lowercase-dashed id")
    for key in ("homepage", "original_url", "licence_url"):
        if isinstance(source.get(key), str) and not source[key].startswith("https://"):
            errors.append(f"{where}: {key} must be an https URL")
    if source.get("format") not in SOURCE_FORMATS:
        errors.append(f"{where}: format must be one of {', '.join(sorted(SOURCE_FORMATS))}")
    for i, col in enumerate(source.get("columns") or []):
        if not isinstance(col, dict) or set(col) != {"name", "type", "description"}:
            errors.append(f"{where}: columns[{i}] needs exactly name, type and description")
    if source.get("mirror"):
        expected = f"data/{sid}.parquet"
        if source["mirror"] != expected:
            errors.append(f"{where}: mirror must be {expected}")
        path = ROOT / expected
        if not path.exists():
            errors.append(f"{where}: {expected} does not exist (run scripts/refresh_mirrors.py {sid})")
        elif path.stat().st_size > MAX_MIRROR_BYTES:
            errors.append(f"{where}: {expected} is over {MAX_MIRROR_BYTES / 1e6:.0f} MB")
        if "{input}" not in (source.get("mirror_sql") or ""):
            errors.append(f"{where}: a mirror needs mirror_sql reading {{input}}")
        if "mirror_refreshed" not in source:
            errors.append(f"{where}: a mirror needs mirror_refreshed")
    else:
        for key in ("mirror_sql", "mirror_refreshed"):
            if key in source:
                errors.append(f"{where}: {key} without mirror")
        # A source added by save_artifact that browsers cannot read as it is: its pull request is labelled
        # needs-mirror, and this check stays red until a maintainer adds data/<id>.parquet
        if source.get("cors") is not True:
            errors.append(f"{where}: needs mirror: without a mirror, the original must be readable by browsers"
                          " (cors: true); add data/<id>.parquet with mirror_sql (scripts/refresh_mirrors.py)")
        if source.get("format") == "csv.gz":
            errors.append(f"{where}: needs mirror: BI Components {BI_COMPONENTS_VERSION} cannot read csv.gz: add a mirror")
    return errors


def validate_meta(aid: str, meta: dict, sources: dict[str, dict]) -> list[str]:
    where = f"artifacts/{aid}/meta.yaml"
    errors = check_fields(meta, META_REQUIRED, META_OPTIONAL, where)
    if meta.get("id") != aid:
        errors.append(f"{where}: id must be the folder name, {aid}")
    if not ID_RE.match(aid):
        errors.append(f"artifacts/{aid}: the folder name must be a lowercase-dashed id")
    if meta.get("lang") not in LANGS:
        errors.append(f"{where}: lang must be one of {', '.join(sorted(LANGS))}")
    if isinstance(meta.get("title"), str) and len(meta["title"]) > 120:
        errors.append(f"{where}: title is over 120 characters")
    if isinstance(meta.get("description"), str) and len(meta["description"]) > 500:
        errors.append(f"{where}: description is over 500 characters")
    for sid in meta.get("sources") or []:
        if sid not in sources:
            errors.append(f"{where}: source {sid} does not exist in sources/")
    if len(set(meta.get("sources") or [])) != len(meta.get("sources") or []):
        errors.append(f"{where}: a source is listed twice")
    if isinstance(meta.get("author"), dict):
        errors += author_problems(meta["author"], where)
    return errors


def author_problems(author: dict, where: str) -> list[str]:
    """The credit of a dashboard: name (a name or pseudonym, plain text) and, optionally, url (https)."""
    errors = check_fields(author, {"name": str}, {"url": str}, f"{where}: author")
    name, url = author.get("name"), author.get("url")
    if isinstance(name, str) and (len(name.strip()) != len(name) or len(name) > AUTHOR_NAME_MAX
                                  or re.search(r"[<>\x00-\x1f\x7f]", name)):
        errors.append(f"{where}: author name is plain text of at most {AUTHOR_NAME_MAX} characters, without < >")
    if isinstance(url, str) and (len(url) > AUTHOR_URL_MAX or not re.fullmatch(r"https://[^\s<>\"'`]+", url)
                                 or not urllib.parse.urlsplit(url).hostname):
        errors.append(f"{where}: author url is an https address of at most {AUTHOR_URL_MAX} characters")
    return errors


def validate_artifact(folder: Path, sources: dict[str, dict]) -> list[str]:
    aid = folder.name
    errors = []
    for required in (ARTIFACT_FILE, "meta.yaml"):
        if not (folder / required).exists():
            errors.append(f"artifacts/{aid}: missing {required}")
    for extra in sorted(p.name for p in folder.iterdir() if p.name not in ARTIFACT_FILES):
        errors.append(f"artifacts/{aid}: unexpected file {extra} (an artifact is {', '.join(ARTIFACT_FILES)})")
    thumb = folder / "thumbnail.png"
    if thumb.exists():
        head = thumb.read_bytes()[:8]
        if head != b"\x89PNG\r\n\x1a\n":
            errors.append(f"artifacts/{aid}/thumbnail.png is not a PNG")
        if thumb.stat().st_size > MAX_THUMBNAIL_BYTES:
            errors.append(f"artifacts/{aid}/thumbnail.png is over {MAX_THUMBNAIL_BYTES // 1000} KB")
    if errors:
        return errors
    meta = load_yaml(folder / "meta.yaml")
    html = (folder / ARTIFACT_FILE).read_text(encoding="utf-8")
    return check_artifact(aid, meta, html, sources)


def check_artifact(aid: str, meta: dict, html: str, sources: dict[str, dict]) -> list[str]:
    """Errors of one artifact given as data: its meta.yaml (parsed) and its dashboard.html (a fragment). The files of
    the repository go through here, and so does save_artifact of the MCP server (mcp/), before it opens a pull
    request: one set of rules."""
    errors = validate_meta(aid, meta, sources)
    errors += [f"artifacts/{aid}/{ARTIFACT_FILE}: {e}" for e in validate_html(html, meta, sources)]
    return errors


def validate_all() -> list[str]:
    sources = load_sources()
    errors = []
    for sid, source in sources.items():
        errors += validate_source(sid, source)
    mirrors = {s.get("mirror") for s in sources.values() if s.get("mirror")}
    if DATA_DIR.exists():
        for path in sorted(DATA_DIR.iterdir()):
            if f"data/{path.name}" not in mirrors:
                errors.append(f"data/{path.name} is not the mirror of any source")
    if ARTIFACTS_DIR.exists():
        for path in sorted(ARTIFACTS_DIR.iterdir()):
            if not path.is_dir():
                errors.append(f"artifacts/{path.name}: only folders belong in artifacts/")
    for folder in artifact_dirs():
        errors += validate_artifact(folder, sources)
    return errors


PENDING_MIRROR = re.compile(r"^sources/([^/]+)\.yaml: needs mirror: ")


def main(argv: list[str]) -> int:
    errors = validate_all()
    # A source added by save_artifact that only a maintainer can mirror (data/<id>.parquet): with --pending-mirror,
    # these errors, and these only, wait for the maintainer instead of failing (lines PENDING, sources in $GITHUB_OUTPUT)
    pending = [e for e in errors if PENDING_MIRROR.match(e)] if "--pending-mirror" in argv else []
    errors = [e for e in errors if e not in pending]
    for e in errors:
        print(f"ERROR {e}")
    for e in pending:
        print(f"PENDING {e}")
    sources = sorted({PENDING_MIRROR.match(e)[1] for e in pending})
    if sources:
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                f.write(f"pending_sources={','.join(sources)}\n")
        if os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
                f.write("### Waiting for the mirror (en attente du miroir)\n\n"
                        "This pull request is labelled `needs-mirror`: browsers cannot read these sources as they are."
                        " The review adds `data/<id>.parquet` with `mirror_sql` (`scripts/refresh_mirrors.py`)"
                        " before the merge; nothing to do for the author. Until then the CI does not fail for this.\n\n"
                        + "".join(f"- `{sid}`: {e.split(': needs mirror: ', 1)[1]}\n"
                                  for sid in sources for e in pending if PENDING_MIRROR.match(e)[1] == sid) + "\n")
    n_sources = len(load_sources())
    n_artifacts = len(artifact_dirs())
    print(f"{n_sources} sources, {n_artifacts} artifacts: {len(errors)} error(s)"
          + (f", {len(sources)} source(s) waiting for a mirror" if sources else ""))
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
