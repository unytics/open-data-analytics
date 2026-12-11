"""Tests of the site build: the policy and the footer injected in every artifact."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import build_site  # noqa: E402
from catalog import load_artifacts, load_sources  # noqa: E402

SOURCES = load_sources()
ARTIFACTS = load_artifacts()


def test_every_artifact_gets_csp_first_and_footer():
    for aid, meta in ARTIFACTS.items():
        out = build_site.build_artifact(aid, meta, SOURCES)
        head = out[out.index("<head>"):]
        first = re.search(r"<(?!head)[a-z]+[^>]*>", head).group(0)
        assert first.startswith('<meta http-equiv="Content-Security-Policy"'), (aid, first)
        assert out.count("Content-Security-Policy") == 1
        footer = out[out.index('<footer class="oda-footer"'):]
        assert footer.index("</footer>") < footer.index("</body>")
        for sid in meta["sources"]:
            assert SOURCES[sid]["attribution"].replace("'", "&#x27;") in footer, (aid, sid)
            assert SOURCES[sid]["licence_url"] in footer


def test_csp_allows_only_the_hosts_the_page_reads():
    meta = ARTIFACTS["earthquakes-month"]
    page = (build_site.ARTIFACTS_DIR / "earthquakes-month" / "index.html").read_text()
    csp = build_site.artifact_csp(meta, SOURCES, page)
    connect = next(d for d in csp.split("; ") if d.startswith("connect-src"))
    assert connect.split()[1:] == ["'self'", "https://cdn.jsdelivr.net", "https://extensions.duckdb.org",
                                   "https://earthquake.usgs.gov"]
    assert "unsafe-eval" not in csp.replace("wasm-unsafe-eval", "")
    # 'self' for assets/theme.js only: the validator refuses any other script, and inline ones
    assert "script-src 'self' https://cdn.jsdelivr.net 'wasm-unsafe-eval'" in csp
    assert "'unsafe-inline'" not in next(d for d in csp.split("; ") if d.startswith("script-src"))


def test_mirrored_page_connects_to_self_only():
    meta = ARTIFACTS["co2-emissions-world"]
    page = (build_site.ARTIFACTS_DIR / "co2-emissions-world" / "index.html").read_text()
    csp = build_site.artifact_csp(meta, SOURCES, page)
    assert "owid" not in csp


def test_build_writes_the_site(tmp_path):
    build_site.build(tmp_path / "site")
    site = tmp_path / "site"
    assert (site / "index.html").exists() and (site / "catalog.json").exists()
    for aid in ARTIFACTS:
        assert (site / "artifacts" / aid / "index.html").exists()
        assert f"artifacts/{aid}/" in (site / "index.html").read_text()
    for sid, s in SOURCES.items():
        assert (site / "sources" / sid / "index.html").exists()
        if s.get("mirror"):
            assert (site / s["mirror"]).exists()
