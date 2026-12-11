"""Validate the catalog of sources and every artifact of the gallery.

    python scripts/validate.py            # everything; exit code 1 on any error
    python scripts/validate.py --update-manifest   # refresh scripts/bi-components.tags.json from jsDelivr

Checks:
- sources/<id>.yaml: required fields and types, https URLs, mirror at data/<id>.parquet, small, with mirror_sql;
- data/: every file is the mirror of a source;
- artifacts/<id>/: index.html and meta.yaml (thumbnail.png optional), nothing else; meta.yaml schema; every
  source it cites exists and is read by the page;
- index.html against the allowlist of the gallery (see ALLOWED_* below and README.md, "Security rules").
"""

from __future__ import annotations

import datetime as dt
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from catalog import (  # noqa: E402
    ARTIFACTS_DIR,
    BI_COMPONENTS_CSS,
    BI_COMPONENTS_SCRIPT,
    BI_COMPONENTS_VERSION,
    DATA_DIR,
    ID_RE,
    ROOT,
    artifact_dirs,
    browser_urls,
    load_sources,
    load_yaml,
)

TAGS_FILE = Path(__file__).resolve().parent / "bi-components.tags.json"
MAX_MIRROR_BYTES = 5_000_000
MAX_THUMBNAIL_BYTES = 300_000
LANGS = {"en", "fr"}

# --- HTML allowlist -------------------------------------------------------------------------------------------

# Plain HTML for text and layout. No form, no embedded content (img, iframe, object, embed, video, svg...).
ALLOWED_HTML = {
    "html", "head", "body", "meta", "title", "link", "style", "script",
    "main", "header", "footer", "section", "article", "aside", "nav", "div", "span",
    "h1", "h2", "h3", "h4", "h5", "h6", "p", "br", "hr", "blockquote", "pre", "code",
    "ul", "ol", "li", "dl", "dt", "dd",
    "a", "strong", "em", "b", "i", "u", "s", "small", "sub", "sup", "mark", "abbr", "time", "q", "cite",
    "table", "caption", "thead", "tbody", "tfoot", "tr", "th", "td", "colgroup", "col",
    "figure", "figcaption", "details", "summary",
}
# BI Components tags that send queries or credentials to a server: never in the gallery.
FORBIDDEN_BI = {"source-api", "source-cube", "source-supabase"}
EXPLICITLY_FORBIDDEN = {"iframe", "object", "embed", "form", "input", "button", "select", "textarea", "img",
                        "svg", "math", "video", "audio", "canvas", "base", "frame", "frameset", "applet",
                        "portal", "template", "slot", "noscript"}

GLOBAL_ATTRS = {"id", "class", "style", "title", "lang", "dir", "hidden", "role", "tabindex", "translate"}
HTML_ATTRS = {
    "html": {"lang"},
    "meta": {"charset", "name", "content"},
    "link": {"rel", "href"},
    "script": {"src", "defer"},
    "a": {"href", "target", "rel", "hreflang"},
    "td": {"colspan", "rowspan", "headers"},
    "th": {"colspan", "rowspan", "headers", "scope", "abbr"},
    "col": {"span"}, "colgroup": {"span"},
    "ol": {"start", "reversed", "type"},
    "time": {"datetime"}, "details": {"open"}, "blockquote": {"cite"}, "q": {"cite"},
}
META_NAMES = {"viewport", "description", "author", "keywords"}
# Attributes of BI Components whose value is a URL the library fetches or links to.
BI_FORBIDDEN_ATTRS = {("source-table", "measures-file")}
SIZE_ATTRS = {"height", "max-height"}
SIZE_RE = re.compile(r"^\d+(\.\d+)?(px|em|rem|vh|%)$")
URL_ATTRS = {"href", "src", "cite", "link", "url"}
BAD_SCHEME_RE = re.compile(r"^(javascript|vbscript|data|file|blob|filesystem):", re.I)
CSS_FORBIDDEN_RE = re.compile(r"@import|url\s*\(|expression\s*\(|behavior\s*:|-moz-binding|</", re.I)


def bi_tags() -> dict[str, set[str]]:
    data = json.loads(TAGS_FILE.read_text(encoding="utf-8"))
    if data.get("version") != BI_COMPONENTS_VERSION:
        raise SystemExit(f"{TAGS_FILE.name} is for bi-components {data.get('version')}, "
                         f"expected {BI_COMPONENTS_VERSION}: run --update-manifest")
    return {tag: set(attrs) for tag, attrs in data["tags"].items()}


class Page(HTMLParser):
    """Collects the elements of a page, in order, with their attributes and the text of style and script."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.elements: list[tuple[str, list[tuple[str, str | None]], int]] = []
        self.stack: list[str] = []
        self.raw: dict[int, str] = {}  # index of a style/script element -> its text
        self.declarations: list[str] = []
        self.others: list[str] = []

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

    def handle_pi(self, data):
        self.others.append("processing instruction")

    def unknown_decl(self, data):
        self.others.append(f"declaration {data[:30]}")


# Light or dark is the reader's choice, kept by the gallery: the build writes <html data-theme="light"> and the
# light/dark button of the footer switches it (BI Components follow data-theme through Canvas and CanvasText). A page
# that paints html or body itself stays white around components that turned dark, and one that sets data-theme
# itself overrides the reader. Its font is Inter, from bi-components.js.
PAGE_SELECTOR_RE = re.compile(r"^(html|body|:root)(?![\w-])[^\s>+~]*$", re.I)
PAGE_COLOR_PROPS = {"color", "background", "background-color", "background-image"}
PAGE_FONT_PROPS = {"font", "font-family"}


def page_style_errors(css: str, where: str, selector: str | None = None) -> list[str]:
    """Colours, backgrounds and fonts set on html, body or :root, in a <style> (selector None) or in the style=""
    of <html> or <body> (selector given)."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    blocks = [(selector, css)] if selector else re.findall(r"([^{}]+)\{([^{}]*)\}", css)
    errors = []
    for selectors, declarations in blocks:
        targets = [sel.strip() for sel in selectors.split(",") if PAGE_SELECTOR_RE.match(sel.strip())]
        if not targets:
            continue
        for declaration in declarations.split(";"):
            prop = declaration.split(":", 1)[0].strip().lower()
            if prop in PAGE_COLOR_PROPS:
                errors.append(f"{where} sets {prop} on {', '.join(targets)}: light or dark is the reader's choice (the"
                              " button of the gallery switches data-theme, which BI Components follow); remove it, and write secondary text with"
                              " color-mix(in srgb, CanvasText 65%, transparent) or the --bic-* variables")
            elif prop in PAGE_FONT_PROPS:
                errors.append(f"{where} sets {prop} on {', '.join(targets)}: bi-components.js gives the page its font"
                              " (Inter); keep only sizes and margins")
    return errors


def check_url_value(value: str) -> str | None:
    cleaned = re.sub(r"[\x00-\x20]", "", value)
    if BAD_SCHEME_RE.match(cleaned):
        return "uses a forbidden URL scheme"
    return None


def validate_html(html: str, meta: dict, sources: dict[str, dict], tags: dict[str, set[str]]) -> list[str]:
    """Errors of one artifact page against the allowlist."""
    errors: list[str] = []
    page = Page()
    page.feed(html)
    page.close()

    if not any(d.lower() == "doctype html" for d in page.declarations):
        errors.append("must start with <!DOCTYPE html>")
    for other in page.others:
        errors.append(f"{other} not allowed")

    allowed_urls: dict[str, str] = {}
    for sid in meta.get("sources") or []:
        if sid in sources:
            allowed_urls.update(browser_urls(sid, sources[sid]))
    url_to_source = {}
    for sid in meta.get("sources") or []:
        if sid in sources:
            for u in browser_urls(sid, sources[sid]):
                url_to_source[u] = sid

    scripts = 0
    used_sources: set[str] = set()
    for index, (tag, attrs, line) in enumerate(page.elements):
        where = f"line {line}: <{tag}>"
        names = [a for a, _ in attrs]
        values = {a: (v or "") for a, v in attrs}
        if len(set(names)) != len(names):
            errors.append(f"{where} has a duplicated attribute")

        is_bi = tag in tags
        if tag in FORBIDDEN_BI:
            errors.append(f"{where} is not allowed in the gallery (only <source-table> and <source-view> read data)")
            continue
        if tag in EXPLICITLY_FORBIDDEN or (not is_bi and tag not in ALLOWED_HTML):
            errors.append(f"{where} is not an allowed tag")
            continue

        for name, value in values.items():
            if name.startswith("on"):
                errors.append(f"{where} event handler attribute {name} is not allowed")
                continue
            if "javascript" in re.sub(r"[\x00-\x20\\]", "", value).lower().replace("&colon;", ":"):
                errors.append(f"{where} attribute {name} contains 'javascript'")
            if name in URL_ATTRS and check_url_value(value):
                errors.append(f"{where} attribute {name} {check_url_value(value)}")
            if name == "data-theme":
                errors.append(f"{where} data-theme is not allowed: light or dark is the reader's choice, set by the"
                              " gallery (the build writes data-theme=\"light\" and the button of the footer switches it)")
                continue
            if name.startswith(("aria-", "data-")) and not name.startswith("data-pagefind"):
                continue
            if name in GLOBAL_ATTRS:
                continue
            if is_bi:
                if (tag, name) in BI_FORBIDDEN_ATTRS:
                    errors.append(f"{where} attribute {name} is not allowed in the gallery")
                elif name not in tags[tag] and not name.startswith("param-"):
                    errors.append(f"{where} unknown attribute {name} (BI Components {BI_COMPONENTS_VERSION}"
                                  f" would ignore it silently)")
            elif name not in HTML_ATTRS.get(tag, set()):
                errors.append(f"{where} attribute {name} is not allowed")

        if "style" in values and CSS_FORBIDDEN_RE.search(values["style"]):
            errors.append(f"{where} style attribute uses @import, url() or another forbidden construct")
        for name in SIZE_ATTRS & set(values):
            if is_bi and not SIZE_RE.match(values[name].strip()):
                errors.append(f"{where} {name}=\"{values[name]}\" needs a unit, such as 400px")

        if tag == "html" and values.get("lang") != meta.get("lang"):
            errors.append(f"{where} lang=\"{values.get('lang')}\" must be the lang of meta.yaml ({meta.get('lang')})")
        if tag == "meta":
            if "http-equiv" in values or ("charset" not in values and values.get("name") not in META_NAMES):
                errors.append(f"{where} only charset, viewport, description, author and keywords are allowed"
                              " (the build adds the Content-Security-Policy)")
        if tag == "link" and not (values.get("rel") == "stylesheet" and values.get("href") == BI_COMPONENTS_CSS):
            errors.append(f"{where} only <link rel=\"stylesheet\" href=\"{BI_COMPONENTS_CSS}\"> is allowed")
        if tag == "script":
            scripts += 1
            if values.get("src") != BI_COMPONENTS_SCRIPT:
                errors.append(f"{where} only <script src=\"{BI_COMPONENTS_SCRIPT}\"> is allowed")
            if page.raw.get(index, "").strip():
                errors.append(f"{where} inline scripts are not allowed")
        if tag == "style" and CSS_FORBIDDEN_RE.search(page.raw.get(index, "")):
            errors.append(f"{where} @import, url() and other external or scripted CSS are not allowed")
        if tag == "style":
            errors += page_style_errors(page.raw.get(index, ""), where)
        if tag in ("html", "body") and values.get("style"):
            errors += page_style_errors(values["style"], where, selector=tag)
        if tag == "a" and "href" in values:
            href = values["href"].strip()
            if re.match(r"^[a-z][a-z0-9+.-]*:", href, re.I) and not re.match(r"^(https?|mailto):", href, re.I):
                errors.append(f"{where} href must be https, http, mailto, relative or #")
        if tag == "data-table" and "link" in values and not values["link"].startswith("https://"):
            errors.append(f"{where} link must start with https://")
        if tag == "source-table":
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

    if scripts != 1:
        errors.append(f"must load exactly one script, {BI_COMPONENTS_SCRIPT} (found {scripts})")
    for sid in meta.get("sources") or []:
        if sid in sources and sid not in used_sources:
            errors.append(f"source {sid} is listed in meta.yaml but no <source-table> reads it")
    return errors


# --- meta.yaml and sources ------------------------------------------------------------------------------------

META_REQUIRED = {"id": str, "title": str, "description": str, "lang": str, "sources": list, "created": dt.date}
META_OPTIONAL = {"tags": list}
SOURCE_REQUIRED = {
    "title": str, "description": str, "publisher": str, "homepage": str, "original_url": str, "format": str,
    "licence": str, "licence_url": str, "attribution": str, "update_frequency": str, "columns": list,
}
SOURCE_OPTIONAL = {"cors": bool, "size": str, "tags": list, "mirror": str, "mirror_sql": str,
                   "mirror_refreshed": dt.date, "notes": str}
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
    return errors


def validate_artifact(folder: Path, sources: dict[str, dict], tags: dict[str, set[str]]) -> list[str]:
    aid = folder.name
    errors = []
    for required in ("index.html", "meta.yaml"):
        if not (folder / required).exists():
            errors.append(f"artifacts/{aid}: missing {required}")
    for extra in sorted(p.name for p in folder.iterdir() if p.name not in ("index.html", "meta.yaml", "thumbnail.png")):
        errors.append(f"artifacts/{aid}: unexpected file {extra} (an artifact is index.html, meta.yaml and thumbnail.png)")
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
    html = (folder / "index.html").read_text(encoding="utf-8")
    return check_artifact(aid, meta, html, sources, tags)


def check_artifact(aid: str, meta: dict, html: str, sources: dict[str, dict], tags: dict[str, set[str]]) -> list[str]:
    """Errors of one artifact given as data: its meta.yaml (parsed) and its index.html. The files of the
    repository go through here, and so does save_artifact of the MCP server (mcp/), before it opens a pull
    request: one set of rules."""
    errors = validate_meta(aid, meta, sources)
    errors += [f"artifacts/{aid}/index.html: {e}" for e in validate_html(html, meta, sources, tags)]
    return errors


def validate_all() -> list[str]:
    sources = load_sources()
    tags = bi_tags()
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
        errors += validate_artifact(folder, sources, tags)
    return errors


def update_manifest() -> None:
    import urllib.request
    url = f"https://cdn.jsdelivr.net/npm/bi-components@{BI_COMPONENTS_VERSION}/dist/bi-components.manifest.json"
    with urllib.request.urlopen(url, timeout=60) as r:
        manifest = json.load(r)
    out = {
        "name": manifest["name"], "version": manifest["version"],
        "note": "Generated by scripts/validate.py --update-manifest from dist/bi-components.manifest.json of the"
                " npm package: tag -> attribute names.",
        "tags": {t: sorted(v.get("attributes", {})) for t, v in manifest["tags"].items()},
    }
    TAGS_FILE.write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {TAGS_FILE.relative_to(ROOT)} for bi-components {manifest['version']}")


def main() -> int:
    if "--update-manifest" in sys.argv:
        update_manifest()
        return 0
    errors = validate_all()
    for e in errors:
        print(f"ERROR {e}")
    n_sources = len(load_sources())
    n_artifacts = len(artifact_dirs())
    print(f"{n_sources} sources, {n_artifacts} artifacts: {len(errors)} error(s)")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
