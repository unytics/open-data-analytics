"""Tests of the gallery rules: the repository validates, and unsafe or broken artifacts are refused."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import validate  # noqa: E402
from catalog import BI_COMPONENTS_CSS, BI_COMPONENTS_SCRIPT, load_sources  # noqa: E402

SOURCES = load_sources()
TAGS = validate.bi_tags()
META = {"id": "x", "title": "T", "description": "D", "lang": "en", "sources": ["owid-co2"], "created": None}
TABLE = '<source-table name="co2" format="parquet" url="../../data/owid-co2.parquet"></source-table>'


def page(body: str = "", head: str = "", table: str = TABLE, script: str | None = None) -> str:
    script = script if script is not None else f'<script src="{BI_COMPONENTS_SCRIPT}" defer></script>'
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>t</title>
<link rel="stylesheet" href="{BI_COMPONENTS_CSS}">{script}{head}</head>
<body><h1>Title</h1>{table}
<score-card title="World" table="co2" measure="max(co2)" format="int"></score-card>{body}</body></html>"""


def errors(html: str, meta: dict | None = None) -> list[str]:
    return validate.validate_html(html, meta or META, SOURCES, TAGS)


def test_repository_is_valid():
    assert validate.validate_all() == []


def test_minimal_page_is_valid():
    assert errors(page()) == []


@pytest.mark.parametrize("body, expected", [
    ("<script>alert(1)</script>", "exactly one script"),
    ('<script src="https://evil.example/x.js"></script>', "only <script src"),
    ('<div onclick="alert(1)">x</div>', "event handler"),
    ('<a href="javascript:alert(1)">x</a>', "javascript"),
    ('<a href=" jAvAsCrIpT:alert(1)">x</a>', "javascript"),
    ('<a href="data:text/html,hi">x</a>', "forbidden URL scheme"),
    ('<iframe src="https://example.com"></iframe>', "not an allowed tag"),
    ("<object data=x></object>", "not an allowed tag"),
    ("<embed src=x>", "not an allowed tag"),
    ('<form action="https://example.com"><input name=a></form>', "not an allowed tag"),
    ('<img src="https://example.com/x.png">', "not an allowed tag"),
    ("<svg><script>alert(1)</script></svg>", "not an allowed tag"),
    ("<base href='https://evil.example/'>", "not an allowed tag"),
    ('<source-api url="https://evil.example/q"></source-api>', "not allowed in the gallery"),
    ('<source-cube url="https://x" token="t"></source-cube>', "not allowed in the gallery"),
    ('<bar-chart table="co2" measure="max(co2)" by="country" metric="x"></bar-chart>', "unknown attribute metric"),
    ('<data-table table="co2" by="country" max-height="380"></data-table>', "needs a unit"),
    ('<data-table table="co2" by="country" link="http://x/{country}"></data-table>', "link must start with https"),
    ('<div style="background:url(https://evil.example/x)">x</div>', "style attribute"),
    ('<span data-x="1" foo="bar">x</span>', "attribute foo is not allowed"),
])
def test_unsafe_body_is_refused(body, expected):
    assert any(expected in e for e in errors(page(body))), errors(page(body))


@pytest.mark.parametrize("head, expected", [
    ('<meta http-equiv="Content-Security-Policy" content="default-src *">', "only charset"),
    ('<meta http-equiv="refresh" content="0;url=https://evil.example">', "only charset"),
    ('<link rel="stylesheet" href="https://evil.example/x.css">', "only <link"),
    ("<style>@import url(https://evil.example/x.css);</style>", "@import"),
    ('<script src="https://cdn.jsdelivr.net/npm/bi-components@1.11.0/dist/bi-components.js"></script>', "only <script src"),
])
def test_unsafe_head_is_refused(head, expected):
    assert any(expected in e for e in errors(page(head=head))), errors(page(head=head))


@pytest.mark.parametrize("css, expected", [
    ("body{color:#14181f;background:#fff}", "sets color on body"),
    ("html,body{background-color:white}", "sets background-color on html"),
    (":root{color:black}", "sets color on :root"),
    ("@media (min-width:600px){body.page{background:#fafafa}}", "sets background on body.page"),
    ("body{font-family:Georgia,serif}", "sets font-family on body"),
    ("/* x */ body { margin:0; font: 16px Inter }", "sets font on body"),
])
def test_page_colours_and_fonts_are_refused(css, expected):
    html = page(head=f"<style>{css}</style>")
    assert any(expected in e for e in errors(html)), errors(html)


def test_page_colours_in_a_style_attribute_are_refused():
    html = page().replace("<body>", '<body style="background:#fff">')
    assert any("sets background on body" in e for e in errors(html)), errors(html)


@pytest.mark.parametrize("old, new", [
    ('<html lang="en">', '<html lang="en" data-theme="dark">'),
    ("<body>", '<body data-theme="light">'),
])
def test_a_page_cannot_set_its_own_theme(old, new):
    html = page().replace(old, new)
    assert html != page()
    assert any("data-theme is not allowed" in e for e in errors(html)), errors(html)


def test_typography_and_relative_colours_are_allowed():
    css = ("body{margin:0;padding:24px}h1{font-size:30px}.note{font-size:13px;color:color-mix(in srgb,CanvasText 65%,"
           "transparent)}p.body{color:var(--bic-muted)}")
    assert errors(page(head=f"<style>{css}</style>")) == []


def test_inline_script_content_is_refused():
    html = page(script=f'<script src="{BI_COMPONENTS_SCRIPT}">alert(1)</script>')
    assert any("inline scripts" in e for e in errors(html))


@pytest.mark.parametrize("table, expected", [
    ('<source-table name="co2" format="csv" url="https://evil.example/x.csv"></source-table>', "neither the mirror"),
    ('<source-table name="co2" url="../../data/owid-co2.parquet"></source-table>', "needs format"),
    ('<source-table name="co2" format="csv" url="../../data/owid-co2.parquet"></source-table>', 'format="csv" but'),
    ('<source-table name="co2" format="parquet" url="../../data/dvf-paris-2025.parquet"></source-table>',
     "neither the mirror"),
    ('<source-table name="co2" format="parquet" url="../../data/owid-co2.parquet" measures-file="m.json">'
     "</source-table>", "measures-file"),
])
def test_data_urls_are_limited_to_the_catalog(table, expected):
    assert any(expected in e for e in errors(page(table=table))), errors(page(table=table))


def test_original_url_with_its_format_is_allowed():
    url = SOURCES["owid-co2"]["original_url"]
    assert errors(page(table=f'<source-table name="co2" format="csv" url="{url}"></source-table>')) == []


def test_unreadable_original_is_refused():
    meta = {**META, "sources": ["dvf-paris-2025"]}
    url = SOURCES["dvf-paris-2025"]["original_url"]
    html = page(table=f'<source-table name="co2" format="csv.gz" url="{url}"></source-table>')
    assert any("cannot read" in e for e in errors(html, meta))


def test_listed_source_must_be_read():
    meta = {**META, "sources": ["owid-co2", "usgs-earthquakes-month"]}
    assert any("no <source-table> reads it" in e for e in errors(page(), meta))


def test_lang_must_match_meta():
    assert any("lang" in e for e in errors(page(), {**META, "lang": "fr"}))


def test_meta_schema():
    meta = {"id": "other", "title": "T", "lang": "de", "sources": ["nope"], "extra": 1}
    errs = validate.validate_meta("x", meta, SOURCES)
    for expected in ("missing description", "missing created", "id must be the folder name", "lang must be",
                     "source nope does not exist", "unknown field extra"):
        assert any(expected in e for e in errs), (expected, errs)


def test_source_schema():
    source = {k: v for k, v in SOURCES["usgs-earthquakes-month"].items() if k != "licence"}
    source["original_url"] = "http://insecure.example/x.csv"
    source["cors"] = False
    errs = validate.validate_source("usgs-earthquakes-month", source)
    for expected in ("missing licence", "original_url must be an https URL", "cors: true"):
        assert any(expected in e for e in errs), (expected, errs)


def test_mirror_must_be_at_its_place():
    source = {**SOURCES["owid-co2"], "mirror": "data/elsewhere.parquet"}
    assert any("mirror must be data/owid-co2.parquet" in e for e in validate.validate_source("owid-co2", source))
