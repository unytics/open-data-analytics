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
    # challenges.cloudflare.com: the Turnstile challenge of a vote or a report (script and frame); /api/ is 'self'
    assert directive("script-src") == ["'self'", "'unsafe-inline'", "https://cdn.jsdelivr.net", "https://plausible.io",
                                       "https://challenges.cloudflare.com", "'wasm-unsafe-eval'"]
    assert directive("frame-src") == ["https://challenges.cloudflare.com"]
    assert "base-uri 'none'" in CSP and "form-action 'none'" in CSP


def test_community_controls_only_with_the_site_key(monkeypatch):
    meta = ARTIFACTS["co2-emissions-world"]
    monkeypatch.delenv("ODA_TURNSTILE_SITE_KEY", raising=False)
    home = build_site.home_page(ARTIFACTS, SOURCES, CSP)
    page = build_site.artifact_page("co2-emissions-world", meta, SOURCES, CSP)
    for out in (home, page, build_site.vision(CSP)):
        for absent in ("oda-turnstile", "data-oda-vote", "data-oda-sort", "data-oda-report", "community"):
            assert absent not in out, absent
    monkeypatch.setenv("ODA_TURNSTILE_SITE_KEY", "0x4AAA-test")
    home = build_site.home_page(ARTIFACTS, SOURCES, CSP)
    page = build_site.artifact_page("co2-emissions-world", meta, SOURCES, CSP)
    assert '<meta name="oda-turnstile" content="0x4AAA-test">' in home
    assert home.count("data-oda-vote=") == len(ARTIFACTS) and 'data-oda-sort="popular"' in home
    assert re.search(r'<button type="button" class="vote" data-oda-vote="co2-emissions-world"[^>]* hidden', page)
    assert 'data-oda-report="co2-emissions-world" hidden' in page and "data-oda-hidden-banner hidden" in page
    assert "usually within a day" in build_site.vision(CSP) and "data-oda-community-note hidden" in home
    # Every card says when it was created, for the Recent order of host.js
    assert all(f'data-id="{aid}" data-created="{m.get("created")}"' in home for aid, m in ARTIFACTS.items())


def test_the_reasons_of_a_report_are_those_of_the_server():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp"))
    from oda_mcp.store import REPORT_REASONS
    assert tuple(build_site.REPORT_REASONS) == REPORT_REASONS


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
    assert "plausible.io/js/" not in build_site.artifact_page("co2-emissions-world", meta, SOURCES, CSP)
    monkeypatch.setenv("ODA_ANALYTICS", "1")
    page = build_site.artifact_page("co2-emissions-world", meta, SOURCES, CSP)
    head = page.split("</head>")[0]
    assert '<script async src="https://plausible.io/js/pa-YHunZhK65WvaJpQXfwUD_.js"></script>' in head
    assert "plausible.init()" in head and "data-domain" not in head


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


def test_every_example_prompt_has_a_copy_button_that_copies_it_without_quotes():
    """Each example prompt (the guide and the home page) is in a prompt_box: its text alone in [data-oda-prompt], the
    decorative quotes outside it, and an accessible copy button that host.js handles."""
    pages = {"guide": build_site.use_in_claude(ARTIFACTS, SOURCES, CSP), "home": build_site.home_page(ARTIFACTS, SOURCES, CSP)}
    expected = {"guide": [a["prompt"] for a in build_site.GUIDE_PROMPTS] + [build_site.PROMOTE_PROMPT],
                "home": [build_site.GUIDE_PROMPTS[0]["prompt"]]}
    for name, out in pages.items():
        texts = re.findall(r'<p>&ldquo;<span data-oda-prompt>(.*?)</span>&rdquo;</p><button type="button" class="copy-prompt" '
                           r'data-oda-copy-prompt aria-label="Copy the prompt"', out)
        assert texts == [build_site.html.escape(p) for p in expected[name]], name
        assert out.count("data-oda-copy-prompt") == len(texts), name
        for text in texts:
            assert not re.search(r'^["\u201c\u201d]|["\u201c\u201d]$', build_site.html.unescape(text))
    host = build_site.host_js()
    assert "[data-oda-copy-prompt]" in host and "navigator.clipboard.writeText" in host and "execCommand('copy')" in host
    css = build_site.site_css()
    assert ".copy-prompt{" in css and ".copy-prompt[data-copied]" in css


def test_the_guide_to_the_connector(tmp_path, monkeypatch):
    out = build_site.use_in_claude(ARTIFACTS, SOURCES, CSP)
    assert "data-pagefind-body" in out and '<a href="/use-in-claude/" aria-current="page">Use in Claude</a>' in out
    assert f'value="{build_site.MCP_URL}"' in out and 'data-oda-copy="oda-mcp-url"' in out
    for url in (build_site.CLAUDE_CUSTOM_CONNECTORS, build_site.CLAUDE_CONNECTORS, build_site.OPENAI_CUSTOM_MCP, build_site.ARTIFACT_PULLS):
        assert f'href="{url}"' in out, url
    for tool in ("search_sources", "query", "bi_components_reference", "run_queries", "save_artifact"):
        assert f"<code>{tool}</code>" in out, tool
    assert build_site.html.escape(build_site.NAME_IT) in out and len(build_site.GUIDE_PROMPTS) == 4
    # The examples stop at the dashboard (people iterate first); proposing it is the prompt of section 3
    assert build_site.PROMOTE_PROMPT.endswith("then propose it to the gallery.")
    promote = out[out.index('<h2 id="promote">'):out.index('<h2 id="chatgpt">')]
    assert f"<span data-oda-prompt>{build_site.html.escape(build_site.PROMOTE_PROMPT)}</span>" in promote
    assert build_site.GUIDE_PROMPTS[0]["label"] == "Start here" and '<span class="start">Start here</span>' in out
    for ask in build_site.GUIDE_PROMPTS:
        prompt, tools, sid = ask["prompt"], ask["tools"], ask.get("source")
        assert sid is None or (sid in SOURCES and f'href="/sources/{sid}/"' in out)
        assert "Open Data Analytics" in prompt and build_site.html.escape(prompt) in out  # the prompt names the connector
        assert set(tools) <= {"search_sources", "query", "bi_components_reference"}
        assert "gallery" not in prompt.lower() and "propose" not in prompt.lower()
    assert "An open dataset found on the web" in out and "14,146" not in out  # no result of a removed example
    for gone in ("diesel", "arrondissement", "this week"):  # the examples tied to the moment are gone
        assert all(gone not in a["prompt"] for a in build_site.GUIDE_PROMPTS), gone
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


# --- Search engines and assistants: canonical links, languages, structured data, llms.txt ---------------------------

def built_pages(site):
    """{path: html} of every page of the Host the build wrote (the addresses of the sitemap)."""
    return {"/" + f.parent.relative_to(site).as_posix().removeprefix(".") + ("/" if f.parent != site else ""): f.read_text()
            for f in sorted(site.rglob("index.html"))}


def json_ld(out: str) -> list[dict]:
    """The nodes of the JSON-LD of a page (one script, one @graph)."""
    scripts = re.findall(r'<script type="application/ld\+json">(.*?)</script>', out, re.S)
    assert len(scripts) <= 1
    if not scripts:
        return []
    import json
    data = json.loads(scripts[0])
    assert data["@context"] == "https://schema.org" and isinstance(data["@graph"], list)
    return data["@graph"]


def nodes(out: str, kind: str) -> list[dict]:
    return [n for n in json_ld(out) if n.get("@type") == kind]


def test_canonical_link_and_language_of_every_page(tmp_path):
    import sitemap
    site = tmp_path / "site"
    build_site.build(site)
    pages = built_pages(site)
    assert "/" in pages and "/vision/" in pages and "/artifacts/road-accidents-2025/" in pages
    for path, out in pages.items():
        canonical = re.findall(r'<link rel="canonical" href="([^"]*)">', out)
        assert canonical == [build_site.SITE_URL + path], path
        assert canonical[0].startswith("https://") and canonical[0].endswith("/")
        assert social(out)["og:url"] == canonical[0]
    # The same addresses as the sitemap, final slash included
    assert {build_site.SITE_URL + p for p in pages} == {build_site.SITE_URL + "/" + p for p in sitemap.pages(site)}
    assert "canonical" not in (site / "404.html").read_text()
    for aid, meta in ARTIFACTS.items():
        out = pages[f"/artifacts/{aid}/"]
        assert out.startswith(f'<!DOCTYPE html>\n<html lang="{meta["lang"]}" ')
        assert social(out)["og:locale"] == {"fr": "fr_FR", "en": "en_US"}[meta["lang"]]
        # The header and the skip link are in English: they say so on a page in another language
        assert ('<header class="site" lang="en">' in out) == (meta["lang"] != "en")
    assert '<html lang="fr" ' in pages["/artifacts/road-accidents-2025/"]
    for path in ("/", "/vision/", "/sources/owid-co2/"):
        assert pages[path].startswith('<!DOCTYPE html>\n<html lang="en" ') and social(pages[path])["og:locale"] == "en_US"
    # On the gallery, the title and description of each card are in the language of the dashboard
    home = pages["/"]
    for aid, meta in ARTIFACTS.items():
        assert f'<h3 lang="{meta["lang"]}"><a href="/artifacts/{aid}/"' in home


FRENCH = {"de", "la", "le", "les", "des", "du", "en", "et", "au", "aux", "par", "selon", "sur", "est", "une", "un", "à"}
ENGLISH = {"the", "of", "and", "in", "by", "since", "to", "from", "on", "is", "a", "where", "with"}


def test_lang_of_meta_yaml_is_the_language_of_the_dashboard():
    """meta.yaml declares the language (lang): it must be the language its title and description are written in."""
    for aid, meta in ARTIFACTS.items():
        words = re.findall(r"[a-zàâçéèêëîïôûùüÿœ]+", (meta["title"] + " " + meta["description"]).lower())
        fr, en = sum(w in FRENCH for w in words), sum(w in ENGLISH for w in words)
        assert (fr > en) == (meta["lang"] == "fr"), (aid, meta["lang"], fr, en)


def test_structured_data_of_the_pages(tmp_path):
    site = tmp_path / "site"
    build_site.build(site)
    pages = built_pages(site)
    # Home: the WebSite of Unytics; no SearchAction (the search has no address of its own)
    home = json_ld(pages["/"])
    site_node, = nodes(pages["/"], "WebSite")
    org, = nodes(pages["/"], "Organization")
    assert site_node["url"] == build_site.SITE_URL + "/" and site_node["name"] == "Open Data Analytics"
    assert site_node["publisher"] == {"@id": org["@id"]} and "potentialAction" not in str(home)
    assert org["name"] == "Unytics" and org["url"] == "https://unytics.io" and org["logo"]["url"].startswith("https://")
    datasets = {}
    for sid, s in SOURCES.items():
        path = f"/sources/{sid}/"
        ds, = nodes(pages[path], "Dataset")
        datasets[ds["@id"]] = ds
        # The fields Google Dataset Search requires (name, description of 50 to 5000 characters) and recommends
        assert ds["name"] == s["title"] and 50 <= len(ds["description"]) <= 5000
        assert ds["url"] == build_site.SITE_URL + path and ds["@id"] == ds["url"] + "#dataset"
        assert ds["license"] == s["licence_url"] and ds["license"].startswith("https://")
        assert ds["creator"] == {"@type": "Organization", "name": s["publisher"]} and ds["isAccessibleForFree"] is True
        # isBasedOn: the file of the publisher, not its page
        assert ds["isBasedOn"] == s["original_url"] == ds["distribution"][0]["contentUrl"]
        # sameAs: the page of the dataset at its publisher, an absolute https address
        assert ds["sameAs"] == s["homepage"] and ds["sameAs"].startswith("https://") and ds["sameAs"] != ds["url"]
        files = ds["distribution"]
        # The download of the publisher first, the mirror second
        assert len(files) == (2 if s.get("mirror") else 1)
        assert files[0] == {"@type": "DataDownload", "contentUrl": s["original_url"],
                            "encodingFormat": build_site.MEDIA_TYPES[s["format"]]}
        if s.get("mirror"):
            assert files[1]["contentUrl"] == f"{build_site.MIRROR_BASE_URL}/{sid}.parquet" == build_site.mirror_public_url(s)
            assert files[1]["encodingFormat"] == "application/vnd.apache.parquet"
        assert all(f["contentUrl"].startswith("https://") for f in files)
        assert [v["name"] for v in ds["variableMeasured"]] == [str(c["name"]) for c in s["columns"]]
        assert ds.get("temporalCoverage") == s.get("temporal_coverage")
        assert (ds.get("spatialCoverage") or {}).get("name") == s.get("spatial_coverage")
        crumbs, = nodes(pages[path], "BreadcrumbList")
        assert [(i["position"], i["name"], i["item"]) for i in crumbs["itemListElement"]] == [
            (1, "Sources", build_site.SITE_URL + "/sources/"), (2, s["title"], build_site.SITE_URL + path)]
    assert datasets["https://opendata.unytics.io/sources/eurostat-renewables-share/#dataset"]["temporalCoverage"] == "2004/.."
    for aid, meta in ARTIFACTS.items():
        path = f"/artifacts/{aid}/"
        work, = nodes(pages[path], "CreativeWork")
        assert work["name"] == meta["title"] and work["description"] == meta["description"]
        assert work["url"] == build_site.SITE_URL + path and work["inLanguage"] == meta["lang"]
        # Always the thumbnail: the build copies the committed one, if any; render.mjs captures it into the site
        # after the build (CI and deploy), also for a new artifact that has none yet (test_an_artifact_without_thumbnail)
        assert work["image"] == work["thumbnailUrl"] == f"{build_site.SITE_URL}/artifacts/{aid}/thumbnail.png"
        assert (site / path[1:] / "thumbnail.png").exists() == (build_site.ARTIFACTS_DIR / aid / "thumbnail.png").exists()
        assert work["dateCreated"] == str(meta["created"])
        if "dateModified" in work:
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", work["dateModified"])
        org, = nodes(pages[path], "Organization")
        assert work["publisher"] == {"@id": org["@id"]} and org["url"] == "https://unytics.io"
        # Based on the Datasets of its sources: the very @id of their pages
        assert [d["@id"] for d in work["isBasedOn"]] == [f"{build_site.SITE_URL}/sources/{sid}/#dataset" for sid in meta["sources"]]
        assert all(d["@id"] in datasets for d in work["isBasedOn"])
        crumbs, = nodes(pages[path], "BreadcrumbList")
        assert [i["item"] for i in crumbs["itemListElement"]] == [build_site.SITE_URL + "/", build_site.SITE_URL + path]
        assert crumbs["itemListElement"][0]["name"] == build_site.labels(meta["lang"])["gallery"]


def test_an_artifact_without_thumbnail(tmp_path):
    """A pull request of save_artifact has no thumbnail.png: the build links it all the same (card, og:image, JSON-LD),
    since render.mjs captures it into the site right after the build, in the CI as in the deploy."""
    import shutil
    src = tmp_path / "artifacts"
    shutil.copytree(build_site.ARTIFACTS_DIR, src)
    aid, other = sorted(ARTIFACTS)[:2]
    # Whatever the thumbnails committed (a pull request of a dashboard has none for its own): aid has none, other has one
    (src / aid / "thumbnail.png").unlink(missing_ok=True)
    (src / other / "thumbnail.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    site = tmp_path / "site"
    build_site.build(site, src)
    thumb = f"{build_site.SITE_URL}/artifacts/{aid}/thumbnail.png"
    out = (site / "artifacts" / aid / "index.html").read_text()
    work, = nodes(out, "CreativeWork")
    assert work["image"] == work["thumbnailUrl"] == thumb and social(out)["og:image"] == thumb
    assert f'<img src="/artifacts/{aid}/thumbnail.png"' in (site / "index.html").read_text()
    assert not (site / "artifacts" / aid / "thumbnail.png").exists() and (site / "artifacts" / other / "thumbnail.png").exists()
    # The capture that fills the gap: render.mjs writes the thumbnail of each artifact into the built site
    assert "writeFile(join(dir, 'thumbnail.png'), r.thumb)" in (build_site.ROOT / "scripts" / "render.mjs").read_text()


def test_json_ld_cannot_close_its_script():
    out = build_site.structured_data([{"@type": "Thing", "name": "a </script><script>alert(1)</script>"}])
    assert out.count("</script>") == 1 and "\\u003c/script>" in out
    import json
    assert json.loads(out[out.index(">") + 1:out.rindex("</script>")])["@graph"][0]["name"].startswith("a </script>")


def test_llms_txt(tmp_path):
    site = tmp_path / "site"
    build_site.build(site)
    text = (site / "llms.txt").read_text()
    lines = text.splitlines()
    # https://llmstxt.org: an H1, a blockquote, then sections of Markdown lists of links
    assert lines[0] == "# Open Data Analytics" and lines[2].startswith("> ")
    assert re.findall(r"^## (.+)$", text, re.M) == ["Connector (MCP)", "About", "Dashboards", "Sources", "Optional"]
    assert f"[MCP server]({build_site.MCP_URL})" in text and f"({build_site.SITE_URL}/use-in-claude/)" in text
    assert f"({build_site.SITE_URL}/vision/)" in text and f"({build_site.SITE_URL}/how-it-works/)" in text
    for aid, meta in ARTIFACTS.items():
        line, = [l for l in lines if l.startswith(f"- [{meta['title']}]({build_site.SITE_URL}/artifacts/{aid}/): ")]
        # One line, the first sentence of the description only (its length is bounded by validate.py: title and
        # description), whatever the number and the length of the dashboards
        assert f"): {build_site.first_sentence(meta['description'])} (" in line
    for sid, s in SOURCES.items():
        assert (f"- [{s['title']}]({build_site.SITE_URL}/sources/{sid}/): {s['publisher']}. "
                f"Licence: {s['licence']} ({s['licence_url']})") in lines
    for url in re.findall(r"\]\(([^)]+)\)", text):
        assert url.startswith("https://"), url
    assert "llms.txt" not in (site / "sitemap.xml").read_text()
    assert "ChatGPT" not in text


def test_the_place_of_the_key_figures():
    """render.mjs writes the key figures read from the frame in place of the text version (scripts/key_figures.mjs):
    the build gives it the language of the page and the date of the data of each source when it knows it."""
    import json
    for aid, meta in ARTIFACTS.items():
        out = build_site.artifact_page(aid, meta, SOURCES, CSP)
        after = out[out.index('id="oda-after"'):]
        info = json.loads(re.search(r"<!--oda-figures (\{.*?\})-->", after).group(1))
        assert info["lang"] == meta["lang"] and [s["title"] for s in info["sources"]] == [SOURCES[s]["title"] for s in meta["sources"]]
        assert after.index("<!--oda-figures") < after.index('<section class="oda-footer"')
        assert after.count("<!--oda-text--><details>") == 1 and after.count("</details><!--/oda-text-->") == 1
    # The refresh of the mirror the fragment reads; none for an original file read live
    info = lambda aid: json.loads(re.search(r"<!--oda-figures (\{.*?\})-->", build_site.artifact_page(aid, ARTIFACTS[aid], SOURCES, CSP)).group(1))
    assert info("co2-emissions-world")["sources"] == [{"title": SOURCES["owid-co2"]["title"],
                                                       "mirror_refreshed": str(SOURCES["owid-co2"]["mirror_refreshed"])}]
    assert info("earthquakes-month")["sources"][0]["mirror_refreshed"] is None
    # No "--" in the comment, whatever the titles say
    meta = {**ARTIFACTS["co2-emissions-world"]}
    sources = {**SOURCES, "owid-co2": {**SOURCES["owid-co2"], "title": "A -- title -->"}}
    comment = build_site.figures_placeholder(meta, sources, "")
    assert comment.count("--") == 2 and comment.endswith("-->") and json.loads(comment[15:-3])["sources"][0]["title"] == "A -- title -->"


def test_dataset_mirror_follows_configuration(monkeypatch):
    """The address of a mirror in the Dataset comes from MIRROR_BASE_URL (catalog.py), never written in full: moving
    the mirrors (to an R2 bucket) is a change of configuration only."""
    import catalog
    monkeypatch.setattr(catalog, "MIRROR_BASE_URL", "https://mirrors.example.org/oda")
    sid = next(sid for sid, s in SOURCES.items() if s.get("mirror"))
    files = build_site.dataset(sid, SOURCES[sid])["distribution"]
    assert files[0]["contentUrl"] == SOURCES[sid]["original_url"]
    assert files[1]["contentUrl"] == f"https://mirrors.example.org/oda/{sid}.parquet"


def test_the_credit_of_an_author_is_a_ugc_link_or_a_name():
    t = build_site.labels("fr")
    assert build_site.credit({}, t) == ""
    assert build_site.credit({"author": {"name": "Ada & co"}}, t) == '\n<p class="oda-credit">Par Ada &amp; co</p>'
    link = build_site.credit({"author": {"name": "Unytics", "url": "https://github.com/unytics"}}, build_site.labels("en"))
    assert link == '\n<p class="oda-credit">By <a href="https://github.com/unytics" rel="ugc nofollow noopener">Unytics</a></p>'
