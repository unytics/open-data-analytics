"""Tests of the gallery rules: the repository validates, and broken artifacts are refused. What an artifact may do in
its sandboxed frame (tags, attributes, inline scripts) is free: tests/render.test.mjs checks the sandbox."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import validate  # noqa: E402
from catalog import load_sources  # noqa: E402

SOURCES = load_sources()
META = {"id": "x", "title": "T", "description": "D", "lang": "en", "sources": ["owid-co2"], "created": None}
TABLE = '<source-table name="co2" format="parquet" url="../../data/owid-co2.parquet"></source-table>'


def fragment(body: str = "", table: str = TABLE) -> str:
    return f"""<style>.lede{{font-size:16px}}</style>
<h1>Title</h1>{table}
<score-card title="World" table="co2" measure="max(co2)" format="int"></score-card>{body}"""


def errors(html: str, meta: dict | None = None) -> list[str]:
    return validate.validate_html(html, meta or META, SOURCES)


def test_repository_is_valid():
    assert validate.validate_all() == []


def test_minimal_fragment_is_valid():
    assert errors(fragment()) == []


@pytest.mark.parametrize("body", [
    "<script>document.querySelector('h1').textContent += '!'</script>",
    '<div onclick="alert(1)">x</div>',
    '<img src="data:image/png;base64,AA==" alt="">',
    '<svg viewBox="0 0 10 10"><circle r="4"></circle></svg>',
    '<bar-chart table="co2" measure="max(co2)" by="country" anything="x"></bar-chart>',
])
def test_anything_runs_in_the_sandbox(body):
    assert errors(fragment(body)) == []


@pytest.mark.parametrize("html, expected", [
    ("<!DOCTYPE html>" + fragment(), "no <!DOCTYPE>"),
    ("<html lang='en'><body>" + fragment() + "</body></html>", "is a fragment"),
    ("<title>t</title>" + fragment(), "is a fragment"),
    ('<meta http-equiv="refresh" content="0">' + fragment(), "is a fragment"),
    ('<base href="https://evil.example/">' + fragment(), "is a fragment"),
    ('<script src="https://cdn.jsdelivr.net/npm/bi-components@1.16.0/dist/bi-components.js"></script>' + fragment(), "no script file"),
    (fragment('<source-api url="https://evil.example/q"></source-api>'), "not allowed in the gallery"),
    (fragment() + "<p>" + "x" * validate.MAX_HTML_BYTES + "</p>", "KB, over"),
])
def test_broken_fragments_are_refused(html, expected):
    assert any(expected in e for e in errors(html)), errors(html)


@pytest.mark.parametrize("css, expected", [
    ("body{color:#14181f;background:#fff}", "sets color on body"),
    ("html,body{background-color:white}", "sets background-color on html"),
    (":root{color:black}", "sets color on :root"),
])
def test_page_colours_are_refused(css, expected):
    html = f"<style>{css}</style>" + fragment()
    assert any(expected in e for e in errors(html)), errors(html)


@pytest.mark.parametrize("table, expected", [
    ('<source-table name="co2" format="csv" url="https://evil.example/x.csv"></source-table>', "neither the mirror"),
    ('<source-table name="co2" url="../../data/owid-co2.parquet"></source-table>', "needs format"),
    ('<source-table name="co2" format="csv" url="../../data/owid-co2.parquet"></source-table>', 'format="csv" but'),
    ('<source-table name="co2" format="parquet" url="../../data/dvf-paris-2025.parquet"></source-table>',
     "neither the mirror"),
    ('<source-table name="co2" format="parquet" url="../../data/owid-co2.parquet" measures-file="m.json">'
     "</source-table>", "measures-file"),
    ("", "reads no data"),
])
def test_data_urls_are_limited_to_the_catalog(table, expected):
    assert any(expected in e for e in errors(fragment(table=table))), errors(fragment(table=table))


def test_original_url_with_its_format_is_allowed():
    url = SOURCES["owid-co2"]["original_url"]
    assert errors(fragment(table=f'<source-table name="co2" format="csv" url="{url}"></source-table>')) == []


def test_unreadable_original_is_refused():
    meta = {**META, "sources": ["dvf-paris-2025"]}
    url = SOURCES["dvf-paris-2025"]["original_url"]
    html = fragment(table=f'<source-table name="co2" format="csv.gz" url="{url}"></source-table>')
    assert any("cannot read" in e for e in errors(html, meta))


def test_listed_source_must_be_read():
    meta = {**META, "sources": ["owid-co2", "usgs-earthquakes-month"]}
    assert any("no <source-table> reads it" in e for e in errors(fragment(), meta))


def test_an_artifact_folder_holds_dashboard_html(tmp_path):
    folder = tmp_path / "x"
    folder.mkdir()
    (folder / "index.html").write_text("<p>old</p>")
    errs = validate.validate_artifact(folder, SOURCES)
    assert any("missing dashboard.html" in e for e in errs) and any("unexpected file index.html" in e for e in errs)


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


@pytest.mark.parametrize("author, ok", [
    ({"name": "Unytics", "url": "https://github.com/unytics"}, True), ({"name": "Ada"}, True),
    ({"url": "https://github.com/x"}, False), ({"name": "a<b"}, False), ({"name": "x", "url": "http://x.org"}, False),
    ({"name": "x", "url": "javascript:alert(1)"}, False), ({"name": "x" * 61}, False), ({"name": "x", "email": "e"}, False)])
def test_the_credit_of_an_author(author, ok):
    assert (validate.author_problems(author, "meta") == []) is ok
