"""Tests of the manifest of a deployment and of the Cloudflare purge it calls for (scripts/deploy_manifest.py)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import deploy_manifest as dm  # noqa: E402

S = dm.SITE_URL


def test_urls_of_pages_and_files():
    assert dm.urls("index.html") == [f"{S}/", f"{S}/index.html"]
    assert dm.urls("vision/index.html") == [f"{S}/vision/", f"{S}/vision/index.html"]
    assert dm.urls("artifacts/a/index.html") == [f"{S}/artifacts/a/", f"{S}/artifacts/a/index.html"]
    assert dm.urls("artifacts/a/dashboard.html") == [f"{S}/artifacts/a/dashboard.html"]
    assert dm.urls("favicon.ico") == [f"{S}/favicon.ico"]


def test_diff():
    added, modified, removed = dm.diff({"a": "1", "b": "2", "c": "3"}, {"a": "1", "b": "9", "d": "4"})
    assert (added, modified, removed) == (["d"], ["b"], ["c"])
    assert dm.diff({"a": "1"}, {"a": "1"}) == ([], [], [])


def manifest(files, versioned=()):
    return {"version": "x", "files": files, "versioned": list(versioned)}


def test_only_changed_files_with_a_stable_url_are_purged():
    previous = manifest({"index.html": "1", "vision/index.html": "1", "artifacts/a/index.html": "1",
                         "assets/site.css": "1", "pagefind/fragment/en_aa.pf_fragment": "1",
                         "artifacts/old/index.html": "1"}, ["assets/site.css"])
    current = manifest({"index.html": "2", "vision/index.html": "1", "artifacts/a/index.html": "1",
                        "assets/site.css": "2", "pagefind/fragment/en_bb.pf_fragment": "1",
                        "pagefind/pagefind-entry.json": "1", "catalog.json": "1"}, ["assets/site.css"])
    out = dm.plan(previous, current)
    assert out["mode"] == "files"
    assert out["files"] == sorted([
        f"{S}/", f"{S}/index.html",                                              # modified
        f"{S}/artifacts/old/", f"{S}/artifacts/old/index.html",                  # removed
        f"{S}/pagefind/pagefind-entry.json", f"{S}/catalog.json",                # added
        f"{S}/deploy-manifest.json",                                             # always
    ])
    # unchanged pages, versioned assets and content-addressed files of the search index are not purged
    assert not any("vision" in u or "artifacts/a/" in u or "site.css" in u or "fragment" in u for u in out["files"])


def test_data_and_mcp_are_never_in_the_manifest_nor_purged(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "x.parquet").write_bytes(b"PAR1")
    (tmp_path / "vision").mkdir()
    (tmp_path / "vision" / "index.html").write_text('<link href="/assets/site.css?v=0123456789">', encoding="utf-8")
    (tmp_path / "index.html").write_text('<script src="/assets/host.js?v=abcdef0123"></script>', encoding="utf-8")
    m = dm.build(tmp_path, "sha")
    assert sorted(m["files"]) == ["index.html", "vision/index.html"]
    assert m["versioned"] == ["assets/host.js", "assets/site.css"]
    assert not dm.purgeable("data/x.parquet", set()) and not dm.purgeable("mcp", set())
    out = dm.plan(None, m)
    assert out["mode"] == "prefixes" and out["prefixes"] == [f"{dm.HOST}/vision"]
    assert f"{S}/" in out["files"] and not any("/data" in u for u in out["files"] + out["prefixes"])


def test_fallback_when_too_many_urls():
    previous = manifest({f"artifacts/{i}/index.html": "1" for i in range(5)} | {"data_note.txt": "1"})
    current = manifest({f"artifacts/{i}/index.html": "2" for i in range(5)})
    assert dm.plan(previous, current)["mode"] == "files"
    out = dm.plan(previous, current, max_files=4)
    assert out["mode"] == "prefixes" and out["prefixes"] == [f"{dm.HOST}/artifacts"]
