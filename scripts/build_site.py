"""Build the static site of the gallery into _site/.

    python scripts/build_site.py [--out _site]

The site is one Host (assets/host.js, see scripts/host.js) on every page, with navigation without reload. Each
artifact is a fragment (artifacts/<id>/dashboard.html) that the Host shows with embedDashboard of BI Components in a
sandboxed frame, its tables loaded by DuckDB-WASM in the Host. The build writes:

- /index.html: the gallery (cards: thumbnail, title, description, sources) and the Pagefind search box;
- /artifacts/<id>/index.html: the page of an artifact, for direct links, search engines and Pagefind: its title,
  description, sources with their licences and attributions, the text of the fragment, and the Host that shows it;
- /artifacts/<id>/dashboard.html: the fragment, which the Host fetches;
- /artifacts/<id>/<id>.html: the page to download, a whole document of its own (bi-components.js, the fragment with the
  addresses of the mirrors made absolute, the attributions);
- /sources/<id>/: one page per source (description, licence, attribution, columns, artifacts that use it);
- /data/: the Parquet mirrors; /catalog.json: artifacts and sources, for tools.

Every page has the same Content-Security-Policy (SITE_CSP). Run `npx pagefind --site _site` afterwards for the search
index (CI and deploy do).
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import shutil
from html.parser import HTMLParser
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from catalog import (  # noqa: E402
    ARTIFACTS_DIR,
    BI_COMPONENTS_BASE,
    BI_COMPONENTS_HOST,
    BI_COMPONENTS_SCRIPT,
    BI_COMPONENTS_VERSION,
    DATA_DIR,
    ROOT,
    SITE_URL,
    host_of,
    load_artifacts,
    load_sources,
)

REPO_URL = "https://github.com/unytics/open-data-analytics"
BI_URL = "https://unytics.io/bi-components/"
UNYTICS_URL = "https://unytics.io"
JSDELIVR = "https://cdn.jsdelivr.net"
DUCKDB_EXTENSIONS = "https://extensions.duckdb.org"
PLAUSIBLE = "https://plausible.io"
# Audience measurement (Plausible, the same site as bi-components: data-domain unytics.io, filtered by hostname), on
# the pages of the Host only: never in the frame of an artifact nor in the page to download. Written only when the
# build runs with ODA_ANALYTICS=1 (deploy.yml): local builds and CI send nothing. Plausible follows history.pushState
# by itself, so each page of the navigation without reload is counted.
ANALYTICS = """<script defer data-domain="unytics.io" src="https://plausible.io/js/script.js"></script>
<script>window.plausible = window.plausible || function() { (window.plausible.q = window.plausible.q || []).push(arguments) }</script>
"""
INTER = BI_COMPONENTS_BASE + "inter.woff2"

E = html.escape

# --- Content-Security-Policy ----------------------------------------------------------------------------------


def site_csp(sources: dict[str, dict]) -> str:
    """The policy of every page of the site: each page is the Host, which may show any artifact.

    Scripts: the site itself (theme.js, host.js, Pagefind), jsDelivr (bi-components-host.js, the DuckDB engine and
    DuckDB-WASM in the Host; bi-components.js, ECharts and SSF in the frames), 'wasm-unsafe-eval' to compile the
    WebAssembly of DuckDB and Pagefind, plausible.io (audience, deploy only). 'unsafe-inline' is for the frames of
    embedDashboard: a frame written inline (srcdoc) inherits the policy of its parent, and the scripts of an artifact are
    inline; the only inline script of the pages of the site is the one-line queue of Plausible. A frame adds its own policy on top (connect-src 'none': no network). DuckDB runs in a worker created
    from a blob: URL, Pagefind in one of the site. Connections, from the Host only: the site (fragments, mirrors in /data/, Pagefind), jsDelivr
    (the .wasm files), extensions.duckdb.org (the Parquet extension) and the hosts of the original files of the catalog.
    """
    hosts = sorted({"https://" + host_of(s["original_url"]) for s in sources.values() if s.get("original_url")})
    connect = " ".join(["'self'", JSDELIVR, DUCKDB_EXTENSIONS, PLAUSIBLE, *hosts])
    return "; ".join([
        "default-src 'none'",
        f"script-src 'self' 'unsafe-inline' {JSDELIVR} {PLAUSIBLE} 'wasm-unsafe-eval'",
        "worker-src 'self' blob:",
        f"connect-src {connect}",
        f"style-src 'self' 'unsafe-inline' {JSDELIVR}",
        f"font-src {JSDELIVR} data:",
        "img-src 'self' data: blob:",
        "base-uri 'none'",
        "form-action 'none'",
    ])


# --- Light and dark ---------------------------------------------------------------------------------------------
#
# Every page of the site is light by default, for everyone, whatever the browser prefers: the build writes
# <html data-theme="light">, which the CSS of the site follows. The button of the header switches to dark; theme.js,
# served by the site (no inline script), keeps the choice in localStorage, shared by every page of the gallery, and
# applies it from <head>, before the first paint. The Host (host.js) gives the theme to the frame of the artifact
# (embedDashboard: theme at start, then setState({ theme })), whose components follow it.

THEME_KEY = "oda-theme"
THEME_JS = f"""// The light/dark switch of the gallery (scripts/build_site.py). Loaded in <head> without defer: the stored
// choice is applied before the first paint. Light by default, for everyone.
(function () {{
  var KEY = '{THEME_KEY}';
  var root = document.documentElement;
  function stored() {{ try {{ return localStorage.getItem(KEY); }} catch (e) {{ return null; }} }}
  function apply(theme) {{
    root.setAttribute('data-theme', theme === 'dark' ? 'dark' : 'light');
    var buttons = document.querySelectorAll('[data-oda-theme-toggle]');
    for (var i = 0; i < buttons.length; i++) {{
      var dark = root.getAttribute('data-theme') === 'dark';
      buttons[i].setAttribute('aria-pressed', dark ? 'true' : 'false');
      buttons[i].textContent = dark ? buttons[i].getAttribute('data-light-label') : buttons[i].getAttribute('data-dark-label');
    }}
  }}
  apply(stored());
  document.addEventListener('DOMContentLoaded', function () {{
    apply(root.getAttribute('data-theme'));
    document.addEventListener('click', function (event) {{
      var button = event.target.closest && event.target.closest('[data-oda-theme-toggle]');
      if (!button) return;
      var next = root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
      try {{ localStorage.setItem(KEY, next); }} catch (e) {{}}
      apply(next);
    }});
  }});
}})();
"""


def theme_button(lang: str = "en") -> str:
    fr = lang == "fr"
    dark, light = ("Mode sombre", "Mode clair") if fr else ("Dark mode", "Light mode")
    return (f'<button type="button" class="oda-theme" data-oda-theme-toggle aria-pressed="false" '
            f'data-dark-label="{dark}" data-light-label="{light}">{dark}</button>')


THEME_BUTTON_CSS = """.oda-theme{font:inherit;font-size:13px;line-height:1.2;padding:4px 10px;border-radius:999px;cursor:pointer;
color:inherit;background:transparent;border:1px solid color-mix(in srgb,CanvasText 25%,transparent)}
.oda-theme:hover{background:color-mix(in srgb,CanvasText 8%,transparent)}"""


# --- Styles ---------------------------------------------------------------------------------------------------

SITE_CSS = f"""
@font-face{{font-family:Inter;src:url("{INTER}") format("woff2");font-weight:100 900;font-display:swap}}
/* Light by default, dark when <html data-theme="dark"> (theme.js): system colours follow color-scheme */
:root{{color-scheme:light}}
:root[data-theme="dark"]{{color-scheme:dark}}
:root{{--ink:CanvasText;--muted:color-mix(in srgb,CanvasText 64%,Canvas);--rule:color-mix(in srgb,CanvasText 14%,Canvas);--panel:color-mix(in srgb,CanvasText 4%,Canvas);--accent:light-dark(#2563eb,#8ab4ff)}}
*{{box-sizing:border-box}}
body{{margin:0;font:16px/1.55 Inter,system-ui,sans-serif;color:var(--ink);background:Canvas}}
a{{color:var(--accent)}}
.wrap{{max-width:1180px;margin:0 auto;padding:0 clamp(16px,4vw,40px)}}
header.site{{border-bottom:1px solid var(--rule)}}
header.site .wrap{{display:flex;align-items:center;justify-content:space-between;gap:16px;padding-top:14px;padding-bottom:14px}}
header.site a.home{{font-weight:700;color:var(--ink);text-decoration:none;letter-spacing:-.01em}}
header.site nav{{display:flex;gap:18px;font-size:14px}}
header.site nav a{{color:var(--muted);text-decoration:none}}
header.site nav a:hover{{color:var(--ink)}}
header.site .end{{display:flex;align-items:center;gap:18px;flex-wrap:wrap}}
h1{{font-size:clamp(28px,4vw,40px);line-height:1.1;letter-spacing:-.02em;margin:36px 0 10px}}
h2{{font-size:22px;letter-spacing:-.01em;margin:36px 0 12px}}
.lede{{max-width:70ch;color:var(--muted);margin:0 0 24px;font-size:17px}}
.search{{margin:0 0 28px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:22px;margin:0 0 40px}}
.card{{display:flex;flex-direction:column;border:1px solid var(--rule);border-radius:10px;overflow:hidden;background:Canvas;transition:box-shadow .15s}}
.card:hover{{box-shadow:0 4px 18px color-mix(in srgb,CanvasText 12%,transparent)}}
.card a.thumb{{display:block;aspect-ratio:16/10;background:var(--panel);border-bottom:1px solid var(--rule)}}
.card img{{display:block;width:100%;height:100%;object-fit:cover;object-position:top}}
.card .body{{padding:14px 16px 16px;display:flex;flex-direction:column;gap:8px;flex:1}}
.card h3{{font-size:17px;line-height:1.3;margin:0}}
.card h3 a{{color:var(--ink);text-decoration:none}}
.card h3 a:hover{{text-decoration:underline}}
.card p{{margin:0;font-size:14px;color:var(--muted)}}
.chips{{display:flex;flex-wrap:wrap;gap:6px;margin-top:auto;padding-top:4px}}
.chip{{font-size:12px;padding:2px 8px;border-radius:999px;background:var(--panel);border:1px solid var(--rule);color:var(--muted);text-decoration:none}}
a.chip:hover{{color:var(--ink)}}
.lang{{font-size:11px;font-weight:600;text-transform:uppercase;color:var(--muted)}}
table{{border-collapse:collapse;width:100%;font-size:14px;margin:0 0 24px}}
th,td{{text-align:left;padding:7px 10px;border-bottom:1px solid var(--rule);vertical-align:top}}
th{{color:var(--muted);font-weight:600}}
dl.facts{{display:grid;grid-template-columns:max-content 1fr;gap:6px 18px;margin:0 0 24px;font-size:15px}}
dl.facts dt{{color:var(--muted)}}
dl.facts dd{{margin:0;overflow-wrap:anywhere}}
code{{font-size:.9em;background:var(--panel);padding:1px 4px;border-radius:4px}}
pre{{background:var(--panel);padding:12px;border-radius:8px;overflow-x:auto;font-size:13px}}
footer.site{{border-top:1px solid var(--rule);margin-top:48px;font-size:14px;color:var(--muted)}}
footer.site .wrap{{padding-top:18px;padding-bottom:28px}}
footer.site p{{margin:0 0 8px}}
footer.site a{{color:inherit}}
.oda-legal{{display:flex;flex-wrap:wrap;gap:4px 10px;font-size:13px}}
/* The page of an artifact: a line above the frame, the frame (#oda-stage, kept from page to page), the facts below */
.oda-crumbs{{display:flex;flex-wrap:wrap;align-items:baseline;gap:6px 10px;margin:16px 0 0;font-size:14px;color:var(--muted)}}
.oda-crumbs a{{color:var(--muted)}}
.oda-crumbs h1{{font-size:14px;font-weight:600;letter-spacing:0;line-height:1.4;margin:0;color:var(--ink)}}
#oda-stage{{min-height:60vh;margin-top:4px}}
#oda-stage[hidden]{{display:none}}
#oda-stage iframe{{display:block;width:100%;border:0}}
.oda-footer{{margin:28px 0 0;padding:18px 0 4px;border-top:1px solid var(--rule);font-size:14px;color:var(--muted);max-width:110ch}}
.oda-footer p{{margin:0 0 8px}}
.oda-footer a{{color:inherit}}
.oda-footer ul{{margin:0 0 8px;padding-left:1.2em}}
.oda-footer .oda-nav{{display:flex;flex-wrap:wrap;align-items:center;gap:6px 18px}}
.oda-footer details{{margin:10px 0 0}}
.oda-footer summary{{cursor:pointer}}
.oda-text{{margin:8px 0 0;color:var(--ink)}}
.oda-text h2,.oda-text h3{{font-size:16px;margin:12px 0 4px}}
{THEME_BUTTON_CSS.replace("{", "{{").replace("}", "}}")}
.pagefind-ui{{--pagefind-ui-font:Inter,system-ui,sans-serif;--pagefind-ui-primary:var(--accent);--pagefind-ui-text:var(--ink);--pagefind-ui-background:Canvas;--pagefind-ui-border:var(--rule);--pagefind-ui-tag:var(--panel);--pagefind-ui-border-radius:8px;--pagefind-ui-scale:.9}}
"""

# --- Pages ----------------------------------------------------------------------------------------------------
#
# Every page is the Host: the same header, #oda-main (its content), #oda-stage (the frame of the artifact, empty and
# hidden elsewhere, kept by host.js from page to page) and #oda-after (what comes after the frame), the same footer.
# host.js swaps #oda-main and #oda-after when the reader follows a link. Every address is absolute (/...): the site
# lives at the root of its domain, and a content moved to another address by host.js keeps its links.


def footer_text(lang: str) -> str:
    if lang == "fr":
        return ("Des tableaux de bord sur des données ouvertes, calculés dans votre navigateur par DuckDB-WASM. Chaque tableau"
                " de bord et chaque page de source indique sa licence et son attribution.")
    return ("Dashboards on open data, computed in your browser by DuckDB-WASM. Each dashboard and source page states its"
            " licence and attribution.")


def layout(title: str, body: str, *, csp: str, after: str = "", description: str = "", lang: str = "en",
           pagefind_body: bool = False) -> str:
    pf = " data-pagefind-body" if pagefind_body else ""
    desc = f'<meta name="description" content="{E(description)}">\n' if description else ""
    return f"""<!DOCTYPE html>
<html lang="{E(lang)}" data-theme="light">
<head>
<meta http-equiv="Content-Security-Policy" content="{csp}">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{E(title)}</title>
{desc}{ANALYTICS if os.environ.get("ODA_ANALYTICS") == "1" else ""}<script src="/assets/theme.js"></script>
<script type="module" src="/assets/host.js"></script>
<link rel="stylesheet" href="/assets/site.css">
</head>
<body>
<header class="site"><div class="wrap">
<a class="home" href="/">Open Data Analytics</a>
<div class="end"><nav><a href="/">Gallery</a><a href="/sources/">Sources</a><a href="{REPO_URL}">GitHub</a><a href="{BI_URL}">BI Components</a></nav>
{theme_button()}</div>
</div></header>
<main class="wrap" id="oda-main"{pf}>
{body}
</main>
<div class="wrap" id="oda-stage" hidden></div>
<div class="wrap" id="oda-after"{pf}>
{after}
</div>
<footer class="site" id="oda-site-footer" lang="{E(lang)}"><div class="wrap">
<p>{footer_text(lang)}</p>
<p class="oda-legal"><a href="{UNYTICS_URL}">© {dt.date.today().year} Unytics</a><span aria-hidden="true">·</span><a href="{BI_URL}">{'Fait avec BI Components' if lang == 'fr' else 'Made with BI Components'} {BI_COMPONENTS_VERSION}</a><span aria-hidden="true">·</span><a href="{REPO_URL}">GitHub</a></p>
</div></footer>
</body>
</html>
"""


def source_chips(meta: dict, sources: dict[str, dict]) -> str:
    return "".join(
        f'<a class="chip" href="/sources/{E(sid)}/">{E(sources[sid]["title"])}</a>'
        for sid in meta.get("sources", []) if sid in sources)


def card(aid: str, meta: dict, sources: dict[str, dict]) -> str:
    href = f"/artifacts/{aid}/"
    # Always linked: the render step writes the thumbnail into _site even when the repository has none yet.
    img = f'<img src="/artifacts/{aid}/thumbnail.png" alt="" loading="lazy" width="600" height="375">'
    lang = E(meta.get("lang", ""))
    return f"""<article class="card" data-sources="{E(' '.join(meta.get('sources', [])))}" data-lang="{lang}">
<a class="thumb" href="{href}" tabindex="-1" aria-hidden="true">{img}</a>
<div class="body">
<span class="lang">{lang}</span>
<h3><a href="{href}" hreflang="{lang}">{E(meta['title'])}</a></h3>
<p>{E(meta['description'])}</p>
<div class="chips">{source_chips(meta, sources)}</div>
</div>
</article>"""


def home_page(artifacts: dict[str, dict], sources: dict[str, dict], csp: str) -> str:
    order = sorted(artifacts, key=lambda a: (str(artifacts[a].get("created")), a), reverse=True)
    cards = "\n".join(card(a, artifacts[a], sources) for a in order)
    body = f"""<h1>Open Data Analytics</h1>
<p class="lede">A gallery of dashboards on public data: fuel prices, electricity, earthquakes, road safety,
housing, energy and climate. Each one is written with <a href="{BI_URL}">BI Components</a>;
your browser downloads the data and computes every figure with DuckDB-WASM.</p>
<div class="search" id="search"></div>
<h2>All dashboards</h2>
<div class="grid">
{cards}
</div>
<p>{len(artifacts)} dashboards on {len(sources)} <a href="/sources/">sources</a>.
Want to add one? See <a href="{REPO_URL}#add-an-artifact">how to contribute</a>.</p>"""
    return layout("Open Data Analytics: dashboards on open data", body, csp=csp,
                  description="Dashboards on open data, computed in your browser with DuckDB-WASM.")


def sources_index(artifacts: dict[str, dict], sources: dict[str, dict], csp: str) -> str:
    rows = []
    for sid, s in sources.items():
        users = sum(1 for m in artifacts.values() if sid in m.get("sources", []))
        rows.append(f'<tr><td><a href="/sources/{E(sid)}/">{E(s["title"])}</a></td><td>{E(s["publisher"])}</td>'
                    f'<td>{E(s["licence"])}</td><td>{E(s["update_frequency"])}</td><td>{users}</td></tr>')
    body = f"""<h1>Sources</h1>
<p class="lede">The catalog of open datasets the dashboards read. Each source is a YAML file in
<a href="{REPO_URL}/tree/main/sources">sources/</a>; large or browser-unreadable files are mirrored as small
Parquet files in <a href="{REPO_URL}/tree/main/data">data/</a>.</p>
<table><thead><tr><th>Source</th><th>Publisher</th><th>Licence</th><th>Updated</th><th>Dashboards</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>"""
    return layout("Sources: Open Data Analytics", body, csp=csp)


def source_page(sid: str, s: dict, artifacts: dict[str, dict], sources: dict[str, dict], csp: str) -> str:
    users = [a for a, m in artifacts.items() if sid in m.get("sources", [])]
    cards = "\n".join(card(a, artifacts[a], sources) for a in users)
    cols = "".join(f"<tr><td><code>{E(str(c['name']))}</code></td><td>{E(str(c['type']))}</td>"
                   f"<td>{E(str(c['description']))}</td></tr>" for c in s.get("columns", []))
    mirror = ""
    if s.get("mirror"):
        mirror = (f'<dt>Mirror</dt><dd><a href="/{E(s["mirror"])}">{E(s["mirror"])}</a> '
                  f'(Parquet, refreshed {E(str(s.get("mirror_refreshed", "")))})</dd>')
    sql = (f"<h2>How the mirror is made</h2><pre><code>{E(s['mirror_sql'].strip())}</code></pre>"
           if s.get("mirror_sql") else "")
    notes = f"<h2>Notes</h2><p>{E(s['notes'])}</p>" if s.get("notes") else ""
    body = f"""<h1 data-pagefind-meta="title">{E(s['title'])}</h1>
<span hidden data-pagefind-filter="type">Source</span>
<p class="lede">{E(s['description'])}</p>
<dl class="facts">
<dt>Publisher</dt><dd>{E(s['publisher'])}</dd>
<dt>Licence</dt><dd><a href="{E(s['licence_url'])}">{E(s['licence'])}</a></dd>
<dt>Attribution</dt><dd>{E(s['attribution'])}</dd>
<dt>Dataset page</dt><dd><a href="{E(s['homepage'])}">{E(s['homepage'])}</a></dd>
<dt>Original file</dt><dd><a href="{E(s['original_url'])}">{E(s['original_url'])}</a> ({E(s['format'])}{', ' + E(s['size']) if s.get('size') else ''})</dd>
<dt>Updated</dt><dd>{E(s['update_frequency'])}</dd>
{mirror}
</dl>
<h2>Dashboards using this source</h2>
<div class="grid">{cards or '<p>None yet.</p>'}</div>
<h2>Key columns</h2>
<table><thead><tr><th>Column</th><th>Type</th><th>Description</th></tr></thead><tbody>{cols}</tbody></table>
{sql}{notes}"""
    return layout(f"{s['title']}: Open Data Analytics", body, csp=csp, description=s["description"][:300],
                  pagefind_body=True)


# --- Artifacts --------------------------------------------------------------------------------------------------


class _Text(HTMLParser):
    """The text of a fragment, for the page of the artifact (search engines, Pagefind, screen readers): its headings,
    paragraphs and list items, and the titles of its components; never its styles, scripts or SQL."""

    SKIP = {"style", "script", "source-table", "source-view", "template"}
    BLOCKS = {"h1": "h2", "h2": "h3", "h3": "h3", "h4": "h3", "p": "p", "li": "p", "figcaption": "p", "summary": "p"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[tuple[str, str]] = []
        self.skip = 0
        self.block: str | None = None
        self.text = ""

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
        elif self.skip:
            return
        elif tag in self.BLOCKS and self.block is None:
            self.block, self.text = self.BLOCKS[tag], ""
        elif "-" in tag and self.block is None:
            title = dict(attrs).get("title") or dict(attrs).get("label")
            if title:
                self.parts.append(("li", title))

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
        elif self.block and self.BLOCKS.get(tag) == self.block:
            text = " ".join(self.text.split())
            if text:
                self.parts.append((self.block, text))
            self.block = None

    def handle_data(self, data):
        if self.block and not self.skip:
            self.text += data


def fragment_text(html_text: str) -> str:
    parser = _Text()
    parser.feed(html_text)
    parser.close()
    out, items = [], []
    for tag, text in parser.parts:
        if tag == "li":
            items.append(f"<li>{E(text)}</li>")
            continue
        if items:
            out.append(f"<ul>{''.join(items)}</ul>")
            items = []
        out.append(f"<{tag}>{E(text)}</{tag}>")
    if items:
        out.append(f"<ul>{''.join(items)}</ul>")
    return "\n".join(out)


def labels(lang: str) -> dict[str, str]:
    fr = lang == "fr"
    return {
        "gallery": "Toutes les analyses" if fr else "All dashboards",
        "about": "À propos" if fr else "About",
        "sources": "Sources",
        "download": "Télécharger le HTML" if fr else "Download the HTML",
        "code": "Code de la page" if fr else "Page source",
        "text": "Version texte" if fr else "Text version",
        "noscript": ("Ce tableau de bord a besoin de JavaScript : téléchargez le HTML ci-dessous, ou lisez sa version texte."
                     if fr else "This dashboard needs JavaScript: download its HTML below, or read its text version."),
    }


def artifact_page(aid: str, meta: dict, sources: dict[str, dict], csp: str, src: Path = ARTIFACTS_DIR) -> str:
    """The page of an artifact: the Host shows the fragment in its frame (#oda-stage); around it, what a page of its
    own must say (title, description, sources with their licences and attributions) and the text of the fragment."""
    lang = meta.get("lang", "en")
    t = labels(lang)
    fragment = (src / aid / "dashboard.html").read_text(encoding="utf-8")
    items = "".join(
        f'<li><a href="/sources/{E(sid)}/" data-pagefind-filter="source">{E(sources[sid]["title"])}</a>: '
        f'{E(sources[sid]["attribution"])} (<a href="{E(sources[sid]["licence_url"])}">licence</a>)</li>'
        for sid in meta.get("sources", []))
    body = f"""<div class="oda-crumbs"><a href="/">{t['gallery']}</a><span aria-hidden="true">›</span><h1>{E(meta['title'])}</h1></div>
<div data-oda-artifact="{E(aid)}" data-lang="{E(lang)}" data-title="{E(meta['title'])}" hidden></div>
<noscript><p>{t['noscript']}</p></noscript>
<span hidden data-pagefind-filter="type">Dashboard</span>
<span hidden data-pagefind-meta="image">/artifacts/{E(aid)}/thumbnail.png</span>"""
    after = f"""<footer class="oda-footer" lang="{E(lang)}">
<p><strong>{t['about']}.</strong> <span data-pagefind-meta="description">{E(meta['description'])}</span></p>
<p><strong>{t['sources']}</strong></p>
<ul>{items}</ul>
<p class="oda-nav"><a href="/artifacts/{E(aid)}/{E(aid)}.html" download="{E(aid)}.html" data-oda-download>{t['download']}</a><a href="{REPO_URL}/tree/main/artifacts/{E(aid)}">{t['code']}</a></p>
<details><summary>{t['text']}</summary><div class="oda-text">
{fragment_text(fragment)}
</div></details>
</footer>"""
    return layout(f"{meta['title']}: Open Data Analytics", body, csp=csp, after=after, description=meta["description"],
                  lang=lang, pagefind_body=True)


def download_page(aid: str, meta: dict, sources: dict[str, dict], src: Path = ARTIFACTS_DIR) -> str:
    """The artifact as a whole page of its own, to download: bi-components.js (deferred) and the fragment, whose mirrors
    are read from the site (absolute addresses: the file works anywhere, opened from disk too), then the
    attributions the licences ask for."""
    lang = meta.get("lang", "en")
    t = labels(lang)
    fragment = (src / aid / "dashboard.html").read_text(encoding="utf-8")
    fragment = fragment.replace('"../../data/', f'"{SITE_URL}/data/')
    credits = "; ".join(f'{E(sources[sid]["attribution"])} (<a href="{E(sources[sid]["licence_url"])}">{E(sources[sid]["licence"])}</a>)'
                        for sid in meta.get("sources", []))
    return f"""<!DOCTYPE html>
<html lang="{E(lang)}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{E(meta['title'])}</title>
<meta name="description" content="{E(meta['description'])}">
<script src="{BI_COMPONENTS_SCRIPT}" defer></script>
</head>
<body>
{fragment.strip()}
<p style="font-size:13px;color:color-mix(in srgb,CanvasText 65%,transparent)">{t['sources']}{' :' if lang == 'fr' else ':'} {credits}. <a href="{SITE_URL}/artifacts/{E(aid)}/">{SITE_URL}/artifacts/{E(aid)}/</a></p>
</body>
</html>
"""


def catalog_json(artifacts: dict[str, dict], sources: dict[str, dict]) -> str:
    def plain(d: dict) -> dict:
        return {k: (v.isoformat() if isinstance(v, (dt.date, dt.datetime)) else v) for k, v in d.items()}
    return json.dumps({
        "site": SITE_URL,
        "bi_components": BI_COMPONENTS_VERSION,
        "artifacts": [{**plain(m), "url": f"{SITE_URL}/artifacts/{a}/",
                       "dashboard_url": f"{SITE_URL}/artifacts/{a}/dashboard.html",
                       "download_url": f"{SITE_URL}/artifacts/{a}/{a}.html"} for a, m in artifacts.items()],
        "sources": [{"id": sid, **plain(s), "mirror_url": f"{SITE_URL}/{s['mirror']}" if s.get("mirror") else None}
                    for sid, s in sources.items()],
    }, ensure_ascii=False, indent=1)


def host_js() -> str:
    return (ROOT / "scripts" / "host.js").read_text(encoding="utf-8").replace("__BI_COMPONENTS_HOST__", BI_COMPONENTS_HOST)


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def build(out: Path, src: Path = ARTIFACTS_DIR) -> None:
    """The site, from the artifacts of `src` (artifacts/; the tests build fixtures of their own)."""
    sources = load_sources()
    artifacts = load_artifacts(src)
    csp = site_csp(sources)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    if DATA_DIR.exists():
        shutil.copytree(DATA_DIR, out / "data")
    write(out / "assets" / "site.css", SITE_CSS)
    write(out / "assets" / "theme.js", THEME_JS)
    write(out / "assets" / "host.js", host_js())
    for aid, meta in artifacts.items():
        folder = out / "artifacts" / aid
        write(folder / "index.html", artifact_page(aid, meta, sources, csp, src))
        shutil.copyfile(src / aid / "dashboard.html", folder / "dashboard.html")
        write(folder / f"{aid}.html", download_page(aid, meta, sources, src))
        thumb = src / aid / "thumbnail.png"
        if thumb.exists():
            shutil.copyfile(thumb, folder / "thumbnail.png")
    for sid, s in sources.items():
        write(out / "sources" / sid / "index.html", source_page(sid, s, artifacts, sources, csp))
    write(out / "sources" / "index.html", sources_index(artifacts, sources, csp))
    write(out / "index.html", home_page(artifacts, sources, csp))
    write(out / "404.html", layout("Not found: Open Data Analytics",
                                   '<h1>Not found</h1><p class="lede">This page does not exist. '
                                   'Back to the <a href="/">gallery</a>.</p>', csp=csp))
    write(out / "catalog.json", catalog_json(artifacts, sources))
    print(f"built {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}: "
          f"{len(artifacts)} artifacts, {len(sources)} sources")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=ROOT / "_site")
    parser.add_argument("--artifacts", type=Path, default=ARTIFACTS_DIR, help="the folder of the artifacts (tests: fixtures)")
    options = parser.parse_args()
    build(options.out.resolve(), options.artifacts.resolve())
    return 0


if __name__ == "__main__":
    sys.exit(main())
