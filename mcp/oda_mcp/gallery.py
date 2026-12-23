"""From the HTML of a Claude artifact to the files of the gallery.

A Claude artifact is a whole page: its script line of BI Components, no source tag. In Claude, BI Components sees
`window.claude` and asks the `run_queries` tool of this connector, which reads the tables of the catalog. In the
gallery, an artifact is a fragment, artifacts/<id>/dashboard.html: the Host of the site shows it in a sandboxed frame
(it loads BI Components itself) and DuckDB-WASM reads the files in the Host. `gallery_fragment` keeps the content of
<body>, the <style> and inline scripts of <head>, drops the script files and the rest of <head>, and adds one
`<source-table>` per source, named by its table, reading the mirror of the source when it has one, else its original
file:

    <source-table name="owid_co2" url="../../data/owid-co2.parquet" format="parquet"></source-table>

Nothing else changes, so the components, their table="owid_co2" and the <source-view>s of the page read the
same tables in both places.
"""

from __future__ import annotations

import datetime as dt
import html as html_lib
import re
from html.parser import HTMLParser

import yaml

from .repo import table_name

SOURCE_TAGS = ("source-table", "source-api", "source-cube", "source-supabase")


class _Scan(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tags: list[tuple[str, dict[str, str | None], tuple[int, int]]] = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs), self.getpos()))

    handle_startendtag = handle_starttag


def scan(html: str) -> list[tuple[str, dict[str, str | None], tuple[int, int]]]:
    parser = _Scan()
    parser.feed(html)
    parser.close()
    return parser.tags


def page_lang(html: str) -> str | None:
    for tag, attrs, _ in scan(html):
        if tag == "html":
            return attrs.get("lang")
    return None


def tables_used(html: str) -> set[str]:
    """The table="..." of the components of a page (its <source-view>s included as names)."""
    return {attrs["table"] for tag, attrs, _ in scan(html) if attrs.get("table") and tag != "source-view"}


def source_problems(html: str) -> list[str]:
    """What the Claude version may not hold: a source tag (the gallery version gets its own)."""
    return [f"line {pos[0]}: <{tag}>: write no source tag; table=\"<table>\" reads the catalog, and save_artifact adds "
            "the <source-table> of the gallery itself" for tag, _, pos in scan(html) if tag in SOURCE_TAGS]


def source_table(sid: str, source: dict) -> str:
    if source.get("mirror"):
        url, fmt = f"../../data/{sid}.parquet", "parquet"
    else:
        url, fmt = source["original_url"], source.get("format", "csv")
    return (f'<source-table name="{table_name(sid)}" url="{html_lib.escape(url, quote=True)}" '
            f'format="{html_lib.escape(fmt, quote=True)}"></source-table>')


_HEAD_KEPT = re.compile(r"<style\b[^>]*>.*?</style\s*>|<script\b(?![^>]*\bsrc\s*=)[^>]*>.*?</script\s*>", re.I | re.S)
_SCRIPT_FILE = re.compile(r"<script\b[^>]*\bsrc\s*=[^>]*>\s*</script\s*>", re.I | re.S)


def fragment(html: str) -> str:
    """The fragment of a whole page: the <style> and inline scripts of <head>, then the content of <body> without its
    script files (the gallery loads BI Components itself)."""
    head = re.search(r"<head\b[^>]*>(.*?)</head\s*>", html, re.I | re.S)
    body = re.search(r"<body\b[^>]*>(.*?)(?:</body\s*>|\Z)", html, re.I | re.S)
    if not body:
        raise ValueError("The page needs a <body>: write a whole HTML document (<!DOCTYPE html>, <html lang>, <head>, <body>).")
    kept = [m.group(0).strip() for m in _HEAD_KEPT.finditer(head.group(1))] if head else []
    content = _SCRIPT_FILE.sub("", body.group(1)).strip()
    return "\n".join([*kept, content]) + "\n"


def gallery_fragment(html: str, sources: dict[str, dict], sids: list[str]) -> str:
    """artifacts/<id>/dashboard.html: the fragment of the page, with the <source-table> of each source first in it
    (after the <style> and scripts of <head>)."""
    block = "\n".join(source_table(sid, sources[sid]) for sid in sids)
    head = re.search(r"<head\b[^>]*>(.*?)</head\s*>", html, re.I | re.S)
    kept = [m.group(0).strip() for m in _HEAD_KEPT.finditer(head.group(1))] if head else []
    out = fragment(html)
    prefix = "\n".join(kept)
    rest = out[len(prefix):].lstrip("\n") if prefix and out.startswith(prefix) else out
    return "\n".join([*([prefix] if prefix else []), block, rest])


def slug(title: str) -> str:
    words = re.sub(r"[^a-z0-9]+", "-", _ascii(title.lower())).strip("-")
    return re.sub(r"-{2,}", "-", words)[:60].strip("-") or "artifact"


def _ascii(text: str) -> str:
    import unicodedata
    return unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()


def meta_yaml(meta: dict) -> str:
    return yaml.safe_dump(meta, sort_keys=False, allow_unicode=True, width=110)


def source_yaml(source: dict) -> str:
    return yaml.safe_dump(source, sort_keys=False, allow_unicode=True, width=110)


def make_meta(aid: str, title: str, description: str, lang: str, sids: list[str], tags: list[str],
              created: dt.date | None = None, author: dict | None = None) -> dict:
    meta = {"id": aid, "title": title, "description": description, "lang": lang, "sources": list(sids),
            "created": created or dt.date.today()}
    if tags:
        meta["tags"] = list(tags)
    if author:
        meta["author"] = dict(author)
    return meta
