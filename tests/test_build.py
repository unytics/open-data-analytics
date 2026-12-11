"""Tests of the site build: one Host on every page, its policy, the page of each artifact (title, attributions, text,
link to download) and the page to download."""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import build_site  # noqa: E402
from catalog import BI_COMPONENTS_HOST, BI_COMPONENTS_SCRIPT, BI_COMPONENTS_VERSION, load_artifacts, load_sources  # noqa: E402

SOURCES = load_sources()
ARTIFACTS = load_artifacts()
CSP = build_site.site_csp(SOURCES)


def directive(name: str) -> list[str]:
    return next(d for d in CSP.split("; ") if d.startswith(name + " ")).split()[1:]


def test_every_artifact_page_is_the_host_with_its_attributions():
    for aid, meta in ARTIFACTS.items():
        out = build_site.artifact_page(aid, meta, SOURCES, CSP)
        head = out[out.index("<head>"):]
        first = re.search(r"<(?!head)[a-z]+[^>]*>", head).group(0)
        assert first.startswith('<meta http-equiv="Content-Security-Policy"'), (aid, first)
        assert out.count("Content-Security-Policy") == 1
        assert f'<script type="module" src="{build_site.HOST_SRC}"></script>' in out
        assert build_site.HOST_SRC.startswith("/assets/host.js?v=")
        assert f'data-oda-artifact="{aid}"' in out and f'lang="{meta["lang"]}"' in out
        assert f'<title>{build_site.E(meta["title"])}: Open Data Analytics</title>' in out
        assert 'id="oda-stage"' in out and 'id="oda-main"' in out and 'id="oda-after"' in out
        assert f'href="/artifacts/{aid}/{aid}.html" download="{aid}.html"' in out
        footer = out[out.index('<section class="oda-footer"'):]
        for sid in meta["sources"]:
            assert SOURCES[sid]["attribution"].replace("'", "&#x27;") in footer, (aid, sid)
            assert SOURCES[sid]["licence_url"] in footer
        # The text of the fragment, outside the frame, for search engines and Pagefind; never its SQL
        assert 'class="oda-text"' in out and "<source-table" not in out and "select " not in out.lower()


def test_the_text_of_a_fragment():
    text = build_site.fragment_text('<style>h1{}</style><h1>A <b>finding</b></h1><source-view name="v">select 1</source-view>'
                                    '<p>Lede</p><score-card title="Rows" measure="count(*)"></score-card><script>x()</script>')
    assert text == "<h2>A finding</h2>\n<p>Lede</p>\n<ul><li>Rows</li></ul>"


def test_one_policy_for_the_host_and_its_frames():
    connect = directive("connect-src")
    assert connect[:4] == ["'self'", "https://cdn.jsdelivr.net", "https://extensions.duckdb.org", "https://plausible.io"]
    assert "https://earthquake.usgs.gov" in connect  # every original of the catalog: the Host may show any artifact
    assert "unsafe-eval" not in CSP.replace("wasm-unsafe-eval", "")
    # 'unsafe-inline' for the frames of embedDashboard (srcdoc inherits the policy; the scripts of an artifact are inline)
    assert directive("script-src") == ["'self'", "'unsafe-inline'", "https://cdn.jsdelivr.net", "https://plausible.io", "'wasm-unsafe-eval'"]
    assert "base-uri 'none'" in CSP and "form-action 'none'" in CSP


def test_the_download_page_is_a_page_of_its_own():
    out = build_site.download_page("co2-emissions-world", ARTIFACTS["co2-emissions-world"], SOURCES)
    assert out.startswith("<!DOCTYPE html>\n<html lang=\"en\">")
    assert f'<script src="{BI_COMPONENTS_SCRIPT}" defer></script>' in out.split("</head>")[0]
    assert '"https://opendata.unytics.io/data/owid-co2.parquet"' in out and "../../data/" not in out
    assert SOURCES["owid-co2"]["licence_url"] in out
    assert "plausible" not in out and "host.js" not in out


def test_analytics_on_the_published_site_only(tmp_path, monkeypatch):
    monkeypatch.delenv("ODA_ANALYTICS", raising=False)
    meta = ARTIFACTS["co2-emissions-world"]
    assert "plausible.io/js/script.js" not in build_site.artifact_page("co2-emissions-world", meta, SOURCES, CSP)
    monkeypatch.setenv("ODA_ANALYTICS", "1")
    page = build_site.artifact_page("co2-emissions-world", meta, SOURCES, CSP)
    assert '<script defer data-domain="unytics.io" src="https://plausible.io/js/script.js"></script>' in page.split("</head>")[0]


def test_the_footer_of_the_site():
    for lang, made in (("en", "Made with BI Components"), ("fr", "Fait avec BI Components")):
        out = build_site.layout("t", "<p>x</p>", csp=CSP, lang=lang)
        footer = out[out.index('<footer class="site"'):]
        assert '<a href="https://unytics.io">© ' in footer and " Unytics</a>" in footer
        assert f'<a href="https://unytics.io/bi-components/">{made} {BI_COMPONENTS_VERSION}</a>' in footer
        assert build_site.REPO_URL in footer


def test_build_writes_the_site(tmp_path):
    build_site.build(tmp_path / "site")
    site = tmp_path / "site"
    assert (site / "index.html").exists() and (site / "catalog.json").exists()
    assert BI_COMPONENTS_HOST in (site / "assets" / "host.js").read_text()
    for aid in ARTIFACTS:
        folder = site / "artifacts" / aid
        assert (folder / "index.html").exists() and (folder / f"{aid}.html").exists()
        assert (folder / "dashboard.html").read_text() == (build_site.ARTIFACTS_DIR / aid / "dashboard.html").read_text()
        assert f'href="/artifacts/{aid}/"' in (site / "index.html").read_text()
    for sid, s in SOURCES.items():
        assert (site / "sources" / sid / "index.html").exists()
        if s.get("mirror"):
            assert (site / s["mirror"]).exists()


def test_the_gallery_has_filters_and_the_connector():
    out = build_site.home_page(ARTIFACTS, SOURCES, CSP)
    assert out.count('<article class="card"') == len(ARTIFACTS)
    assert build_site.MCP_URL in out and 'id="claude"' in out
    for topic in {t for m in ARTIFACTS.values() for t in build_site.topics_of(m)}:
        assert f'data-oda-filter="topic" data-value="{topic}"' in out
    for lang in {m["lang"] for m in ARTIFACTS.values()}:
        assert f'data-oda-filter="lang" data-value="{lang}"' in out


def test_topics_from_tags_in_both_languages():
    assert build_site.topics_of({"tags": ["énergie", "prix"]}) == ["Energy", "Prices"]
    assert build_site.topics_of({"tags": ["something new"]}) == ["Other"]


def social(out: str) -> dict[str, str]:
    return dict(re.findall(r'<meta (?:property|name)="((?:og|twitter):[a-z:_]+)" content="([^"]*)">', out))


def test_favicons_and_social_tags_on_every_page_of_the_host(tmp_path):
    build_site.build(tmp_path / "site")
    site = tmp_path / "site"
    for name in ("favicon.svg", "favicon.ico", "apple-touch-icon.png", "og-image.png", "logo.svg"):
        assert (site / name).stat().st_size > 0, name
    assert (site / "og-image.png").stat().st_size < 300_000
    pages = {"/": site / "index.html", "/sources/": site / "sources" / "index.html",
             "/how-it-works/": site / "how-it-works" / "index.html", "/vision/": site / "vision" / "index.html",
             "/use-in-claude/": site / "use-in-claude" / "index.html"}
    pages.update({f"/artifacts/{a}/": site / "artifacts" / a / "index.html" for a in ARTIFACTS})
    pages.update({f"/sources/{s}/": site / "sources" / s / "index.html" for s in SOURCES})
    for path, file in pages.items():
        out = file.read_text()
        assert '<link rel="icon" href="/favicon.svg" type="image/svg+xml">' in out and 'href="/favicon.ico"' in out, path
        assert '<link rel="apple-touch-icon" href="/apple-touch-icon.png">' in out
        assert f'<meta name="theme-color" content="{build_site.THEME_COLOR}">' in out
        tags = social(out)
        assert tags["og:url"] == build_site.SITE_URL + path, path
        assert tags["og:image"].startswith(build_site.SITE_URL + "/") and tags["og:title"] and tags["og:description"]
        assert tags["og:type"] in {"website", "article"} and tags["twitter:card"] == "summary_large_image"
    for aid, meta in ARTIFACTS.items():
        tags = social(pages[f"/artifacts/{aid}/"].read_text())
        assert tags["og:title"] == build_site.E(meta["title"]) and tags["og:type"] == "article"
        assert tags["og:image"] == f"{build_site.SITE_URL}/artifacts/{aid}/thumbnail.png"
    home = social(pages["/"].read_text())
    assert home["og:image"] == build_site.SITE_URL + "/og-image.png"
    assert home["og:title"] == home["twitter:title"] == build_site.HEADLINE == "Analyze open data from your Claude or ChatGPT"
    assert '<h1 id="hero-title">Analyze open data from your <span class="nowrap">Claude or ChatGPT</span></h1>' in pages["/"].read_text() and f"<title>{build_site.HEADLINE} | " in pages["/"].read_text()


def test_the_home_page_has_no_technical_detail_and_a_call_to_action():
    out = build_site.home_page(ARTIFACTS, SOURCES, CSP)
    intro = out[out.index('<section class="hero"'):out.index("</section>")]
    for word in ("DuckDB", "BI Components", "HTML file", "browser"):
        assert word not in intro, word
    assert '<a class="btn" href="/use-in-claude/">Analyze open data from Claude</a>' in intro
    assert '<a class="btn ghost" href="/vision/">Our vision</a>' in intro
    assert 'href="/how-it-works/"' in intro and "reviewed" in intro
    assert build_site.MCP_URL not in intro  # the address of the connector is in "Use it in Claude" (#claude)
    claude = out[out.index('id="claude"'):]
    assert f'value="{build_site.MCP_URL}"' in claude and 'data-oda-copy="oda-mcp-url"' in claude
    assert '<a href="/use-in-claude/">Step-by-step guide' in claude and claude.count("<li><h3>") == 3
    assert '<img src="/logo.svg"' in intro
    page = build_site.how_it_works(ARTIFACTS, SOURCES, CSP)
    assert "DuckDB-WASM" in page and build_site.BI_URL in page and build_site.MCP_URL in page and "data-pagefind-body" in page
    page = build_site.vision(CSP)
    assert "<svg" in page and build_site.MCP_URL in page and "<code>artifact</code>" in page and "data-pagefind-body" in page
    assert 'href="/use-in-claude/">Analyze open data from Claude</a>' in page and "/#claude" not in page


def test_the_guide_to_the_connector(tmp_path, monkeypatch):
    out = build_site.use_in_claude(ARTIFACTS, SOURCES, CSP)
    assert "data-pagefind-body" in out and '<a href="/use-in-claude/" aria-current="page">Use in Claude</a>' in out
    assert f'value="{build_site.MCP_URL}"' in out and 'data-oda-copy="oda-mcp-url"' in out
    for url in (build_site.CLAUDE_CUSTOM_CONNECTORS, build_site.CLAUDE_CONNECTORS, build_site.OPENAI_CUSTOM_MCP, build_site.ARTIFACT_PULLS):
        assert f'href="{url}"' in out, url
    for tool in ("search_sources", "query", "bi_components_reference", "run_queries", "save_artifact"):
        assert f"<code>{tool}</code>" in out, tool
    for _, sid in build_site.GUIDE_QUESTIONS:
        assert sid in SOURCES and f'href="/sources/{sid}/"' in out
    for anchor in ("add", "ask", "promote", "chatgpt", "faq"):
        assert f'<h2 id="{anchor}">' in out and f'href="#{anchor}"' in out
    # The captures of Claude and GitHub: only those a maintainer committed, never an empty frame
    for name in build_site.USER_SHOTS:
        assert (f"/use-in-claude/{name}.png" in out) == (build_site.GUIDE_DIR / f"{name}.png").exists()
    monkeypatch.setattr(build_site, "GUIDE_DIR", tmp_path)
    (tmp_path / "conversation.png").write_bytes(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR" + (1200).to_bytes(4, "big") + (800).to_bytes(4, "big"))
    out = build_site.use_in_claude(ARTIFACTS, SOURCES, CSP)
    assert '<img src="/use-in-claude/conversation.png" width="1200" height="800"' in out
    assert "/use-in-claude/add-connector.png" not in out and "/use-in-claude/pull-request.png" not in out


def test_the_hero_shows_a_real_dashboard_without_layout_shift():
    aid, width, height = build_site.HERO_SHOT
    assert aid in ARTIFACTS
    out = build_site.home_page(ARTIFACTS, SOURCES, CSP)
    hero = out[out.index('<section class="hero"'):out.index("</section>")]
    assert f'<a class="shot" href="/artifacts/{aid}/"' in hero
    imgs = re.findall(r"<img [^>]*>", hero)
    shots = [i for i in imgs if "/hero-" in i]
    assert len(shots) == 2  # light and dark
    for theme, img in zip(("light", "dark"), shots):
        assert f'src="/hero-{theme}.jpg"' in img and f'width="{width}" height="{height}"' in img
        assert f'alt="{build_site.E(ARTIFACTS[aid]["title"])}' in img
        assert f'/hero-{theme}-{width}.webp {width}w' in hero
    assert 'fetchpriority="high"' in shots[0] and 'loading="lazy"' in shots[1]
    for name in [f"hero-{t}{s}" for t in ("light", "dark") for s in (f"-{width}.webp", f"-{width // 2}.webp", ".jpg")]:
        size = (build_site.STATIC_DIR / name).stat().st_size
        assert 0 < size < 250_000, name


def test_the_sitemap_lists_every_page_and_only_pages(tmp_path):
    import xml.etree.ElementTree as ET

    import sitemap
    from catalog import SITE_URL

    site = tmp_path / "site"
    build_site.build(site)
    (site / "late" / "index.html").parent.mkdir()
    (site / "late" / "index.html").write_text("<p>a page added later</p>")
    (site / "hidden" / "index.html").parent.mkdir()
    (site / "hidden" / "index.html").write_text('<meta name="robots" content="noindex">')
    root = ET.fromstring(sitemap.sitemap_xml(site, artifacts=ARTIFACTS))
    ns = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
    assert root.tag == ns + "urlset"
    locs = []
    for url in root:
        assert url.tag == ns + "url" and [c.tag for c in url][0] == ns + "loc"
        assert [c.tag for c in url] in ([ns + "loc"], [ns + "loc", ns + "lastmod"])
        lastmod = url.find(ns + "lastmod")
        if lastmod is not None:
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", lastmod.text)
        locs.append(url.find(ns + "loc").text)
    assert len(locs) == len(set(locs))
    paths = [loc.removeprefix(SITE_URL + "/") for loc in locs]
    assert all(loc.startswith(SITE_URL + "/") for loc in locs)
    expected = {"", "vision/", "how-it-works/", "use-in-claude/", "sources/", "late/",
                *(f"artifacts/{a}/" for a in ARTIFACTS), *(f"sources/{s}/" for s in SOURCES)}
    assert set(paths) == expected
    for path in paths:  # every address is a page of the site, never a 404
        assert (site / path / "index.html").is_file()
    # The sitemap the build wrote: the same pages but the one added after it
    built = (site / "sitemap.xml").read_text()
    assert f"<loc>{SITE_URL}/</loc>" in built and "404" not in built and "late/" not in built
    assert all(f"<loc>{SITE_URL}/artifacts/{a}/</loc><lastmod>" in built for a in ARTIFACTS)


def test_robots_txt_points_to_the_sitemap(tmp_path):
    build_site.build(tmp_path / "site")
    robots = (tmp_path / "site" / "robots.txt").read_text()
    assert "User-agent: *\nAllow: /\n" in robots
    assert "Sitemap: https://opendata.unytics.io/sitemap.xml" in robots
