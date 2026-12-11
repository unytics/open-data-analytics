"""From the HTML of a Claude artifact to the files of the gallery.

A Claude artifact and a page of the gallery are the same HTML. In Claude it has no source tag: BI Components sees
`window.claude` and asks the `run_queries` tool of this connector, which reads the tables of the catalog. In the
gallery, DuckDB-WASM reads the files in the browser: `gallery_html` adds one `<source-table>` per source at the
start of <body>, named by its table, reading the mirror of the source when it has one, else its original file:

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


def gallery_html(html: str, sources: dict[str, dict], sids: list[str]) -> str:
    """The page of the gallery: the same HTML, with the <source-table> of each source after <body>."""
    block = "\n".join(source_table(sid, sources[sid]) for sid in sids)
    match = re.search(r"<body\b[^>]*>", html, re.I)
    if not match:
        raise ValueError("The page needs a <body>: write a whole HTML document (<!DOCTYPE html>, <html lang>, <head>, <body>).")
    return f"{html[:match.end()]}\n{block}{html[match.end():]}"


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
              created: dt.date | None = None) -> dict:
    meta = {"id": aid, "title": title, "description": description, "lang": lang, "sources": list(sids),
            "created": created or dt.date.today()}
    if tags:
        meta["tags"] = list(tags)
    return meta
