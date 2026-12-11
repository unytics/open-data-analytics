"""Build the static site of the gallery into _site/.

    python scripts/build_site.py [--out _site]

- /index.html: the gallery (cards: thumbnail, title, description, sources) and the Pagefind search box;
- /artifacts/<id>/index.html: each artifact as written, plus, injected here, the Content-Security-Policy
  (first element of <head>) and a footer with the description, the sources, their licences and attributions;
- /sources/<id>/: one page per source (description, licence, attribution, columns, artifacts that use it);
- /data/: the Parquet mirrors; /catalog.json: artifacts and sources, for tools.

Run `npx pagefind --site _site` afterwards for the search index (CI and deploy do).
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from catalog import (  # noqa: E402
    ARTIFACTS_DIR,
    BI_COMPONENTS_BASE,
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
JSDELIVR = "https://cdn.jsdelivr.net"
DUCKDB_EXTENSIONS = "https://extensions.duckdb.org"
INTER = BI_COMPONENTS_BASE + "inter.woff2"

E = html.escape

# --- Content-Security-Policy ----------------------------------------------------------------------------------


def artifact_csp(meta: dict, sources: dict[str, dict], page: str) -> str:
    """The policy of one artifact page.

    Scripts: jsDelivr (BI Components, then the DuckDB-WASM, ECharts and SSF modules it imports), the site itself
    for /assets/theme.js (the light/dark switch the build adds), no inline script, and 'wasm-unsafe-eval' to compile
    DuckDB's WebAssembly. DuckDB runs in a worker created from a
    blob: URL, which inherits this policy. Connections: the site itself (mirrors in /data/), jsDelivr (the
    .wasm files), extensions.duckdb.org (the Parquet extension) and the hosts of the original files the page
    reads, nothing else.
    """
    hosts = []
    for sid in meta.get("sources") or []:
        url = sources.get(sid, {}).get("original_url", "")
        if url and url in page:
            hosts.append("https://" + host_of(url))
    connect = " ".join(["'self'", JSDELIVR, DUCKDB_EXTENSIONS, *sorted(set(hosts))])
    return "; ".join([
        "default-src 'none'",
        # 'self': /assets/theme.js of the site, the light/dark switch (an artifact may load no script of its own:
        # the validator allows bi-components.js only)
        f"script-src 'self' {JSDELIVR} 'wasm-unsafe-eval'",
        "worker-src blob:",
        f"connect-src {connect}",
        f"style-src 'self' 'unsafe-inline' {JSDELIVR}",
        f"font-src {JSDELIVR}",
        "img-src 'self' data: blob:",
        "base-uri 'none'",
        "form-action 'none'",
    ])


GALLERY_CSP = "; ".join([
    "default-src 'none'",
    "script-src 'self' 'wasm-unsafe-eval'",
    "connect-src 'self'",
    f"style-src 'self' 'unsafe-inline'",
    f"font-src {JSDELIVR}",
    "img-src 'self' data:",
    "base-uri 'none'",
    "form-action 'none'",
])

# --- Light and dark ---------------------------------------------------------------------------------------------
#
# Every page of the site is light by default, for everyone, whatever the browser prefers: the build writes
# <html data-theme="light">, which layout.css of BI Components follows (color-scheme), and so does the CSS of the
# gallery. A button in the header of the gallery and in the footer of each artifact switches to dark; theme.js,
# served by the site (no inline script), keeps the choice in localStorage, shared by every page of the gallery, and
# applies it from <head>, before the first paint.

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

FOOTER_CSS = f"""
@font-face{{font-family:Inter;src:url("{INTER}") format("woff2");font-weight:100 900;font-display:swap}}
.oda-footer{{margin:40px 0 0;padding:18px 0 4px;border-top:1px solid color-mix(in srgb,CanvasText 15%,transparent);font:13px/1.55 Inter,system-ui,sans-serif;color:color-mix(in srgb,CanvasText 70%,transparent);max-width:110ch}}
.oda-footer p{{margin:0 0 8px}}
.oda-footer a{{color:inherit}}
.oda-footer ul{{margin:0 0 8px;padding-left:1.2em}}
.oda-footer .oda-nav{{display:flex;flex-wrap:wrap;align-items:center;gap:6px 18px}}
{THEME_BUTTON_CSS.replace("{", "{{").replace("}", "}}")}
"""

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
header.site .end{{display:flex;align-items:center;gap:18px;flex-wrap:wrap}}
{THEME_BUTTON_CSS.replace("{", "{{").replace("}", "}}")}
.pagefind-ui{{--pagefind-ui-font:Inter,system-ui,sans-serif;--pagefind-ui-primary:var(--accent);--pagefind-ui-text:var(--ink);--pagefind-ui-background:Canvas;--pagefind-ui-border:var(--rule);--pagefind-ui-tag:var(--panel);--pagefind-ui-border-radius:8px;--pagefind-ui-scale:.9}}
"""

# --- Pages ----------------------------------------------------------------------------------------------------


def layout(title: str, body: str, *, depth: int, head_extra: str = "", pagefind_body: bool = False) -> str:
    root = "../" * depth
    pf = " data-pagefind-body" if pagefind_body else ""
    return f"""<!DOCTYPE html>
<html lang="en" data-theme="light">
<head>
<meta http-equiv="Content-Security-Policy" content="{GALLERY_CSP}">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{E(title)}</title>
<script src="{root}assets/theme.js"></script>
<link rel="stylesheet" href="{root}assets/site.css">
{head_extra}</head>
<body>
<header class="site"><div class="wrap">
<a class="home" href="{root}">Open Data Analytics</a>
<div class="end"><nav><a href="{root}">Gallery</a><a href="{root}sources/">Sources</a><a href="{REPO_URL}">GitHub</a><a href="{BI_URL}">BI Components</a></nav>
{theme_button()}</div>
</div></header>
<main class="wrap"{pf}>
{body}
</main>
<footer class="site"><div class="wrap">
Dashboards on open data, written with <a href="{BI_URL}">BI Components</a> and queried in your browser by DuckDB-WASM.
Each dashboard and source page states its licence and attribution. <a href="{REPO_URL}">Source on GitHub</a>.
</div></footer>
</body>
</html>
"""


def source_chips(meta: dict, sources: dict[str, dict], root: str) -> str:
    return "".join(
        f'<a class="chip" href="{root}sources/{E(sid)}/">{E(sources[sid]["title"])}</a>'
        for sid in meta.get("sources", []) if sid in sources)


def card(aid: str, meta: dict, sources: dict[str, dict]) -> str:
    href = f"artifacts/{aid}/"
    # Always linked: the render step writes the thumbnail into _site even when the repository has none yet.
    img = f'<img src="artifacts/{aid}/thumbnail.png" alt="" loading="lazy" width="600" height="375">'
    return f"""<article class="card" data-sources="{E(' '.join(meta.get('sources', [])))}">
<a class="thumb" href="{href}" tabindex="-1" aria-hidden="true">{img}</a>
<div class="body">
<span class="lang">{E(meta.get('lang', ''))}</span>
<h3><a href="{href}" hreflang="{E(meta.get('lang', ''))}">{E(meta['title'])}</a></h3>
<p>{E(meta['description'])}</p>
<div class="chips">{source_chips(meta, sources, '')}</div>
</div>
</article>"""


def home_page(artifacts: dict[str, dict], sources: dict[str, dict], out: Path) -> str:
    order = sorted(artifacts, key=lambda a: (str(artifacts[a].get("created")), a), reverse=True)
    cards = "\n".join(card(a, artifacts[a], sources)
                      for a in order)
    body = f"""<h1>Open Data Analytics</h1>
<p class="lede">A gallery of dashboards on public data: fuel prices, electricity, earthquakes, road safety,
housing, energy and climate. Each one is a static page written with <a href="{BI_URL}">BI Components</a>;
your browser downloads the data and computes every figure with DuckDB-WASM.</p>
<div class="search" id="search"></div>
<h2>All dashboards</h2>
<div class="grid">
{cards}
</div>
<p>{len(artifacts)} dashboards on {len(sources)} <a href="sources/">sources</a>.
Want to add one? See <a href="{REPO_URL}#add-an-artifact">how to contribute</a>.</p>"""
    head = """<link rel="stylesheet" href="pagefind/pagefind-ui.css">
<script src="pagefind/pagefind-ui.js" defer></script>
<script src="assets/search.js" defer></script>
"""
    return layout("Open Data Analytics: dashboards on open data", body, depth=0, head_extra=head)


SEARCH_JS = """window.addEventListener('DOMContentLoaded', () => {
  if (!window.PagefindUI) return;
  new PagefindUI({ element: '#search', showSubResults: false, showImages: true, resetStyles: false,
    translations: { placeholder: 'Search dashboards and sources' } });
});
"""


def sources_index(artifacts: dict[str, dict], sources: dict[str, dict]) -> str:
    rows = []
    for sid, s in sources.items():
        users = sum(1 for m in artifacts.values() if sid in m.get("sources", []))
        rows.append(f'<tr><td><a href="{E(sid)}/">{E(s["title"])}</a></td><td>{E(s["publisher"])}</td>'
                    f'<td>{E(s["licence"])}</td><td>{E(s["update_frequency"])}</td><td>{users}</td></tr>')
    body = f"""<h1>Sources</h1>
<p class="lede">The catalog of open datasets the dashboards read. Each source is a YAML file in
<a href="{REPO_URL}/tree/main/sources">sources/</a>; large or browser-unreadable files are mirrored as small
Parquet files in <a href="{REPO_URL}/tree/main/data">data/</a>.</p>
<table><thead><tr><th>Source</th><th>Publisher</th><th>Licence</th><th>Updated</th><th>Dashboards</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table>"""
    return layout("Sources: Open Data Analytics", body, depth=1)


def source_page(sid: str, s: dict, artifacts: dict[str, dict], sources: dict[str, dict], out: Path) -> str:
    users = [a for a, m in artifacts.items() if sid in m.get("sources", [])]
    cards = "\n".join(card(a, artifacts[a], sources)
                      .replace('href="artifacts/', 'href="../../artifacts/')
                      .replace('src="artifacts/', 'src="../../artifacts/')
                      .replace('href="sources/', 'href="../../sources/')
                      for a in users)
    cols = "".join(f"<tr><td><code>{E(str(c['name']))}</code></td><td>{E(str(c['type']))}</td>"
                   f"<td>{E(str(c['description']))}</td></tr>" for c in s.get("columns", []))
    mirror = ""
    if s.get("mirror"):
        mirror = (f'<dt>Mirror</dt><dd><a href="../../{E(s["mirror"])}">{E(s["mirror"])}</a> '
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
    return layout(f"{s['title']}: Open Data Analytics", body, depth=2, pagefind_body=True)


def artifact_footer(aid: str, meta: dict, sources: dict[str, dict]) -> str:
    items = []
    for sid in meta.get("sources", []):
        s = sources[sid]
        items.append(
            f'<li><a href="../../sources/{E(sid)}/" data-pagefind-filter="source">{E(s["title"])}</a>: '
            f'{E(s["attribution"])} (<a href="{E(s["licence_url"])}">licence</a>)</li>')
    fr = meta.get("lang") == "fr"
    t = {
        "about": "À propos" if fr else "About",
        "sources": "Sources" if fr else "Sources",
        "gallery": "Toutes les analyses" if fr else "All dashboards",
        "code": "Code de la page" if fr else "Page source",
        "built": "Fait avec" if fr else "Built with",
    }
    return f"""<footer class="oda-footer" lang="{E(meta.get('lang', 'en'))}">
<p><strong>{t['about']}.</strong> <span data-pagefind-meta="description">{E(meta['description'])}</span></p>
<p><strong>{t['sources']}</strong></p>
<ul>{''.join(items)}</ul>
<p class="oda-nav"><a href="../../">{t['gallery']}</a><a href="{REPO_URL}/tree/main/artifacts/{E(aid)}">{t['code']}</a><span>{t['built']} <a href="{BI_URL}">BI Components</a> {BI_COMPONENTS_VERSION}</span>{theme_button(meta.get('lang', 'en'))}</p>
<span hidden data-pagefind-filter="type">Dashboard</span>
<span hidden data-pagefind-meta="image">/artifacts/{E(aid)}/thumbnail.png</span>
<span hidden data-pagefind-meta="title">{E(meta['title'])}</span>
</footer>
"""


def build_artifact(aid: str, meta: dict, sources: dict[str, dict]) -> str:
    """The artifact as written, with the CSP first in <head> and the attribution footer at the end of <body>."""
    page = (ARTIFACTS_DIR / aid / "index.html").read_text(encoding="utf-8")
    csp = f'<meta http-equiv="Content-Security-Policy" content="{artifact_csp(meta, sources, page)}">'
    page, n = re.subn(r"<head>", "<head>\n" + csp + '\n<script src="../../assets/theme.js"></script>', page, count=1, flags=re.I)
    if n != 1:
        raise SystemExit(f"artifacts/{aid}/index.html has no <head>")
    page, n = re.subn(r"<html\b", '<html data-theme="light"', page, count=1, flags=re.I)
    if n != 1:
        raise SystemExit(f"artifacts/{aid}/index.html has no <html>")
    page = re.sub(r"</head>", f"<style>{FOOTER_CSS}</style>\n</head>", page, count=1, flags=re.I)
    page, n = re.subn(r"<body([^>]*)>", r"<body\1 data-pagefind-body>", page, count=1, flags=re.I)
    if n != 1:
        raise SystemExit(f"artifacts/{aid}/index.html has no <body>")
    idx = page.lower().rfind("</body>")
    if idx < 0:
        raise SystemExit(f"artifacts/{aid}/index.html has no </body>")
    return page[:idx] + artifact_footer(aid, meta, sources) + page[idx:]


def catalog_json(artifacts: dict[str, dict], sources: dict[str, dict]) -> str:
    def plain(d: dict) -> dict:
        return {k: (v.isoformat() if isinstance(v, (dt.date, dt.datetime)) else v) for k, v in d.items()}
    return json.dumps({
        "site": SITE_URL,
        "bi_components": BI_COMPONENTS_VERSION,
        "artifacts": [{**plain(m), "url": f"{SITE_URL}/artifacts/{a}/"} for a, m in artifacts.items()],
        "sources": [{"id": sid, **plain(s), "mirror_url": f"{SITE_URL}/{s['mirror']}" if s.get("mirror") else None}
                    for sid, s in sources.items()],
    }, ensure_ascii=False, indent=1)


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def build(out: Path) -> None:
    sources = load_sources()
    artifacts = load_artifacts()
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    if DATA_DIR.exists():
        shutil.copytree(DATA_DIR, out / "data")
    write(out / "assets" / "site.css", SITE_CSS)
    write(out / "assets" / "search.js", SEARCH_JS)
    write(out / "assets" / "theme.js", THEME_JS)
    for aid, meta in artifacts.items():
        write(out / "artifacts" / aid / "index.html", build_artifact(aid, meta, sources))
        thumb = ARTIFACTS_DIR / aid / "thumbnail.png"
        if thumb.exists():
            shutil.copyfile(thumb, out / "artifacts" / aid / "thumbnail.png")
    for sid, s in sources.items():
        write(out / "sources" / sid / "index.html", source_page(sid, s, artifacts, sources, out))
    write(out / "sources" / "index.html", sources_index(artifacts, sources))
    write(out / "index.html", home_page(artifacts, sources, out))
    write(out / "404.html", layout("Not found: Open Data Analytics",
                                   '<h1>Not found</h1><p class="lede">This page does not exist. '
                                   'Back to the <a href="/">gallery</a>.</p>', depth=0)
          .replace('href="assets/', 'href="/assets/'))
    write(out / "catalog.json", catalog_json(artifacts, sources))
    print(f"built {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out}: "
          f"{len(artifacts)} artifacts, {len(sources)} sources")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=ROOT / "_site")
    build(parser.parse_args().out.resolve())
    return 0


if __name__ == "__main__":
    sys.exit(main())
