"""Build the static site of the gallery into _site/.

    python scripts/build_site.py [--out _site]

The site is one Host (assets/host.js, see scripts/host.js) on every page, with navigation without reload. Each
artifact is a fragment (artifacts/<id>/dashboard.html) that the Host shows with embedDashboard of BI Components in a
sandboxed frame, its tables loaded by DuckDB-WASM in the Host. The build writes:

- /index.html: the gallery: the hero (the promise, the calls to action, the capture of a
  dashboard), the Pagefind search, filters by topic and language
  (host.js), compact rows of dashboards (thumbnail, title, description, language, topics, sources), how to use it in Claude;
- /artifacts/<id>/index.html: the page of an artifact, for direct links, search engines and Pagefind: its title,
  description, sources with their licences and attributions, the text of the fragment, and the Host that shows it;
- /artifacts/<id>/dashboard.html: the fragment, which the Host fetches;
- /artifacts/<id>/<id>.html: the page to download, a whole document of its own (bi-components.js, the fragment with the
  addresses of the mirrors made absolute, the attributions);
- /sources/<id>/: one page per source (description, licence, attribution, columns, artifacts that use it);
- /vision/: why the gallery exists, and the path from Claude to a published dashboard;
- /how-it-works/: the technical side of the gallery, kept off the home page;
- /use-in-claude/: the step-by-step guide to the connector (add it, ask, propose a dashboard), with links to the
  official documentation of Claude and the captures of static/use-in-claude/ that exist;
- /favicon.svg, /favicon.ico, /apple-touch-icon.png, /og-image.png, /logo.svg, /hero-*.webp|jpg: copied from static/
  (scripts/brand_assets.mjs);
- /data/: the Parquet mirrors; /catalog.json: artifacts and sources, for tools;
- /sitemap.xml: every page written above but the 404 (scripts/sitemap.py); /robots.txt comes from static/.
- /llms.txt (llmstxt.org): the connector, the pages about the gallery, every dashboard and source (not in the sitemap).

Every page but the 404 has a canonical link and structured data (schema.org JSON-LD: structured_data).

Community features (votes, Popular / Recent sorting, reports), only when the build has the site key of the Turnstile
widget (ODA_TURNSTILE_SITE_KEY, deploy.yml: the secret TURNSTILE_SITE_KEY written by Terraform): a vote button on each
card and artifact page, the sort buttons of the gallery and a discreet Report button, all hidden until /api/counts
answers (host.js); without the key, none of it is written.

Every page has the same Content-Security-Policy (SITE_CSP). Run `npx pagefind --site _site` afterwards for the search
index (CI and deploy do).
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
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
    MIRROR_BASE_URL,
    mirror_public_url,
    mirror_url_from_artifact,
    load_sources,
)
from sitemap import lastmod, sitemap_xml  # noqa: E402

REPO_URL = "https://github.com/unytics/open-data-analytics"
BI_URL = "https://unytics.io/bi-components/"
UNYTICS_URL = "https://unytics.io"
JSDELIVR = "https://cdn.jsdelivr.net"
DUCKDB_EXTENSIONS = "https://extensions.duckdb.org"
PLAUSIBLE = "https://plausible.io"
# Audience measurement (Plausible, the same site as unytics.io and bi-components: script pa-…js, filtered by hostname), on
# the pages of the Host only: never in the frame of an artifact nor in the page to download. Written only when the
# build runs with ODA_ANALYTICS=1 (deploy.yml): local builds and CI send nothing. Plausible follows history.pushState
# by itself, so each page of the navigation without reload is counted.
ANALYTICS = """<script async src="https://plausible.io/js/pa-YHunZhK65WvaJpQXfwUD_.js"></script>
<script>window.plausible=window.plausible||function(){(plausible.q=plausible.q||[]).push(arguments)},plausible.init=plausible.init||function(i){plausible.o=i||{}};plausible.init()</script>
"""
INTER = BI_COMPONENTS_BASE + "inter.woff2"
# Favicons, logo and images: static/ is copied to the root of the site. favicon.svg is the mark of the header (MARK),
# logo.svg the logo of Open Data Analytics on unytics.io (the amber hexagon: image for social networks and hero); the
# other files are made from them by scripts/brand_assets.mjs, with captures of a real dashboard of the site.
STATIC_DIR = ROOT / "static"
SITE_NAME = "Open Data Analytics"
HEADLINE = "Analyze open data from your Claude or ChatGPT"
# The headline in the hero: "Claude or ChatGPT" kept on one line (no orphan word, on a phone too)
KEEP = "Claude or ChatGPT"
HEADLINE_HTML = HEADLINE.replace(KEEP, f'<span class="nowrap">{KEEP}</span>')
SITE_DESCRIPTION = ("Find and analyze public data from your own Claude or ChatGPT with one MCP connector, then propose your "
                    "dashboard to the gallery: each proposal is reviewed before it is published for everyone.")
OG_IMAGE = ("/og-image.png", 1200, 630, "Open Data Analytics: a dashboard of the gallery, the logo and the title")
THEME_COLOR = "#0e7490"  # the cyan of BI Components (--accent of the site)
# The capture of the hero of the home page (scripts/brand_assets.mjs --only hero): the dashboard, light and dark, in
# WebP at 720 and 1440 px wide with a JPEG fallback, all HERO_SHOT[1] x HERO_SHOT[2] in proportion.
HERO_SHOT = ("renewables-europe", 1440, 940)

E = html.escape

# The site key of the Turnstile widget of the gallery (public; deploy.yml gives it from the secret TURNSTILE_SITE_KEY,
# written by Terraform in unytics/terraform). Without it, the build writes no vote, sort or report control.
TURNSTILE = "https://challenges.cloudflare.com"


def turnstile_site_key() -> str:
    return os.environ.get("ODA_TURNSTILE_SITE_KEY", "").strip()


# The reasons of a report: the same as REPORT_REASONS of mcp/oda_mcp/store.py (a test checks it)
REPORT_REASONS = {
    "wrong-data": "Wrong or misleading figures",
    "licence": "Licence or attribution not respected",
    "personal-data": "Personal data",
    "offensive": "Offensive content",
    "spam": "Spam",
    "other": "Something else",
}

# --- Content-Security-Policy ----------------------------------------------------------------------------------


def site_csp(sources: dict[str, dict]) -> str:
    """The policy of every page of the site: each page is the Host, which may show any artifact.

    Scripts: the site itself (theme.js, host.js, Pagefind), jsDelivr (bi-components-host.js, the DuckDB engine and
    DuckDB-WASM in the Host; bi-components.js, ECharts and SSF in the frames), 'wasm-unsafe-eval' to compile the
    WebAssembly of DuckDB and Pagefind, plausible.io (audience, deploy only). 'unsafe-inline' is for the frames of
    embedDashboard: a frame written inline (srcdoc) inherits the policy of its parent, and the scripts of an artifact are
    inline; the only inline script of the pages of the site is the one-line queue of Plausible. A frame adds its own policy on top (connect-src 'none': no network). DuckDB runs in a worker created
    from a blob: URL, Pagefind in one of the site. Connections, from the Host only: the site (fragments, mirrors in /data/, Pagefind,
    and /api/: the votes, reports and counts of the gallery), jsDelivr (the .wasm files), extensions.duckdb.org (the
    Parquet extension) and the hosts of the original files of the catalog. challenges.cloudflare.com: the Turnstile
    challenge of a vote or a report (its script, loaded once /api/counts answers on a page with vote buttons, and its
    frame).
    """
    hosts = sorted({"https://" + host_of(s["original_url"]) for s in sources.values() if s.get("original_url")})
    connect = " ".join(["'self'", JSDELIVR, DUCKDB_EXTENSIONS, PLAUSIBLE, *hosts])
    return "; ".join([
        "default-src 'none'",
        f"script-src 'self' 'unsafe-inline' {JSDELIVR} {PLAUSIBLE} {TURNSTILE} 'wasm-unsafe-eval'",
        "worker-src 'self' blob:",
        f"connect-src {connect}",
        f"style-src 'self' 'unsafe-inline' {JSDELIVR}",
        f"font-src {JSDELIVR} data:",
        "img-src 'self' data: blob:",
        f"frame-src {TURNSTILE}",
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
      var label = buttons[i].querySelector('.oda-theme-label') || buttons[i];
      label.textContent = dark ? buttons[i].getAttribute('data-light-label') : buttons[i].getAttribute('data-dark-label');
      buttons[i].setAttribute('aria-label', label.textContent);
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
            f'data-dark-label="{dark}" data-light-label="{light}"><span class="oda-theme-label">{dark}</span></button>')


# --- Styles ---------------------------------------------------------------------------------------------------
#
# The colours of BI Components (cyan #0891b2 / #0e7490 on slate, unytics.io/bi-components), light by default and
# dark when <html data-theme="dark">. One definition per colour; Inter is the only font (from jsDelivr, as before).

BASE_CSS = f"""
@font-face{{font-family:Inter;src:url("{INTER}") format("woff2");font-weight:100 900;font-display:swap}}
:root{{color-scheme:light;--bg:#fff;--ink:#0f172a;--muted:#475569;--rule:#e2e8f0;--panel:#f1f5f9;--tint:#ecf8fb;--accent:#0e7490;--fill:#0e7490;--on-fill:#fff;--warm:#b45332;--focus:#0891b2}}
:root[data-theme="dark"]{{color-scheme:dark;--bg:#0b1120;--ink:#e2e8f0;--muted:#94a3b8;--rule:#1e293b;--panel:#111a2e;--tint:#0d2230;--accent:#5fd4e8;--fill:#22b8d4;--on-fill:#06222b;--warm:#f0956f;--focus:#5fd4e8}}
*{{box-sizing:border-box;min-width:0}}
html{{scroll-padding-top:16px}}
body{{margin:0;font:16px/1.55 Inter,system-ui,-apple-system,"Segoe UI",sans-serif;color:var(--ink);background:var(--bg);overflow-x:clip;-webkit-text-size-adjust:100%}}
a{{color:var(--accent);text-underline-offset:2px}}
:focus-visible{{outline:2px solid var(--focus);outline-offset:2px;border-radius:4px}}
img{{max-width:100%}}
.wrap{{max-width:1240px;margin:0 auto;padding:0 max(16px,env(safe-area-inset-left,0px));padding-inline:clamp(16px,4vw,40px)}}
.sr-only{{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}}
.skip{{position:absolute;left:12px;top:-60px;z-index:10;background:var(--fill);color:var(--on-fill);padding:8px 12px;border-radius:6px}}
.skip:focus{{top:12px}}
/* Header: the mark and name, the sections, the light/dark switch; on a phone the sections take their own line */
header.site{{border-bottom:1px solid var(--rule);background:var(--bg)}}
header.site .wrap{{display:grid;grid-template-columns:auto 1fr auto;align-items:center;gap:8px 28px;min-height:60px}}
a.home{{display:flex;align-items:center;gap:10px;font-weight:700;font-size:17px;color:var(--ink);text-decoration:none;letter-spacing:-.01em;white-space:nowrap}}
a.home svg{{flex:none}}
header.site nav{{display:flex;gap:4px;font-size:15px;overflow-x:auto;scrollbar-width:none}}
header.site nav a{{flex:none;color:var(--muted);text-decoration:none;padding:8px 10px;border-radius:6px;white-space:nowrap}}
header.site nav a:hover{{color:var(--ink);background:var(--panel)}}
header.site nav a[aria-current="page"]{{color:var(--ink);font-weight:600}}
.oda-theme{{display:inline-flex;align-items:center;gap:8px;font:inherit;font-size:14px;line-height:1;min-height:36px;padding:0 12px;border-radius:999px;cursor:pointer;color:var(--ink);background:transparent;border:1px solid var(--rule)}}
.oda-theme::before{{content:"";width:14px;height:14px;border-radius:50%;border:1.5px solid currentColor;background:linear-gradient(90deg,currentColor 50%,transparent 50%)}}
.oda-theme:hover{{background:var(--panel)}}
@media(max-width:720px){{header.site .wrap{{grid-template-columns:1fr auto;padding-top:10px}}header.site nav{{grid-column:1/-1;grid-row:2;margin:0 -10px;padding-bottom:4px}}.oda-theme-label{{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}}.oda-theme{{width:40px;justify-content:center;padding:0}}}}
/* Text */
h1{{font-size:clamp(30px,4.4vw,48px);line-height:1.08;letter-spacing:-.025em;margin:0 0 14px;font-weight:750}}
h2{{font-size:clamp(21px,2.4vw,26px);line-height:1.2;letter-spacing:-.015em;margin:0 0 12px}}
h3{{font-size:17px;line-height:1.3;margin:0}}
.lede{{max-width:62ch;color:var(--muted);margin:0 0 20px;font-size:clamp(16px,1.6vw,18px)}}
.page{{padding-top:clamp(24px,4vw,48px);padding-bottom:8px}}
section.block{{margin:clamp(36px,5vw,64px) 0}}
/* Buttons and badges */
.btn{{display:inline-flex;align-items:center;justify-content:center;gap:8px;min-height:40px;padding:0 16px;border-radius:8px;font:inherit;font-size:15px;font-weight:600;text-decoration:none;cursor:pointer;white-space:nowrap;border:1px solid var(--fill);background:var(--fill);color:var(--on-fill)}}
.btn:hover{{filter:brightness(1.08)}}
.btn.ghost{{background:transparent;color:var(--ink);border-color:var(--rule)}}
.btn.ghost:hover{{background:var(--panel);filter:none}}
.badge{{display:inline-flex;align-items:center;font-size:12px;font-weight:600;line-height:1;padding:4px 7px;border-radius:5px;background:var(--panel);color:var(--muted);white-space:nowrap}}
.badge.lang{{background:var(--tint);color:var(--accent)}}
.meta{{display:flex;flex-wrap:wrap;gap:6px;align-items:center}}
.src{{font-size:13px;color:var(--muted);text-decoration:none}}
a.src:hover{{color:var(--accent);text-decoration:underline}}
/* Filters of the gallery (host.js): the count and the empty state */
.count{{font-size:14px;color:var(--muted);margin:0}}
.empty{{padding:28px;border:1px dashed var(--rule);border-radius:10px;color:var(--muted);text-align:center}}
.card[hidden],.empty[hidden]{{display:none!important}}
/* Search (Pagefind) */
.search{{margin:0}}
.pagefind-ui{{--pagefind-ui-font:Inter,system-ui,sans-serif;--pagefind-ui-primary:var(--accent);--pagefind-ui-text:var(--ink);--pagefind-ui-background:var(--bg);--pagefind-ui-border:var(--rule);--pagefind-ui-tag:var(--panel);--pagefind-ui-border-width:1px;--pagefind-ui-border-radius:10px;--pagefind-ui-scale:.82}}
.pagefind-ui .pagefind-ui__search-input{{font-weight:400!important}}
.pagefind-ui .pagefind-ui__search-input::placeholder{{color:var(--muted)!important;opacity:1!important}}
.pagefind-ui .pagefind-ui__result-excerpt mark{{background:color-mix(in srgb,var(--fill) 25%,transparent);color:inherit}}
.pagefind-ui .pagefind-ui__result-thumb{{border-radius:6px;overflow:hidden}}
.pagefind-ui .pagefind-ui__drawer{{gap:0 40px}}
.pagefind-ui fieldset{{border:0;padding:0;margin:0}}
/* Use it in Claude */
.steps{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:20px;margin:20px 0 0;padding:0;list-style:none;counter-reset:step}}
.steps li{{counter-increment:step;padding:20px;border-radius:12px;background:var(--bg);border:1px solid var(--rule)}}
.steps li::before{{content:counter(step);display:inline-grid;place-items:center;width:28px;height:28px;border-radius:50%;background:var(--fill);color:var(--on-fill);font-weight:700;font-size:14px;margin-bottom:10px}}
.steps h3{{margin-bottom:6px}}
.steps p{{margin:0;color:var(--muted);font-size:15px}}
.copy{{display:flex;gap:6px;margin-top:12px}}
.copy input{{flex:1;font:inherit;font-size:14px;min-height:40px;padding:0 10px;border-radius:8px;border:1px solid var(--rule);background:var(--panel);color:var(--ink);font-family:ui-monospace,SFMono-Regular,Menlo,monospace}}
.copy .btn{{min-height:40px}}
@media(max-width:860px){{.steps{{grid-template-columns:minmax(0,1fr)}}}}
/* Tables */
.scroll{{overflow-x:auto;margin:0 0 24px}}
table{{border-collapse:collapse;width:100%;font-size:15px}}
th,td{{text-align:left;padding:10px 12px;border-bottom:1px solid var(--rule);vertical-align:top}}
th{{color:var(--muted);font-weight:600;font-size:13px}}
td.num{{text-align:right;font-variant-numeric:tabular-nums}}
@media(max-width:640px){{table.stack thead{{display:none}}table.stack tr{{display:grid;padding:12px 0;border-bottom:1px solid var(--rule)}}table.stack td{{display:flex;justify-content:space-between;gap:12px;border:0;padding:3px 0;text-align:right}}table.stack td::before{{content:attr(data-l);color:var(--muted);text-align:left}}table.stack td:first-child{{font-weight:600;text-align:left}}table.stack td:first-child::before{{content:none}}}}
dl.facts{{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:8px 24px;margin:0 0 24px;font-size:15px}}
dl.facts dt{{color:var(--muted)}}
dl.facts dd{{margin:0;overflow-wrap:anywhere}}
@media(max-width:560px){{dl.facts{{grid-template-columns:minmax(0,1fr);gap:2px}}dl.facts dd{{margin-bottom:10px}}}}
code{{font-size:.88em;background:var(--panel);padding:1px 5px;border-radius:4px;overflow-wrap:anywhere}}
pre{{background:var(--panel);padding:14px;border-radius:8px;overflow-x:auto;font-size:13px}}
pre code{{background:none;padding:0}}
/* Footer */
footer.site{{border-top:1px solid var(--rule);margin-top:64px;font-size:14px;color:var(--muted);background:var(--panel)}}
footer.site .wrap{{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,1fr);gap:16px 40px;padding-top:28px;padding-bottom:32px}}
footer.site p{{margin:0 0 8px;max-width:60ch}}
footer.site a{{color:inherit}}
footer.site a:hover{{color:var(--ink)}}
footer.site .links{{display:flex;flex-direction:column;gap:6px}}
.oda-legal{{display:flex;flex-wrap:wrap;gap:4px 16px;font-size:13px;grid-column:1/-1;margin:0}}
@media(max-width:640px){{footer.site .wrap{{grid-template-columns:minmax(0,1fr)}}}}
/* The page of an artifact: a bar above the frame, the frame (#oda-stage, kept from page to page), the facts below */
.oda-bar{{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px 20px;padding:14px 0 12px}}
.oda-crumbs{{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 10px;font-size:15px;color:var(--muted);min-width:0}}
.oda-crumbs a{{color:var(--muted);text-decoration:none}}
.oda-crumbs a:hover{{color:var(--accent);text-decoration:underline}}
.oda-crumbs h1{{font-size:15px;font-weight:600;letter-spacing:0;line-height:1.4;margin:0;color:var(--ink)}}
.oda-actions{{display:flex;flex-wrap:wrap;gap:8px}}
.oda-actions .btn{{min-height:36px;font-size:14px;padding:0 12px}}
#oda-stage{{min-height:60vh}}
#oda-stage[hidden]{{display:none}}
#oda-stage iframe{{display:block;width:100%;border:0;border-radius:12px}}
.oda-footer{{display:grid;grid-template-columns:minmax(0,3fr) minmax(0,2fr);gap:24px 48px;margin:32px 0 0;padding:28px 0 0;border-top:1px solid var(--rule);font-size:15px}}
.oda-footer h2{{font-size:17px;margin:0 0 8px}}
.oda-footer p{{margin:0 0 10px;color:var(--muted)}}
.oda-footer ul{{margin:0 0 10px;padding-left:1.1em;color:var(--muted)}}
.oda-footer li{{margin-bottom:6px}}
.oda-footer .reuse p{{font-size:14px}}
.oda-footer details{{grid-column:1/-1;border-top:1px solid var(--rule);padding-top:14px}}
.oda-footer summary{{cursor:pointer;font-weight:600}}
.oda-text{{margin:8px 0 0;color:var(--ink);max-width:75ch}}
.oda-text h2,.oda-text h3{{font-size:16px;margin:12px 0 4px}}
/* Key figures (scripts/key_figures.mjs, written by render.mjs): the text of the dashboard with its values, under the frame */
.oda-figures{{margin:28px 0 0;padding:22px 0 0;border-top:1px solid var(--rule);font-size:15px;color:var(--muted);max-width:90ch}}
.oda-figures h2{{font-size:17px;margin:0 0 4px;color:var(--ink)}}
.oda-figures h3{{font-size:15px;margin:16px 0 6px;color:var(--ink)}}
.oda-figures p{{margin:0 0 8px}}
.oda-figures .oda-asof{{font-size:13px;margin-bottom:12px}}
.oda-figures .oda-finding{{color:var(--ink);font-weight:600}}
.oda-kpis{{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,190px),1fr));gap:10px;margin:12px 0}}
.oda-kpis div{{padding:10px 12px;border:1px solid var(--rule);border-radius:8px}}
.oda-kpis dt{{font-size:13px}}
.oda-kpis dd{{margin:2px 0 0;font-size:18px;font-weight:650;color:var(--ink);font-variant-numeric:tabular-nums}}
.oda-charts{{margin:8px 0;padding-left:1.1em}}
.oda-charts li{{margin-bottom:4px}}
.oda-figures table{{font-size:13px}}
.oda-figures th,.oda-figures td{{padding:6px 10px}}
@media(max-width:720px){{.oda-footer{{grid-template-columns:minmax(0,1fr)}}#oda-stage iframe{{border-radius:8px}}}}
/* Cards: shared parts */
.card{{position:relative;display:flex;flex-direction:column;min-width:0}}
.card .thumb{{display:block;aspect-ratio:16/10;background:var(--panel);overflow:hidden;border-radius:10px;border:1px solid var(--rule)}}
.card img{{display:block;width:100%;height:100%;object-fit:cover;object-position:top;transition:transform .25s}}
.card:hover img{{transform:scale(1.02)}}
.card h3 a{{color:var(--ink);text-decoration:none}}
.card h3 a::after{{content:"";position:absolute;inset:0;z-index:1}}
.card:hover h3 a{{color:var(--accent)}}
.card .meta a{{position:relative;z-index:2}}
.card p{{margin:0;font-size:15px;color:var(--muted)}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,300px),1fr));gap:32px 28px;margin:16px 0 0}}
.grid .card h3{{margin:12px 0 6px}}
.grid .card .meta{{margin-top:10px}}
@media(prefers-reduced-motion:reduce){{.card img{{transition:none}}.card:hover img{{transform:none}}}}
"""

# The home page is a catalogue: the hero at the top, filters in a side column (a row of chips
# on a phone), compact rows of dashboards, then how to use the gallery from Claude.
HOME_CSS = """
.prose>*{max-width:72ch}
.prose h2{margin:32px 0 8px}
.prose p{margin:0 0 12px}
.cta{display:flex;flex-wrap:wrap;gap:10px;margin:22px 0 0}
.cta .btn{min-height:44px;font-size:16px;padding:0 18px}
.flow{--flow-gold:#b45309;--flow-gold-bg:#fef3c7;max-width:min(100%,1000px)!important;margin:20px 0 32px}
:root[data-theme="dark"] .flow{--flow-gold:#fbbf24;--flow-gold-bg:rgba(245,158,11,.14)}
.flow-steps{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:32px;margin:0;padding:0!important;list-style:none}
.flow-steps li{position:relative;display:flex;flex-direction:column;gap:6px;margin:0;padding:16px 16px 18px;border:1px solid var(--rule);border-radius:14px;background:var(--bg);box-shadow:0 1px 2px rgba(15,23,42,.04)}
.flow-steps li:not(:last-child)::after{content:"";position:absolute;top:38px;right:-27px;width:22px;height:1.5px;background:color-mix(in srgb,var(--accent) 55%,transparent)}
.flow-steps li:not(:last-child)::before{content:"";position:absolute;top:34.5px;right:-26px;width:7px;height:7px;border:solid color-mix(in srgb,var(--accent) 55%,transparent);border-width:1.5px 1.5px 0 0;transform:rotate(45deg)}
.flow-head{display:flex;align-items:center;justify-content:space-between;margin-bottom:6px}
.flow .ic{flex:none;box-sizing:content-box;padding:9px;border-radius:10px;background:var(--tint);color:var(--accent)}
.flow-n{display:inline-grid;place-items:center;min-width:24px;height:24px;padding:0 6px;border-radius:999px;border:1px solid var(--rule);color:var(--muted);font-size:13px;font-weight:600;font-variant-numeric:tabular-nums}
.flow-t{font-weight:650;font-size:16px;line-height:1.3;letter-spacing:-.01em;color:var(--ink)}
.flow-d{font-size:14px;line-height:1.45;color:var(--muted)}
.flow-steps li:last-child{border-color:color-mix(in srgb,var(--flow-gold) 35%,var(--rule))}
.flow-steps li:last-child .ic{background:var(--flow-gold-bg);color:var(--flow-gold)}
.flow-loop{position:relative;display:flex;justify-content:center;align-items:flex-start;gap:8px;margin:0 12.5% !important;padding-top:30px;font-size:14px;color:var(--muted)}
.flow-loop::before{content:"";position:absolute;top:0;left:0;right:0;height:20px;border:1.5px dashed color-mix(in srgb,var(--flow-gold) 60%,transparent);border-top:0;border-radius:0 0 14px 14px}
.flow-loop::after{content:"";position:absolute;top:-1px;left:-4.5px;width:7px;height:7px;border:solid color-mix(in srgb,var(--flow-gold) 75%,transparent);border-width:1.5px 0 0 1.5px;transform:rotate(45deg)}
.flow-loop .ic{padding:0;background:none;color:var(--flow-gold);width:18px;height:18px;margin-top:1px}
@media(max-width:860px){.flow-steps{grid-template-columns:minmax(0,1fr);gap:22px}
.flow-steps li{display:grid;grid-template-columns:auto minmax(0,1fr);column-gap:14px;row-gap:2px;padding:14px 16px}
.flow-head{grid-row:1/3;position:relative;align-self:start;margin:0}
.flow-n{position:absolute;top:-7px;left:-7px;min-width:20px;height:20px;padding:0 5px;font-size:12px;background:var(--bg)}
.flow-steps li:not(:last-child)::after{top:auto;bottom:-20px;right:auto;left:35px;width:1.5px;height:18px}
.flow-steps li:not(:last-child)::before{top:auto;bottom:-19px;right:auto;left:32.5px;transform:rotate(135deg)}
.flow-loop{margin:14px 0 0 !important;padding:10px 14px;justify-content:flex-start;border:1.5px dashed color-mix(in srgb,var(--flow-gold) 50%,transparent);border-radius:12px}
.flow-loop::before,.flow-loop::after{content:none}}
/* The manifesto under the title of the Vision page: large, on a gold rule (the gold of the logo, as the last step of
   the path); the rule is a border, so nothing decorative is read aloud */
.prose>.manifesto{max-width:30ch;margin:6px 0 32px;padding:4px 0 4px clamp(16px,2vw,24px);border-left:4px solid var(--rule-gold);font-size:clamp(22px,1rem + 1.5vw,30px);font-weight:500;line-height:1.32;letter-spacing:-.015em;color:var(--ink);text-wrap:balance}
.manifesto{--rule-gold:#d97706}
:root[data-theme="dark"] .manifesto{--rule-gold:#fbbf24}
.prose strong{font-weight:650;color:var(--ink)}
.prose ol{padding-left:1.3em}
.prose li{margin:0 0 10px}
/* The hero of the home page, after the image for social networks: on a pale tint, the logo, the promise, the calls to
   action on the left; on the right, a real dashboard in a window that runs off the edge
   of the screen (the band clips it). Below 860 px, one column: the text, then the window, whole. */
.hero{background:var(--tint);border-bottom:1px solid var(--rule);overflow:hidden}
.hero>.wrap{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.1fr);gap:32px 56px;align-items:center;padding-top:clamp(28px,5vw,64px);padding-bottom:clamp(32px,5vw,64px)}
.hero .brand{display:flex;align-items:center;gap:10px;margin:0 0 18px;font-weight:700;font-size:17px;letter-spacing:-.01em}
.hero .brand img{display:block;width:34px;height:34px}
.hero h1{font-size:clamp(32px,4.6vw,56px);line-height:1.04;letter-spacing:-.03em;margin:0 0 18px;max-width:15ch;text-wrap:balance}
.nowrap{white-space:nowrap}
.hero .lede{margin:0;max-width:44ch;font-size:clamp(17px,1.7vw,20px);line-height:1.45}
.hero .cta{margin-top:26px}
.hero .cta .btn{min-height:48px;padding:0 20px}
.hero .btn.ghost{background:var(--bg)}
.hero .btn.ghost:hover{background:var(--panel)}
.hero .more{margin:16px 0 0;font-size:15px}
.hero .more a{font-weight:600}
.shot{display:block;width:min(780px,62vw);color:inherit;text-decoration:none;border-radius:14px}
.shot .window{display:block;border-radius:14px;overflow:hidden;background:var(--bg);border:1px solid var(--rule);box-shadow:0 24px 60px -18px rgba(15,23,42,.35),0 2px 6px rgba(15,23,42,.08);transition:transform .2s,box-shadow .2s}
.shot:hover .window{transform:translateY(-3px);box-shadow:0 30px 70px -18px rgba(15,23,42,.42),0 2px 6px rgba(15,23,42,.08)}
.shot .bar{display:flex;gap:7px;align-items:center;height:32px;padding:0 14px;border-bottom:1px solid var(--rule);background:var(--panel);font-size:13px;color:var(--muted);white-space:nowrap;overflow:hidden}
.shot .bar i{flex:none;width:10px;height:10px;border-radius:50%;background:var(--rule)}
.shot .bar span{margin-left:10px;overflow:hidden;text-overflow:ellipsis}
.shot picture,.shot img{display:block;width:100%;height:auto}
.shot .caption{display:inline-block;margin:12px 0 0 2px;font-size:15px;font-weight:600;color:var(--accent)}
.shot:hover .caption{text-decoration:underline}
.shot .dark{display:none}
:root[data-theme="dark"] .shot .light{display:none}
:root[data-theme="dark"] .shot .dark{display:block}
:root[data-theme="dark"] .shot .window{box-shadow:0 24px 60px -18px rgba(0,0,0,.7),0 0 0 1px rgba(95,212,232,.08)}
:root[data-theme="dark"] .shot .bar i{background:#334155}
/* the band ends the hero: no second rule above the catalogue */
.hero+.page .finder{border-top:0;padding-top:0}
@media(max-width:860px){.hero>.wrap{grid-template-columns:minmax(0,1fr)}.shot{width:100%}.hero h1{max-width:none}}
@media(max-width:480px){.hero .cta .btn{flex:1 1 100%}}
@media(prefers-reduced-motion:reduce){.shot .window{transition:none}.shot:hover .window{transform:none}}
.finder{border-top:1px solid var(--rule);padding-top:24px}
.catalog{display:grid;grid-template-columns:220px minmax(0,1fr);gap:20px 40px;margin-top:20px}
.side{position:sticky;top:16px;align-self:start;display:grid;gap:22px}
.fgroup{display:flex;flex-direction:column;gap:2px}
.flabel{font-weight:600;font-size:14px;margin:0 0 6px}
.fbtn{display:flex;justify-content:space-between;align-items:center;gap:8px;font:inherit;font-size:15px;min-height:36px;padding:0 10px;border:0;border-radius:6px;text-align:left;background:transparent;color:var(--ink);cursor:pointer;white-space:nowrap}
.fbtn:hover{background:var(--panel)}
.fbtn[aria-pressed="true"]{background:var(--tint);color:var(--accent);font-weight:600}
.fbtn .n{color:var(--muted);font-size:13px;font-variant-numeric:tabular-nums}
.srcs{display:grid;gap:6px;font-size:14px}
.srcs a{color:var(--muted);text-decoration:none}
.srcs a:hover{color:var(--accent);text-decoration:underline}
.results .count{margin:0 0 4px}
.rows{display:grid;grid-template-columns:minmax(0,1fr)}
.rows .card{display:grid;grid-template-columns:184px minmax(0,1fr);gap:4px 22px;padding:18px 0;border-bottom:1px solid var(--rule);align-items:start}
.rows .card .thumb{border-radius:6px}
.rows .card h3{font-size:18px;letter-spacing:-.01em}
.rows .card p{font-size:15px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;margin:4px 0 8px}
.claude{border-top:1px solid var(--rule);padding-top:36px}
.claude .guide{margin:16px 0 0;font-weight:600}
/* The guide to the connector (/use-in-claude/) */
.guide-page h2{margin:40px 0 10px;scroll-margin-top:16px}
.guide-page h3{margin:20px 0 4px;font-size:16px}
.toc{display:flex;flex-wrap:wrap;gap:6px 8px;margin:0 0 8px;font-size:14px}
.toc a{padding:6px 10px;border:1px solid var(--rule);border-radius:999px;color:var(--ink);text-decoration:none;background:var(--bg)}
.toc a:hover{border-color:var(--accent);color:var(--accent)}
.howto li{padding-left:4px}
.howto .copy{max-width:520px}
.guide-page>.prompt{max-width:min(100%,900px);margin:12px 0 16px;padding:14px 16px;border:1px solid var(--rule);border-radius:12px;background:var(--bg)}
.guide-page>.prompt>p{margin:0;font-weight:550;line-height:1.4}
.official{padding:12px 14px;border-left:3px solid var(--accent);background:var(--tint);border-radius:0 8px 8px 0;font-size:15px}
.asks{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin:12px 0 16px;padding:0!important;list-style:none;max-width:min(100%,900px)!important}
.asks li{display:flex;flex-direction:column;justify-content:space-between;gap:8px;margin:0;padding:14px 16px;border:1px solid var(--rule);border-radius:12px;background:var(--bg)}
.asks p{margin:0;font-weight:550;line-height:1.4}
.asks .start{align-self:flex-start;margin-bottom:-2px;padding:3px 8px;border-radius:999px;background:var(--tint);color:var(--accent);font-size:12px;font-weight:650;line-height:1.3}
/* An example prompt and its copy button (prompt_box; host.js, [data-oda-copy-prompt]): the quotes are decorative,
   outside [data-oda-prompt], so the text copied has none */
.prompt{position:relative}
.prompt>p{padding-right:34px}
.copy-prompt{position:absolute;top:-6px;right:-8px;display:inline-grid;place-items:center;width:32px;height:32px;padding:0;border:1px solid transparent;border-radius:8px;background:transparent;color:var(--muted);cursor:pointer;-webkit-tap-highlight-color:transparent;touch-action:manipulation}
.copy-prompt::after{content:"";position:absolute;inset:-6px}
.copy-prompt:hover{background:var(--panel);color:var(--accent)}
.copy-prompt svg{width:16px;height:16px;pointer-events:none}
.copy-prompt .done,.copy-prompt[data-copied] .icon{display:none}
.copy-prompt[data-copied] .done{display:block}
.copy-prompt[data-copied]{color:var(--accent);background:var(--tint);border-color:var(--accent)}
.copy-prompt .tip{position:absolute;right:calc(100% + 6px);top:50%;transform:translateY(-50%);padding:3px 8px;border-radius:6px;background:var(--fill);color:var(--on-fill);font-size:12px;font-weight:600;line-height:1.4;white-space:nowrap;pointer-events:none;opacity:0}
.copy-prompt[data-copied] .tip{opacity:1}
.steps .prompt{margin:0 0 8px}
.steps .prompt>p{color:var(--ink)}
.guide-shot{margin:20px 0 24px;max-width:min(100%,760px)!important}
.guide-shot>a{display:block;border-radius:12px}
.guide-shot img{display:block;width:100%;height:auto;border:1px solid var(--rule);border-radius:12px;box-shadow:0 12px 32px -16px rgba(15,23,42,.3)}
.guide-shot figcaption{margin-top:8px;font-size:14px;color:var(--muted)}
.guide-shot .dark{display:none}
:root[data-theme="dark"] .guide-shot .light{display:none}
:root[data-theme="dark"] .guide-shot .dark{display:block}
@media(max-width:640px){.asks{grid-template-columns:minmax(0,1fr)}}
@media(max-width:860px){.catalog{grid-template-columns:minmax(0,1fr)}.side{position:static;gap:10px}
.fgroup{flex-direction:row;align-items:center;gap:6px;overflow-x:auto;scrollbar-width:none;margin:0 -16px;padding:2px 16px}
.flabel{flex:none;margin:0 4px 0 0;font-size:13px;color:var(--muted);font-weight:500}
.fbtn{border:1px solid var(--rule);border-radius:999px;min-height:36px;font-size:14px}
.fbtn{flex:none}.fbtn[aria-pressed="true"]{border-color:var(--accent)}.srcs{display:none}}
@media(max-width:600px){.rows .card{grid-template-columns:112px minmax(0,1fr);gap:2px 14px;padding:16px 0}.rows .card h3{font-size:17px}.rows .card p{font-size:14px}}
"""


COMMUNITY_CSS = """
.vote{position:relative;z-index:2;display:inline-flex;align-items:center;gap:5px;margin-left:auto;min-height:28px;padding:0 9px;border:1px solid var(--rule);border-radius:999px;background:var(--bg);color:var(--muted);font:inherit;font-size:13px;font-weight:600;cursor:pointer;font-variant-numeric:tabular-nums}
.vote:hover{border-color:var(--accent);color:var(--accent)}
.vote[aria-pressed="true"]{border-color:var(--accent);background:var(--tint);color:var(--accent)}
.vote:disabled{cursor:progress;opacity:.75}
.oda-actions .vote{min-height:36px;padding:0 12px;font-size:14px;margin-left:0}
.sort{display:flex;gap:6px;align-items:center}
.sort[hidden]{display:none}
.results-head{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px}
.challenge{position:fixed;right:16px;bottom:16px;z-index:50}
.challenge:empty{display:none}
.vote-note{font-size:12px;color:var(--muted)}
.report{font-size:13px;color:var(--muted);margin:10px 0 0}
.report summary{cursor:pointer;display:inline-block;text-decoration:underline;text-underline-offset:2px}
.report-box{display:grid;gap:8px;max-width:420px;margin-top:8px}
.report-box select{font:inherit;padding:6px;border:1px solid var(--rule);border-radius:6px;background:var(--bg);color:var(--ink)}
.report .note{margin:0;font-size:13px}
.oda-banner{margin:0 0 10px;padding:10px 14px;border:1px solid var(--warm);border-radius:8px;color:var(--ink);background:var(--panel);font-size:14px}
.oda-banner[hidden],.report[hidden],.vote[hidden]{display:none!important}
"""


def site_css() -> str:
    return BASE_CSS + HOME_CSS + COMMUNITY_CSS


def versioned(path: str, content: str) -> str:
    """The address of an asset with a hash of its content (?v=<hash>): browsers keep the assets for hours, and a new
    page must not run with the old styles or scripts. The purge of the deployment skips these (scripts/deploy_manifest.py:
    a new content is a new address)."""
    return f"{path}?v={hashlib.sha256(content.encode()).hexdigest()[:10]}"


CSS_HREF = versioned("/assets/site.css", site_css())


# --- Pages ----------------------------------------------------------------------------------------------------
#
# Every page is the Host: the same header, #oda-main (its content), #oda-stage (the frame of the artifact, empty and
# hidden elsewhere, kept by host.js from page to page) and #oda-after (what comes after the frame), the same footer.
# host.js swaps #oda-main and #oda-after when the reader follows a link. Every address is absolute (/...): the site
# lives at the root of its domain, and a content moved to another address by host.js keeps its links.

MCP_URL = SITE_URL + "/mcp"
CONTRIBUTING_URL = REPO_URL + "/blob/main/CONTRIBUTING.md"
MARK = ('<svg width="26" height="26" viewBox="0 0 26 26" aria-hidden="true"><rect width="26" height="26" rx="7" fill="var(--fill)"/>'
        '<rect x="6" y="13" width="3.4" height="7" rx="1" fill="var(--on-fill)"/><rect x="11.3" y="9" width="3.4" height="11" rx="1" fill="var(--on-fill)"/>'
        '<rect x="16.6" y="5.5" width="3.4" height="14.5" rx="1" fill="var(--on-fill)"/></svg>')


def footer_text(lang: str) -> str:
    if lang == "fr":
        return ("Des tableaux de bord sur des données ouvertes, calculés dans votre navigateur par DuckDB-WASM. Chaque tableau"
                " de bord et chaque page de source indique sa licence et son attribution.")
    return ("Dashboards on open data, computed in your browser by DuckDB-WASM. Each dashboard and source page states its"
            " licence and attribution.")


def social_tags(*, title: str, description: str, path: str, lang: str, og_type: str = "website",
                image: tuple[str, int, int, str] = OG_IMAGE) -> str:
    """Favicons, theme colour, Open Graph and Twitter card of a page of the Host (absolute addresses, as the networks ask)."""
    src, width, height, alt = image
    locale = "fr_FR" if lang == "fr" else "en_US"
    return f"""<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="icon" href="/favicon.ico" sizes="16x16 32x32 48x48">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<meta name="theme-color" content="{THEME_COLOR}">
<meta property="og:site_name" content="{SITE_NAME}">
<meta property="og:type" content="{E(og_type)}">
<meta property="og:title" content="{E(title)}">
<meta property="og:description" content="{E(description)}">
<meta property="og:url" content="{SITE_URL}{E(path)}">
<meta property="og:locale" content="{locale}">
<meta property="og:image" content="{SITE_URL}{E(src)}">
<meta property="og:image:width" content="{width}">
<meta property="og:image:height" content="{height}">
<meta property="og:image:alt" content="{E(alt)}">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{E(title)}">
<meta name="twitter:description" content="{E(description)}">
<meta name="twitter:image" content="{SITE_URL}{E(src)}">
<meta name="twitter:image:alt" content="{E(alt)}">
"""


# --- Structured data (schema.org, JSON-LD) -----------------------------------------------------------------------
#
# In the <head> of each page, one <script type="application/ld+json"> with a @graph: the home page is a WebSite of
# Unytics (Organization); a source page is a Dataset (Google Dataset Search: name, description, licence, creator,
# distribution...); the page of an artifact is a CreativeWork based on the Datasets of its sources; both have a
# BreadcrumbList that follows the crumbs shown on the page. No SearchAction: the search of the site (Pagefind) has no
# address of its own. Every address is absolute, with the final slash of the canonical link and the sitemap.

ORG_ID = UNYTICS_URL + "/#organization"
WEBSITE_ID = SITE_URL + "/#website"
# The logo Unytics publishes on its own site (unytics.io: the image of its pages for social networks)
UNYTICS_LOGO = UNYTICS_URL + "/assets/unytics_social_image.png"
# The media type of each format of sources/*.yaml (encodingFormat of a DataDownload)
MEDIA_TYPES = {"csv": "text/csv", "tsv": "text/tab-separated-values", "json": "application/json",
               "parquet": "application/vnd.apache.parquet", "csv.gz": "application/gzip"}


def organization() -> dict:
    return {"@type": "Organization", "@id": ORG_ID, "name": "Unytics", "url": UNYTICS_URL,
            "logo": {"@type": "ImageObject", "url": UNYTICS_LOGO}}


def website() -> dict:
    return {"@type": "WebSite", "@id": WEBSITE_ID, "name": SITE_NAME, "url": SITE_URL + "/", "inLanguage": "en",
            "description": SITE_DESCRIPTION, "publisher": {"@id": ORG_ID}}


def breadcrumbs(*crumbs: tuple[str, str]) -> dict:
    """(name, path) from the top: the crumbs the page shows, then the page itself."""
    return {"@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": i, "name": name, "item": SITE_URL + path}
        for i, (name, path) in enumerate(crumbs, start=1)]}


def dataset(sid: str, s: dict) -> dict:
    """A source as a schema.org Dataset (https://developers.google.com/search/docs/appearance/structured-data/dataset):
    its own page here describes it; the files are the original of the publisher and, when there is one, the Parquet
    mirror of the site. Coverage only when sources/<id>.yaml states it."""
    url = f"{SITE_URL}/sources/{sid}/"
    publisher = {"@type": "Organization", "name": s["publisher"]}
    # The download of the publisher first, then the mirror (its address from MIRROR_BASE_URL)
    files = [{"@type": "DataDownload", "contentUrl": s["original_url"],
              "encodingFormat": MEDIA_TYPES.get(s["format"], s["format"])}]
    if s.get("mirror"):
        files.append({"@type": "DataDownload", "contentUrl": mirror_public_url(s),
                      "encodingFormat": MEDIA_TYPES["parquet"], "description": "Parquet mirror of Open Data Analytics"})
    data = {
        "@type": "Dataset", "@id": url + "#dataset", "name": s["title"], "description": s["description"], "url": url,
        # sameAs: the page of the dataset at its publisher (homepage of sources/<id>.yaml), the same dataset;
        # isBasedOn: the file of the publisher this copy is read from (original_url)
        "sameAs": s["homepage"], "isBasedOn": s["original_url"], "license": s["licence_url"], "creditText": s["attribution"],
        "isAccessibleForFree": True, "creator": publisher, "publisher": publisher,
        "keywords": s.get("tags", []), "distribution": files,
        "variableMeasured": [{"@type": "PropertyValue", "name": str(c["name"]), "description": str(c["description"])}
                             for c in s.get("columns", [])],
        "includedInDataCatalog": {"@type": "DataCatalog", "name": f"{SITE_NAME}: sources", "url": SITE_URL + "/sources/"},
    }
    if s.get("temporal_coverage"):
        data["temporalCoverage"] = str(s["temporal_coverage"])
    if s.get("spatial_coverage"):
        data["spatialCoverage"] = {"@type": "Place", "name": s["spatial_coverage"]}
    if not data["keywords"]:
        del data["keywords"]
    return data


def dashboard(aid: str, meta: dict, sources: dict[str, dict], src: Path = ARTIFACTS_DIR) -> dict:
    """An artifact as a schema.org CreativeWork, based on the Datasets of its sources."""
    url = f"{SITE_URL}/artifacts/{aid}/"
    data = {
        "@type": "CreativeWork", "@id": url + "#dashboard", "name": meta["title"], "description": meta["description"],
        "url": url, "inLanguage": meta.get("lang", "en"), "genre": "Dashboard",
        "image": f"{SITE_URL}/artifacts/{aid}/thumbnail.png", "thumbnailUrl": f"{SITE_URL}/artifacts/{aid}/thumbnail.png",
        "isAccessibleForFree": True, "publisher": {"@id": ORG_ID}, "isPartOf": {"@id": WEBSITE_ID},
        # References to the Datasets of the source pages (by @id), not Datasets of their own: a page holds one whole
        # Dataset per source, its own
        "isBasedOn": [{"@id": f"{SITE_URL}/sources/{sid}/#dataset", "name": sources[sid]["title"],
                       "url": f"{SITE_URL}/sources/{sid}/"} for sid in meta.get("sources", [])],
    }
    if meta.get("created"):
        data["dateCreated"] = str(meta["created"])
    modified = lastmod(f"artifacts/{aid}/", src, {aid: meta})
    if modified:
        data["dateModified"] = modified
    if meta.get("tags"):
        data["keywords"] = meta["tags"]
    return data


def structured_data(graph: list[dict]) -> str:
    """The JSON-LD of a page; "<" written as its JSON escape, so no text of the catalog can close the script element."""
    text = json.dumps({"@context": "https://schema.org", "@graph": graph}, ensure_ascii=False, separators=(",", ":"))
    text = text.replace("<", "\\u003c")
    return f'<script type="application/ld+json">{text}</script>\n'


def layout(title: str, body: str, *, csp: str, after: str = "", description: str = "", lang: str = "en",
           pagefind_body: bool = False, section: str = "", path: str = "/", og_title: str = "",
           og_type: str = "website", image: tuple[str, int, int, str] = OG_IMAGE, canonical: bool = True,
           graph: list[dict] | None = None) -> str:
    """A page of the Host. `path` is its address (with its final slash, as in the sitemap): canonical link and og:url.
    `graph`: its structured data (schema.org JSON-LD, see structured_data); `lang`: the language of its content (the
    header and the skip link, always in English, say so when the page is not)."""
    pf = " data-pagefind-body" if pagefind_body else ""
    desc = f'<meta name="description" content="{E(description)}">\n' if description else ""
    canon = f'<link rel="canonical" href="{SITE_URL}{E(path)}">\n' if canonical else ""
    ld = structured_data(graph) if graph else ""
    chrome = "" if lang == "en" else ' lang="en"'
    social = social_tags(title=og_title or title, description=description or SITE_DESCRIPTION, path=path, lang=lang,
                         og_type=og_type, image=image)
    def nav(href: str, label: str, key: str) -> str:
        current = ' aria-current="page"' if key and key == section else ""
        return f'<a href="{href}"{current}>{label}</a>'
    return f"""<!DOCTYPE html>
<html lang="{E(lang)}" data-theme="light">
<head>
<meta http-equiv="Content-Security-Policy" content="{csp}">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{E(title)}</title>
{desc}{canon}{social}{ld}{community_meta()}{ANALYTICS if os.environ.get("ODA_ANALYTICS") == "1" else ""}<script src="{THEME_SRC}"></script>
<script type="module" src="{HOST_SRC}"></script>
<link rel="stylesheet" href="{CSS_HREF}">
</head>
<body>
<a class="skip" href="#oda-main"{chrome}>Skip to content</a>
<header class="site"{chrome}><div class="wrap">
<a class="home" href="/">{MARK}<span>Open Data Analytics</span></a>
<nav aria-label="Site">{nav("/", "Dashboards", "home")}{nav("/sources/", "Sources", "sources")}{nav("/use-in-claude/", "Use in Claude", "claude")}{nav("/vision/", "Vision", "vision")}{nav(REPO_URL, "GitHub", "")}</nav>
{theme_button()}
</div></header>
<main id="oda-main" tabindex="-1"{pf}>
{body}
</main>
<div class="wrap" id="oda-stage" hidden></div>
<div class="wrap" id="oda-after"{pf}>
{after}
</div>
<footer class="site" id="oda-site-footer" lang="{E(lang)}"><div class="wrap">
<p>{footer_text(lang)}</p>
<p class="links"><a href="/vision/">Vision</a><a href="/how-it-works/">How it works</a><a href="/sources/">Sources and licences</a><a href="{CONTRIBUTING_URL}">Contribute</a><a href="{BI_URL}">BI Components</a></p>
<p class="oda-legal"><a href="{UNYTICS_URL}">© {dt.date.today().year} Unytics</a><a href="{BI_URL}">{'Fait avec BI Components' if lang == 'fr' else 'Made with BI Components'} {BI_COMPONENTS_VERSION}</a><a href="{REPO_URL}">GitHub</a></p>
</div></footer>
</body>
</html>
"""


# Topics of the gallery, from the tags of meta.yaml (English or French): the filters of the home page
TOPICS = {
    "Climate": {"climate", "co2", "climat"},
    "Energy": {"energy", "énergie", "electricity", "électricité", "renewables"},
    "Prices": {"prix", "prices", "price"},
    "Housing": {"logement", "housing", "real estate", "immobilier"},
    "Transport": {"transport", "sécurité routière", "road safety"},
    "Earth": {"earth", "earthquakes", "séismes"},
}
LANGS = {"en": "English", "fr": "Français"}


def topics_of(meta: dict) -> list[str]:
    tags = {str(t).lower() for t in meta.get("tags", [])}
    return [name for name, words in TOPICS.items() if tags & words] or ["Other"]


def short_source(title: str) -> str:
    return re.split(r"[,(]", title)[0].strip()


def source_links(meta: dict, sources: dict[str, dict]) -> str:
    seen, out = set(), []
    for sid in meta.get("sources", []):
        if sid not in sources:
            continue
        name = short_source(sources[sid]["title"])
        if name in seen:
            continue
        seen.add(name)
        out.append(f'<a class="src" href="/sources/{E(sid)}/" title="{E(sources[sid]["title"])}">{E(name)}</a>')
    return "".join(out)


def card(aid: str, meta: dict, sources: dict[str, dict]) -> str:
    href = f"/artifacts/{aid}/"
    # Always linked: the render step writes the thumbnail into _site even when the repository has none yet.
    img = f'<img src="/artifacts/{aid}/thumbnail.png" alt="" loading="lazy" width="600" height="375">'
    lang = E(meta.get("lang", ""))
    topics = topics_of(meta)
    badges = (f'<span class="badge lang" title="{E(LANGS.get(meta.get("lang", ""), ""))}">{lang.upper()}</span>'
              + "".join(f'<span class="badge">{E(t)}</span>' for t in topics))
    return f"""<article class="card" data-id="{E(aid)}" data-created="{E(str(meta.get('created', '')))}" data-sources="{E(' '.join(meta.get('sources', [])))}" data-lang="{lang}" data-topics="{E(' '.join(topics))}">
<a class="thumb" href="{href}" tabindex="-1" aria-hidden="true">{img}</a>
<div class="body">
<h3 lang="{lang}"><a href="{href}" hreflang="{lang}">{E(meta['title'])}</a></h3>
<p lang="{lang}">{E(meta['description'])}</p>
<div class="meta">{badges}{source_links(meta, sources)}{vote_button(aid, meta['title'])}</div>
</div>
</article>"""


# --- Community: votes, sorting, reports (host.js; only with the site key of Turnstile) ---------------------------


def community_meta() -> str:
    key = turnstile_site_key()
    return f'<meta name="oda-turnstile" content="{E(key)}">\n' if key else ""


def vote_button(aid: str, title: str) -> str:
    """A vote and its count, hidden until /api/counts answers (host.js)."""
    if not turnstile_site_key():
        return ""
    return (f'<button type="button" class="vote" data-oda-vote="{E(aid)}" aria-pressed="false" hidden '
            f'title="Vote for this dashboard" aria-label="Vote for {E(title)}">'
            '<svg width="14" height="14" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4l8 9h-5v7H9v-7H4z" fill="currentColor"/></svg>'
            '<span data-oda-votes>0</span></button>')


def sort_buttons() -> str:
    if not turnstile_site_key():
        return ""
    return ('<div class="sort" role="group" aria-label="Sort" data-oda-sorts hidden>'
            '<button type="button" class="fbtn" data-oda-sort="recent" aria-pressed="true">Recent</button>'
            '<button type="button" class="fbtn" data-oda-sort="popular" aria-pressed="false">Popular</button></div>')


def report_box(aid: str) -> str:
    """A discreet Report button: a reason, then the challenge, then the report (host.js)."""
    if not turnstile_site_key():
        return ""
    options = "".join(f'<option value="{k}">{E(v)}</option>' for k, v in REPORT_REASONS.items())
    return (f'<details class="report" data-oda-report="{E(aid)}" hidden lang="en"><summary>Report</summary>'
            '<div class="report-box"><label for="oda-report-reason">What is wrong with this dashboard?</label>'
            f'<select id="oda-report-reason">{options}</select>'
            '<button type="button" class="btn ghost" data-oda-report-send>Send the report</button>'
            '<p class="note">Reports are anonymous. A maintainer reviews them; a dashboard reported several times is '
            'taken off the gallery until then.</p><p class="note" data-oda-report-status aria-live="polite"></p></div></details>')


def community_note() -> str:
    if not turnstile_site_key():
        return ""
    return ('<p class="count community-note" data-oda-community-note hidden>The community ranks and flags: readers vote for '
            'the dashboards they find useful and report problems. Every publication still goes through the review of the gallery.</p>')


def community_vision() -> str:
    if not turnstile_site_key():
        return ""
    return ("<p>The community ranks and flags: readers <strong>vote</strong> for the dashboards they find useful and "
            "<strong>report</strong> the ones that look wrong. Publication itself still goes through <strong>the review of the gallery</strong>.</p>")


def hidden_banner(lang: str) -> str:
    if not turnstile_site_key():
        return ""
    text = ("Ce tableau de bord a été signalé par des lecteurs : il est retiré de la galerie en attendant la décision d'un mainteneur."
            if lang == "fr" else "Readers reported this dashboard: it is off the gallery until a maintainer reviews it.")
    return f'<p class="oda-banner" data-oda-hidden-banner hidden>{text}</p>'





def filters(artifacts: dict[str, dict]) -> str:
    """The topic and language buttons of the home page (host.js hides the cards that do not match)."""
    topics: dict[str, int] = {}
    langs: dict[str, int] = {}
    for m in artifacts.values():
        for t in topics_of(m):
            topics[t] = topics.get(t, 0) + 1
        langs[m.get("lang", "en")] = langs.get(m.get("lang", "en"), 0) + 1
    n = len(artifacts)

    def group(name: str, label: str, items: list[tuple[str, str, int]]) -> str:
        buttons = "".join(
            f'<button type="button" class="fbtn" data-oda-filter="{name}" data-value="{E(v)}" aria-pressed="{"true" if not v else "false"}">'
            f'<span>{E(text)}</span><span class="n">{c}</span></button>' for v, text, c in items)
        return f'<div class="fgroup" role="group" aria-labelledby="f-{name}"><span class="flabel" id="f-{name}">{label}</span>{buttons}</div>'
    order = [t for t in [*TOPICS, "Other"] if t in topics]
    return (group("topic", "Topic", [("", "All", n), *[(t, t, topics[t]) for t in order]])
            + group("lang", "Language", [("", "All", n), *[(k, LANGS.get(k, k), langs[k]) for k in sorted(langs)]]))


def copy_box() -> str:
    """The address of the connector and its Copy button (host.js, [data-oda-copy])."""
    return (f'<div class="copy"><label class="sr-only" for="oda-mcp-url">Address of the connector</label>'
            f'<input id="oda-mcp-url" readonly value="{MCP_URL}"><button type="button" class="btn" data-oda-copy="oda-mcp-url">Copy</button></div>')


# The icons of the copy button of a prompt (Lucide-like strokes): copy, then a check once copied
COPY_ICON = ('<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" '
             'stroke-linejoin="round" aria-hidden="true" focusable="false"><rect x="9" y="9" width="13" height="13" rx="2"/>'
             '<path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>')
DONE_ICON = ('<svg class="done" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" '
             'stroke-linejoin="round" aria-hidden="true" focusable="false"><path d="M20 6 9 17l-5-5"/></svg>')


def prompt_box(prompt: str) -> str:
    """An example prompt between decorative quotes, and a button that copies it without them (host.js,
    [data-oda-copy-prompt] copies the text of [data-oda-prompt])."""
    return (f'<div class="prompt"><p>&ldquo;<span data-oda-prompt>{E(prompt)}</span>&rdquo;</p>'
            f'<button type="button" class="copy-prompt" data-oda-copy-prompt aria-label="Copy the prompt" title="Copy the prompt">'
            f'{COPY_ICON}{DONE_ICON}<span class="tip" aria-hidden="true">Copied</span></button></div>')


def claude_steps() -> str:
    return f"""<ol class="steps">
<li><h3>Add the connector</h3><p>In Claude: Customize, Connectors, Add custom connector. No account or key.</p>
{copy_box()}</li>
<li><h3>Ask with the connector</h3>{prompt_box(GUIDE_PROMPTS[0]["prompt"])}<p>Claude computes on the raw data with DuckDB and can draw a live dashboard. {E(NAME_IT)}</p></li>
<li><h3>Promote it in the gallery</h3><p>Ask Claude to propose the dashboard: it opens a pull request, reviewed (usually within a day) before it is published here.</p></li>
</ol>
<p class="guide"><a href="/use-in-claude/">Step-by-step guide <span aria-hidden="true">&rarr;</span></a></p>"""


def hero_shot(artifacts: dict[str, dict]) -> str:
    """The window of the hero: the capture of a real dashboard (HERO_SHOT), light and dark, a link to it."""
    aid, width, height = HERO_SHOT
    meta = artifacts.get(aid)
    if not meta or not (STATIC_DIR / f"hero-light-{width}.webp").exists():
        return ""
    sizes = "(max-width: 860px) calc(100vw - 32px), 780px"

    def picture(theme: str, extra: str) -> str:
        srcset = f"/hero-{theme}-{width // 2}.webp {width // 2}w, /hero-{theme}-{width}.webp {width}w"
        return (f'<picture class="{theme}"><source type="image/webp" srcset="{srcset}" sizes="{sizes}">'
                f'<img src="/hero-{theme}.jpg" width="{width}" height="{height}" alt="{E(meta["title"])}. {E(meta["description"])}"'
                f' decoding="async"{extra}></picture>')
    # Light: the image of the first paint (fetchpriority); dark: loaded only when shown (lazy is ignored while hidden)
    return f"""<a class="shot" href="/artifacts/{aid}/" hreflang="{E(meta.get('lang', 'en'))}">
<span class="window"><span class="bar" aria-hidden="true"><i></i><i></i><i></i><span>opendata.unytics.io/artifacts/{aid}/</span></span>
{picture("light", ' fetchpriority="high"')}{picture("dark", ' loading="lazy"')}</span>
<span class="caption">Open this dashboard <span aria-hidden="true">&rarr;</span></span></a>"""


def hero(artifacts: dict[str, dict]) -> str:
    """The top of the home page, after the image for social networks (og-image.png): no technical detail here."""
    return f"""<section class="hero" aria-labelledby="hero-title"><div class="wrap">
<div class="pitch">
<p class="brand"><img src="/logo.svg" width="34" height="34" alt="">{SITE_NAME}</p>
<h1 id="hero-title">{HEADLINE_HTML}</h1>
<p class="lede">Explore public data with one connector in your Claude or ChatGPT. Propose your dashboard from Claude,
no repository needed: it is reviewed, then published for everyone.</p>
<div class="cta"><a class="btn" href="/use-in-claude/">Analyze open data from Claude</a><a class="btn ghost" href="/vision/">Our vision</a></div>
<p class="more"><a href="/how-it-works/">How it works</a></p>
</div>
{hero_shot(artifacts)}
</div></section>"""


def home_page(artifacts: dict[str, dict], sources: dict[str, dict], csp: str) -> str:
    order = sorted(artifacts, key=lambda a: (str(artifacts[a].get("created")), a), reverse=True)
    n, ns = len(artifacts), len(sources)
    names = sorted({short_source(s["title"]): sid for sid, s in reversed(list(sources.items()))}.items(), key=lambda x: x[0].lower())
    src_list = "".join(f'<a href="/sources/{E(sid)}/">{E(name)}</a>' for name, sid in names)
    body = f"""{hero(artifacts)}
<div class="wrap page">
<section class="finder" id="dashboards" aria-label="Dashboards">
<div class="search" id="search"></div>
<div class="catalog">
<div class="side">{filters(artifacts)}<div class="srcs"><span class="flabel">Sources</span>{src_list}<a href="/sources/">All sources and licences</a></div></div>
<div class="results"><div class="results-head"><p class="count" data-oda-count aria-live="polite">{n} dashboards</p>{sort_buttons()}</div>
<div class="rows" data-oda-cards>
{chr(10).join(card(a, artifacts[a], sources) for a in order)}
</div>
<p class="empty" data-oda-empty hidden>No dashboard for these filters.</p>{community_note()}</div>
</div>
</section>
<section class="block claude" id="claude" aria-labelledby="claude-title">
<h2 id="claude-title">Use it in Claude</h2>
<p class="lede">The gallery is also an MCP server. Claude can already answer many questions with web search; with
the connector it computes with DuckDB on the raw files of these {ns} sources (or any public file), draws a dashboard
that stays live and proposes it to the gallery.</p>
{claude_steps()}
</section>
</div>"""
    return layout(f"{HEADLINE} | {SITE_NAME}", body, csp=csp, section="home", og_title=HEADLINE,
                  description=SITE_DESCRIPTION, graph=[website(), organization()])


def sources_index(artifacts: dict[str, dict], sources: dict[str, dict], csp: str) -> str:
    rows = []
    for sid, s in sources.items():
        users = sum(1 for m in artifacts.values() if sid in m.get("sources", []))
        rows.append(f'<tr><td><a href="/sources/{E(sid)}/">{E(s["title"])}</a></td><td data-l="Publisher">{E(s["publisher"])}</td>'
                    f'<td data-l="Licence">{E(s["licence"])}</td><td data-l="Updated">{E(s["update_frequency"])}</td>'
                    f'<td data-l="Dashboards" class="num">{users}</td></tr>')
    body = f"""<div class="wrap page">
<h1>Sources</h1>
<p class="lede">The {len(sources)} open datasets the dashboards read, each with its publisher, licence and attribution.
Each source is a YAML file in <a href="{REPO_URL}/tree/main/sources">sources/</a>; large or browser-unreadable files
are mirrored as small Parquet files in <a href="{REPO_URL}/tree/main/data">data/</a>.</p>
<div class="scroll"><table class="stack"><thead><tr><th>Source</th><th>Publisher</th><th>Licence</th><th>Updated</th><th class="num">Dashboards</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></div>
</div>"""
    return layout("Sources: Open Data Analytics", body, csp=csp, section="sources", path="/sources/",
                  description=f"The {len(sources)} open datasets of the dashboards, each with its publisher, licence and attribution.")


# The path of the Vision page, as an ordered list (text that can be selected and searched, not a picture): four
# cards in a row joined by thin arrows, the last in the gold of the logo, and a dashed return to the first; one column
# on a phone. Each line says only what the connector and the gallery really do (save_artifact, the review, the build).
def _icon(paths: str) -> str:
    return (f'<svg class="ic" viewBox="0 0 24 24" width="22" height="22" aria-hidden="true" focusable="false" fill="none" '
            f'stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">{paths}</svg>')


FLOW_STEPS = [
    ("Analyze in your Claude", "Claude finds open data, queries it and draws a live dashboard.",
     '<path d="M4 4.5h16a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1h-8.5L7 20v-3.5H4a1 1 0 0 1-1-1v-10a1 1 0 0 1 1-1z"/>'
     '<path d="M8.5 13v-2.5M12 13V8.5M15.5 13v-4"/>'),
    ("Propose via the connector", "It checks the page and opens a pull request labelled <code>artifact</code>.",
     '<circle cx="6" cy="6" r="2.25"/><circle cx="6" cy="18" r="2.25"/><circle cx="18" cy="18" r="2.25"/>'
     '<path d="M6 8.25v7.5M18 15.75V9a3 3 0 0 0-3-3h-4.5"/><path d="M12.5 3.75 10.25 6l2.25 2.25"/>'),
    ("Reviewed", "An automated review checks it, usually within a day, then merges it or answers.",
     '<circle cx="9" cy="8" r="3.5"/><path d="M2.75 20a6.25 6.25 0 0 1 12.5 0"/><path d="m15.5 11 2 2 4-4"/>'),
    ("Published for everyone", "The site is rebuilt: the dashboard is online for all.",
     '<circle cx="12" cy="12" r="9"/><path d="M3 12h18"/><path d="M12 3a13.5 13.5 0 0 1 0 18 13.5 13.5 0 0 1 0-18z"/>'),
]
LOOP_ICON = _icon('<path d="M3.5 12a8.5 8.5 0 1 0 2.6-6.1L3.5 8.5"/><path d="M3.5 3.5v5h5"/>')
CYCLE = ('<div class="flow">\n<ol class="flow-steps">\n'
         + "\n".join(f'<li><span class="flow-head">{_icon(icon)}<span class="flow-n" aria-hidden="true">{i}</span></span>'
                     f'<span class="flow-t">{title}</span><span class="flow-d">{text}</span></li>'
                     for i, (title, text, icon) in enumerate(FLOW_STEPS, 1))
         + f'\n</ol>\n<p class="flow-loop">{LOOP_ICON}<span>Then anyone can open it, download it or reuse it from Claude.</span></p>\n</div>')


def vision(csp: str) -> str:
    """Why the gallery exists, and the real path from a conversation in Claude to a published dashboard."""
    body = f"""<div class="wrap page prose">
<h1>Vision</h1>
<p class="manifesto">Anyone should be able to analyze data with their own tools, and help keep their analyses alive for everyone.</p>
<p>We want anyone to take open data and run their own analyses on it with <strong>their own assistant</strong>, Claude or ChatGPT,
not with a tool picked for them. And when an analysis is worth keeping, it should not stay in one conversation: it should become <strong>a dashboard
everyone can open</strong>, here.</p>
<p>Governance is that of <strong>open source</strong>: each proposal is a pull request, <strong>reviewed</strong> before it is published.
But you <strong>never have to open a repository</strong>: everything goes through the connector, from your Claude.</p>
{community_vision()}
<h2>From your Claude to everyone</h2>
{CYCLE}
<ol>
<li><strong>Analyze.</strong> Add the connector <code>{MCP_URL}</code> in Claude (no account, no key). Ask a question and
name the connector (&ldquo;With Open Data Analytics, &hellip;&rdquo;): Claude searches the catalog or the web for a
dataset, computes on it and draws a live dashboard in the conversation.</li>
<li><strong>Propose.</strong> Ask Claude to publish it. The connector checks the dashboard against the rules of the
gallery and opens a pull request labelled <code>artifact</code>; Claude gives you its link. No GitHub account needed.</li>
<li><strong>Reviewed.</strong> An automated review checks the dashboard, usually within a day: security, rendering,
relevance and figures, data size. It merges a good proposal, or answers on the pull request with what to change. The
maintainer can still intervene.</li>
<li><strong>Published.</strong> Once merged, the site is rebuilt and the dashboard is online for everyone, ready to be
opened, downloaded or reused from Claude.</li>
</ol>
<p>The connector is a standard MCP server, so <strong>ChatGPT can use it too</strong> for the analysis. We have tested this path in
Claude only, and the live dashboard in the conversation is a Claude artifact: proposing a dashboard is, <strong>for now, a
path for Claude</strong>.</p>
<p class="cta"><a class="btn" href="/use-in-claude/">Analyze open data from Claude</a><a class="btn ghost" href="/how-it-works/">How it works</a></p>
</div>"""
    return layout("Vision: Open Data Analytics", body, csp=csp, path="/vision/", pagefind_body=True, section="vision",
                  description="Anyone should be able to analyze open data from their own Claude or ChatGPT, then propose a dashboard "
                              "through the connector, reviewed before it is published for everyone.")


def how_it_works(artifacts: dict[str, dict], sources: dict[str, dict], csp: str) -> str:
    """The technical side of the gallery, kept off the home page: computed in the browser, one HTML file per dashboard
    written with BI Components, the sandbox, the sources, and how a dashboard made in Claude reaches the gallery."""
    body = f"""<div class="wrap page prose">
<h1>How it works</h1>
<p class="lede">What happens when you open a dashboard of the gallery, and how a dashboard gets here.</p>
<h2>Computed in your browser</h2>
<p>Each dashboard reads public data straight from its publisher, or from a small Parquet mirror on this site when the
original file cannot be read by a browser. DuckDB-WASM, a database that runs in your browser, computes every figure:
no server computes anything, and live sources are read again at each visit.</p>
<h2>One HTML file per dashboard</h2>
<p>Each dashboard is written with <a href="{BI_URL}">BI Components</a>, web components for dashboards (charts, tables,
score cards, filters) described in HTML and SQL. Every page has a <em>Download the HTML</em> button: the file works
anywhere, opened from disk too. Change it, or start your own from it; the code of each one is on
<a href="{REPO_URL}/tree/main/artifacts">GitHub</a>.</p>
<h2>A sandbox for every dashboard</h2>
<p>On this site, a dashboard is shown in a sandboxed frame: no network, no access to the page around it. Its data is
loaded by the site, which answers only the queries that pass the safety checks of BI Components.</p>
<h2>Open sources, stated licences</h2>
<p>The {len(sources)} datasets of the {len(artifacts)} dashboards each state their publisher, licence and attribution:
see <a href="/sources/">Sources</a>.</p>
<h2>From Claude to the gallery</h2>
<p>Add the connector <code>{MCP_URL}</code> in Claude. Ask a question on open data, naming the connector: Claude
searches this catalog or the web for a dataset, queries it with DuckDB and draws a live dashboard in the conversation. When you ask it to
propose the dashboard to the gallery, it opens a pull request on <a href="{REPO_URL}/pulls">GitHub</a>, labelled
<code>artifact</code>. An automated review checks it, usually within a day (security, rendering, relevance and figures,
data size): it merges a good proposal, or answers on the pull request with what to change; the maintainer can still
intervene. Once merged, it is published here. You can also <a href="{CONTRIBUTING_URL}">add one by hand</a>.</p>
<p class="cta"><a class="btn" href="/use-in-claude/">Analyze open data from Claude</a><a class="btn ghost" href="/">See the dashboards</a></p>
</div>"""
    return layout("How it works: Open Data Analytics", body, csp=csp, path="/how-it-works/", pagefind_body=True,
                  description="How the dashboards of the gallery are computed in your browser, written with BI Components, "
                              "sandboxed, sourced, and how one made in Claude is proposed to the gallery.")


# --- The guide to the connector (/use-in-claude/) ----------------------------------------------------------------
#
# The official documentation is linked, never copied: its menus change faster than this page. The captures of Claude
# and GitHub are real ones, given by a maintainer in static/use-in-claude/ (USER_SHOTS); each is shown only when its
# file exists, so the page never shows an imitation of the interface of Claude. The capture of a dashboard is made by
# scripts/brand_assets.mjs (see README.md).

CLAUDE_CUSTOM_CONNECTORS = "https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp"
CLAUDE_CONNECTORS = "https://support.claude.com/en/articles/11176164-use-connectors-to-extend-claude-s-capabilities"
OPENAI_CUSTOM_MCP = "https://help.openai.com/en/articles/12584461-connecting-custom-mcp-servers-in-chatgpt"
ARTIFACT_PULLS = REPO_URL + "/pulls?q=is%3Apr+label%3Aartifact"
GUIDE_DIR = STATIC_DIR / "use-in-claude"
USER_SHOTS = {
    "add-connector": "The dialog to add a custom connector in Claude, with the name Open Data Analytics and its address.",
    "conversation": "A conversation in Claude with the connector: an answer with figures and a live dashboard.",
    "pull-request": "A pull request opened by the connector on GitHub, labelled artifact, with its checks.",
}
GUIDE_DASHBOARD = ("co2-emissions-world", 1440, 940)  # the capture of static/use-in-claude/dashboard-*.webp


def png_size(path: Path) -> tuple[int, int] | None:
    """Width and height of a PNG (its IHDR chunk), for an image without layout shift; None if not a PNG."""
    head = path.read_bytes()[:24]
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")


def user_shot(name: str, caption: str) -> str:
    """A capture given by a maintainer (static/use-in-claude/<name>.png), or nothing when the file is not there."""
    path = GUIDE_DIR / f"{name}.png"
    size = png_size(path) if path.exists() else None
    if not size:
        return ""
    return (f'<figure class="guide-shot"><a href="/use-in-claude/{name}.png"><img src="/use-in-claude/{name}.png" '
            f'width="{size[0]}" height="{size[1]}" alt="{E(USER_SHOTS[name])}" loading="lazy" decoding="async"></a>'
            f'<figcaption>{caption}</figcaption></figure>')


def guide_dashboard(artifacts: dict[str, dict]) -> str:
    """A real dashboard of the gallery, light and dark: what a dashboard written in Claude looks like."""
    aid, width, height = GUIDE_DASHBOARD
    meta = artifacts.get(aid)
    if not meta or not (GUIDE_DIR / f"dashboard-light-{width}.webp").exists():
        return ""
    sizes = "(max-width: 860px) calc(100vw - 32px), 760px"
    pictures = "".join(
        f'<img class="{theme}" src="/use-in-claude/dashboard-{theme}-{width // 2}.webp" '
        f'srcset="/use-in-claude/dashboard-{theme}-{width // 2}.webp {width // 2}w, /use-in-claude/dashboard-{theme}-{width}.webp {width}w" '
        f'sizes="{sizes}" width="{width}" height="{height}" alt="{E(meta["title"])}: score cards and a line chart." loading="lazy" decoding="async">'
        for theme in ("light", "dark"))
    return (f'<figure class="guide-shot dash"><a href="/artifacts/{aid}/" hreflang="{E(meta.get("lang", "en"))}">{pictures}</a>'
            f'<figcaption>A dashboard of the gallery, <a href="/artifacts/{aid}/">{E(meta["title"])}</a>: the same HTML '
            f'Claude writes as an artifact, reading the same tables.</figcaption></figure>')


# What the connector adds to web search, in one honest sentence (the guide and the home page)
CONNECTOR_VALUE = ("Claude can already answer many questions with web search; the connector adds what search cannot: "
                   "computations with DuckDB on the full files of the catalog (aggregates, filters and joins nobody has "
                   "published), live feeds read when you ask, a dashboard that stays live in a Claude artifact and "
                   "recomputes through the connector, and a way to propose it to this gallery.")
NAME_IT = "Name the connector in your request, or Claude may just search the web."
# The example prompts of the guide, in this order (the first one is also on the home page): a starter on a source of the
# catalog, two stories of the past weeks put in a longer perspective with an open dataset found on the web, then a tour
# of the catalog and of the dashboards built on it (search_sources lists them for each source). Each one is a dict:
# prompt, source (a source id of the catalog, or None), where (the words shown instead of a source), tools (what Claude
# should call), label (optional, shown above it). The starter was run with query on owid_co2 before being written here;
# no figure is quoted. They stop at the dashboard (people iterate on it first): proposing it is PROMOTE_PROMPT.
# Asking for "a dashboard" is enough: with the connector named, Claude writes a BI Components page.
GUIDE_PROMPTS = [
    {"label": "Start here", "source": "owid-co2", "tools": ("search_sources", "query", "bi_components_reference"),
     "prompt": "With Open Data Analytics, how have CO₂ emissions per person changed since 1990 in the ten countries that "
               "emit the most? Make a dashboard."},
    {"where": "An open dataset found on the web", "tools": ("search_sources", "query", "bi_components_reference"),
     "prompt": "Pick a story from the news of the past few weeks about energy, climate, prices or transport. Search the "
               "web for an open dataset from an official publisher that covers at least five years, analyse it with the "
               "Open Data Analytics connector, and make a dashboard that shows where this event sits in the long-run "
               "trend."},
    {"where": "An open dataset found on the web", "tools": ("search_sources", "query", "bi_components_reference"),
     "prompt": "Pick a sports story from the past few weeks: a competition, a record, a season. Search the web for an "
               "open dataset from an official body or a well-maintained open project covering several seasons, analyse "
               "it with the Open Data Analytics connector, and make a dashboard that puts the story in perspective. "
               "Compare teams or countries rather than individual athletes."},
    {"where": "The catalog and its dashboards", "tools": ("search_sources", "query", "bi_components_reference"),
     "prompt": "With Open Data Analytics, show me what datasets you have and the dashboards already built on them, pick "
               "the one you find most interesting and make a dashboard of its most surprising finding."},
]
PROMOTE_PROMPT = ("Check this dashboard against the Open Data Analytics gallery rules, tell me what you would change, "
                  "then propose it to the gallery.")


def guide_prompts(sources: dict[str, dict]) -> str:
    """The example prompts of the guide, each with its source (or where Claude finds one) and the tools it calls."""
    items = []
    for ask in GUIDE_PROMPTS:
        sid = ask.get("source")
        if sid is not None and sid not in sources:
            continue
        calls = ", ".join(f"<code>{t}</code>" for t in ask["tools"])
        where = (f'<a href="/sources/{sid}/">{E(short_source(sources[sid]["title"]))}</a>' if sid else E(ask["where"]))
        label = f'<span class="start">{E(ask["label"])}</span>' if ask.get("label") else ""
        items.append(f'<li>{label}{prompt_box(ask["prompt"])}<span class="src">{where} &middot; {calls}</span></li>')
    return '<ul class="asks" id="try">\n' + "\n".join(items) + "\n</ul>"


def use_in_claude(artifacts: dict[str, dict], sources: dict[str, dict], csp: str) -> str:
    """The guide: add the connector, ask, propose a dashboard; ChatGPT in one line; a short FAQ."""
    body = f"""<div class="wrap page prose guide-page">
<h1>Use it in Claude</h1>
<p class="lede">Add one connector to Claude, ask a question about public data, get figures and a live dashboard, then
propose it to this gallery. No account, no key, no GitHub.</p>
<p>{E(CONNECTOR_VALUE)}</p>
<p><strong>Try these</strong>, once the connector is added (<a href="#add">step 1</a>): a first question on a source
of the catalog, two stories of the past weeks put in perspective with an open dataset, and a tour of what the gallery
already has. {E(NAME_IT)}</p>
{guide_prompts(sources)}
<nav class="toc" aria-label="On this page"><a href="#add">1. Add the connector</a><a href="#ask">2. Ask about open data</a><a href="#promote">3. Promote it in the gallery</a><a href="#chatgpt">ChatGPT</a><a href="#faq">Questions</a></nav>

<h2 id="add">1. Add the connector</h2>
<p>In Claude on the web (claude.ai) or in the Claude desktop app:</p>
<ol class="howto">
<li>Open <strong>Customize</strong>, then <strong>Connectors</strong>.</li>
<li>Choose <strong>Add</strong>, then <strong>Add custom connector</strong>.</li>
<li>Paste the address of the connector:
{copy_box()}</li>
<li>Name it <strong>Open Data Analytics</strong> (the dashboards Claude writes call the connector by this name).
Keep <strong>No sign-in</strong>: there is no account and no key.</li>
<li>Choose <strong>Add</strong>.</li>
</ol>
{user_shot("add-connector", "Adding the connector in Claude.")}
<p><strong>Who can add it.</strong> Custom connectors work on every Claude plan; the Free plan allows one. On Team and
Enterprise plans, an owner of the organization (or, on Enterprise, a role allowed to manage connectors) adds it once in
the organization settings, then each member connects it from their own <strong>Connectors</strong> list.</p>
<p><strong>In a conversation.</strong> Open the <strong>+</strong> menu at the bottom left of the message box, then
<strong>Connectors</strong>, and check that <strong>Open Data Analytics</strong> is turned on.</p>
<p class="official">Menus change: the official guide is
<a href="{CLAUDE_CUSTOM_CONNECTORS}">Get started with custom connectors using remote MCP</a> (Claude Help Center), and
<a href="{CLAUDE_CONNECTORS}">Use connectors to extend Claude's capabilities</a> for turning connectors on and off.</p>

<h2 id="ask">2. Ask about open data</h2>
<p>Ask in plain words, and <strong>name the connector</strong>: &ldquo;With Open Data Analytics, &hellip;&rdquo;.
Without it, Claude may answer from a web search, which is fine for figures already published but does not compute
anything on the data. Ask for what only the data can give: a computation on the raw files of the
{len(sources)} <a href="/sources/">sources of the catalog</a> (a median by group, a comparison, a join of two
tables), the latest values of a live feed, a live dashboard, or a proposal to the gallery. The prompts at the
<a href="#try">top of this page</a> are examples.</p>
<p>For other topics, Claude looks for an open dataset on the web (a public CSV, Parquet or JSON file) and reads it
the same way, with <code>query</code>. <code>search_sources</code> also lists the gallery dashboards built on each
source: a starting point for your own.</p>
<p><strong>What Claude does</strong>, with the tools of the connector:</p>
<ul>
<li><code>search_sources</code> finds the datasets of the catalog, with their columns, licence and attribution;</li>
<li><code>query</code> runs one read-only DuckDB query on the server, on a table of the catalog or a public https file;</li>
<li><code>bi_components_reference</code> gives the rules to write a dashboard with BI Components;</li>
<li><code>run_queries</code> is called by the dashboard itself, not by Claude, to read the tables of the catalog.</li>
</ul>
<p><strong>What you get.</strong> An answer with figures read from the data, its source and licence named. Ask for a
<strong>dashboard</strong> and Claude writes an HTML page artifact whose charts query the catalog through
the connector each time it is opened. Only such a page can be proposed to the gallery: Claude's built-in data or
dashboard artifacts cannot. A live dashboard reads the tables of the catalog only; data found on the web can join the catalog
when you propose the dashboard.</p>
{user_shot("conversation", "A conversation with the connector in Claude.")}
{guide_dashboard(artifacts)}

<h2 id="promote">3. Promote it in the gallery</h2>
<p>Iterate on the dashboard in the conversation first (ask Claude to change a chart, a filter, a title), then
publish it:</p>
{prompt_box(PROMOTE_PROMPT)}
<p>Claude calls <code>save_artifact</code>, and:</p>
<ol class="howto">
<li>the connector checks the page against the rules of the gallery, and tells Claude what to fix if needed;</li>
<li>it opens a pull request on GitHub, labelled <code>artifact</code>, and Claude gives you its link;</li>
<li>the checks of the gallery (<code>ci</code>) render the dashboard in a browser, light and dark;</li>
<li>an automated review checks it, usually within a day: security, rendering, relevance and figures, data size. It merges a good proposal, or answers on the pull request with what to change; the maintainer can still intervene;</li>
<li>once merged, the site is rebuilt and the dashboard is online for everyone.</li>
</ol>
<p><strong>No GitHub account needed:</strong> the pull request is opened by the connector, with the gallery's own
access, not yours. Nothing is published before it is merged.</p>
<p><strong>What is public:</strong> the pull request, from the moment it is opened: the title, the description, the
HTML of the dashboard and its sources. Not your conversation, not your name. See the
<a href="{ARTIFACT_PULLS}">pull requests labelled artifact</a>. You can also <a href="{CONTRIBUTING_URL}">add a dashboard by hand</a>.</p>
{user_shot("pull-request", "A pull request opened by the connector.")}

<h2 id="chatgpt">ChatGPT</h2>
<p>The connector is a standard remote MCP server, so ChatGPT may use it where custom MCP servers are allowed
(<a href="{OPENAI_CUSTOM_MCP}">OpenAI's guide</a>). We have not tested it there, and live dashboards are Claude
artifacts.</p>

<h2 id="faq">Questions</h2>
<h3>What does the connector see?</h3>
<p>Only what Claude sends to its tools: the words of a search, read-only SQL queries and, when you propose a dashboard,
its page. Never your conversation, your files or your other connectors. It has no accounts and does not store your
queries.</p>
<h3>Where does my data go?</h3>
<p>Your conversation stays between you and Claude. The connector reads public data only: the tables of the catalog and
the public files Claude asks for (200 MB at most); it sends back at most 500 rows per query.</p>
<h3>What does it cost?</h3>
<p>The connector is free. Conversations count towards the usage of your Claude plan, as any other.</p>
<h3>Can it change anything?</h3>
<p>One tool writes: <code>save_artifact</code>, which only opens a pull request when you ask. Queries are read-only.</p>
<p class="cta"><a class="btn" href="/">See the dashboards</a><a class="btn ghost" href="/how-it-works/">How it works</a></p>
</div>"""
    return layout("Use it in Claude: Open Data Analytics", body, csp=csp, path="/use-in-claude/", pagefind_body=True,
                  section="claude",
                  description="Add the Open Data Analytics connector to Claude, ask about open data, get a live dashboard and "
                              "propose it to the gallery: step by step, with links to the official documentation.")


def source_page(sid: str, s: dict, artifacts: dict[str, dict], sources: dict[str, dict], csp: str) -> str:
    users = [a for a, m in artifacts.items() if sid in m.get("sources", [])]
    cards = "\n".join(card(a, artifacts[a], sources) for a in users)
    cols = "".join(f'<tr><td><code>{E(str(c["name"]))}</code></td><td data-l="Type">{E(str(c["type"]))}</td>'
                   f'<td data-l="">{E(str(c["description"]))}</td></tr>' for c in s.get("columns", []))
    mirror = ""
    if s.get("mirror"):
        mirror = (f'<dt>Mirror</dt><dd><a href="{E(mirror_public_url(s))}">{E(s["mirror"])}</a> '
                  f'(Parquet, refreshed {E(str(s.get("mirror_refreshed", "")))})</dd>')
    covered = [str(s[k]).replace("/..", " onwards") for k in ("temporal_coverage", "spatial_coverage") if s.get(k)]
    coverage = f"<dt>Coverage</dt><dd>{E(', '.join(covered))}</dd>\n" if covered else ""
    sql = (f"<h2>How the mirror is made</h2><pre><code>{E(s['mirror_sql'].strip())}</code></pre>"
           if s.get("mirror_sql") else "")
    notes = f"<h2>Notes</h2><p>{E(s['notes'])}</p>" if s.get("notes") else ""
    body = f"""<div class="wrap page">
<p class="oda-crumbs" data-pagefind-ignore><a href="/sources/">Sources</a></p>
<h1 data-pagefind-meta="title">{E(s['title'])}</h1>
<span hidden data-pagefind-filter="type:Source"></span>
<p class="lede">{E(s['description'])}</p>
<dl class="facts">
<dt>Publisher</dt><dd>{E(s['publisher'])}</dd>
<dt>Licence</dt><dd><a href="{E(s['licence_url'])}">{E(s['licence'])}</a></dd>
<dt>Attribution</dt><dd>{E(s['attribution'])}</dd>
<dt>Dataset page</dt><dd><a href="{E(s['homepage'])}">{E(s['homepage'])}</a></dd>
<dt>Original file</dt><dd><a href="{E(s['original_url'])}">{E(s['original_url'])}</a> ({E(s['format'])}{', ' + E(s['size']) if s.get('size') else ''})</dd>
<dt>Updated</dt><dd>{E(s['update_frequency'])}</dd>
{coverage}{mirror}
</dl>
<section class="block" data-pagefind-ignore><h2>Dashboards using this source</h2>
<div class="grid">{cards or '<p>None yet.</p>'}</div></section>
<h2>Key columns</h2>
<div class="scroll"><table class="stack cols"><thead><tr><th>Column</th><th>Type</th><th>Description</th></tr></thead><tbody>{cols}</tbody></table></div>
{sql}{notes}
</div>"""
    graph = [dataset(sid, s), breadcrumbs(("Sources", "/sources/"), (s["title"], f"/sources/{sid}/"))]
    return layout(f"{s['title']}: Open Data Analytics", body, csp=csp, description=s["description"][:300],
                  pagefind_body=True, section="sources", path=f"/sources/{sid}/", graph=graph)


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
        "by": "Par" if fr else "By",
        "sources": "Sources",
        "download": "Télécharger le HTML" if fr else "Download the HTML",
        "code": "Code de la page" if fr else "Page source",
        "text": "Version texte" if fr else "Text version",
        "reuse": "Réutiliser" if fr else "Reuse",
        "reuse_text": ("Un seul fichier HTML, qui lit les données publiques depuis votre navigateur : ouvrez-le n'importe où, ou"
                       " modifiez-le." if fr else "One HTML file that reads the public data from your browser: open it anywhere, or edit it."),
        "claude": "Faire un tableau de ce genre dans Claude" if fr else "Build one like it in Claude",
        "noscript": ("Ce tableau de bord a besoin de JavaScript : lisez son texte ci-dessous, ou téléchargez son HTML."
                     if fr else "This dashboard needs JavaScript: read its text below, or download its HTML."),
    }


def figures_placeholder(meta: dict, sources: dict[str, dict], fragment: str) -> str:
    """Where scripts/render.mjs writes the key figures of the artifact (scripts/key_figures.mjs), read from its frame
    once rendered without error; they replace the text version (between <!--oda-text--> and <!--/oda-text-->). The
    comment tells it the language of the page and, for each source, the date of its data when the build knows it:
    the refresh of the mirror the fragment reads (none for an original file, read live)."""
    info = {"lang": meta.get("lang", "en"), "sources": [
        {"title": sources[sid]["title"],
         "mirror_refreshed": (str(sources[sid]["mirror_refreshed"]) if sources[sid].get("mirror")
                              and mirror_url_from_artifact(sid) in fragment and sources[sid].get("mirror_refreshed") else None)}
        for sid in meta.get("sources", [])]}
    return "<!--oda-figures " + json.dumps(info, ensure_ascii=False).replace("--", "-\\u002d") + "-->"


def credit(meta: dict, t: dict) -> str:
    """The credit its author chose (meta.yaml author: name, url), checked by validate.py: a link marked as given by
    a contributor (ugc, nofollow), or the name alone."""
    author = meta.get("author") if isinstance(meta.get("author"), dict) else None
    if not author or not author.get("name"):
        return ""
    name = E(author["name"])
    if author.get("url"):
        name = f'<a href="{E(author["url"])}" rel="ugc nofollow noopener">{name}</a>'
    return f'\n<p class="oda-credit">{t["by"]} {name}</p>'


def artifact_page(aid: str, meta: dict, sources: dict[str, dict], csp: str, src: Path = ARTIFACTS_DIR) -> str:
    """The page of an artifact: the Host shows the fragment in its frame (#oda-stage); around it, what a page of its
    own must say (title, description, sources with their licences and attributions) and the text of the fragment."""
    lang = meta.get("lang", "en")
    t = labels(lang)
    fragment = (src / aid / "dashboard.html").read_text(encoding="utf-8")
    items = "".join(
        f'<li><a href="/sources/{E(sid)}/" data-pagefind-filter="source">{E(sources[sid]["title"])}</a>: '
        f'{E(sources[sid]["attribution"])} (<a href="{E(sources[sid]["licence_url"])}">{E(sources[sid]["licence"])}</a>)</li>'
        for sid in meta.get("sources", []))
    body = f"""<div class="wrap"><div class="oda-bar">
<div class="oda-crumbs"><a href="/" data-pagefind-ignore>{t['gallery']}</a><span aria-hidden="true" data-pagefind-ignore>/</span><h1>{E(meta['title'])}</h1></div>
<div class="oda-actions" data-pagefind-ignore>{vote_button(aid, meta['title'])}<a class="btn ghost" href="/artifacts/{E(aid)}/{E(aid)}.html" download="{E(aid)}.html" data-oda-download>{t['download']}</a></div>
</div>
{hidden_banner(lang)}
<div data-oda-artifact="{E(aid)}" data-lang="{E(lang)}" data-title="{E(meta['title'])}" hidden data-pagefind-filter="type:Dashboard" data-pagefind-meta="image:/artifacts/{E(aid)}/thumbnail.png"></div>
<noscript><p>{t['noscript']}</p></noscript></div>"""
    # A <section>, not a <footer>: Pagefind skips <footer> elements, and this is the text of the page
    after = f"""{figures_placeholder(meta, sources, fragment)}
<section class="oda-footer" lang="{E(lang)}">
<div><h2>{t['about']}</h2>
<p>{E(meta['description'])}</p>{credit(meta, t)}
<h2>{t['sources']}</h2>
<ul>{items}</ul></div>
<div class="reuse"><h2>{t['reuse']}</h2>
<p>{t['reuse_text']}</p>
<p class="oda-actions"><a class="btn ghost" href="/artifacts/{E(aid)}/{E(aid)}.html" download="{E(aid)}.html">{t['download']}</a><a class="btn ghost" href="{REPO_URL}/tree/main/artifacts/{E(aid)}">{t['code']}</a></p>
<p><a href="/use-in-claude/">{t['claude']}</a></p>{report_box(aid)}</div>
<!--oda-text--><details><summary>{t['text']}</summary><div class="oda-text">
{fragment_text(fragment)}
</div></details><!--/oda-text-->
</section>"""
    graph = [dashboard(aid, meta, sources, src), organization(),
             breadcrumbs((t["gallery"], "/"), (meta["title"], f"/artifacts/{aid}/"))]
    return layout(f"{meta['title']}: Open Data Analytics", body, csp=csp, after=after, description=meta["description"],
                  lang=lang, pagefind_body=True, section="home", path=f"/artifacts/{aid}/", og_title=meta["title"],
                  og_type="article", image=(f"/artifacts/{aid}/thumbnail.png", 600, 375, meta["title"]), graph=graph)


def download_page(aid: str, meta: dict, sources: dict[str, dict], src: Path = ARTIFACTS_DIR) -> str:
    """The artifact as a whole page of its own, to download: bi-components.js (deferred) and the fragment, whose mirrors
    are read from the site (absolute addresses: the file works anywhere, opened from disk too), then the
    attributions the licences ask for."""
    lang = meta.get("lang", "en")
    t = labels(lang)
    fragment = (src / aid / "dashboard.html").read_text(encoding="utf-8")
    fragment = fragment.replace('"../../data/', f'"{MIRROR_BASE_URL}/')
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
        "sources": [{"id": sid, **plain(s), "mirror_url": mirror_public_url(s)}
                    for sid, s in sources.items()],
    }, ensure_ascii=False, indent=1)


def first_sentence(text: str) -> str:
    """The first sentence of a description, on one line (the whole text when it has only one)."""
    text = " ".join(str(text).split())
    match = re.match(r"(.+?[.!?])\s+[A-ZÀ-Ý]", text)
    return match.group(1) if match else text


def llms_txt(artifacts: dict[str, dict], sources: dict[str, dict]) -> str:
    """/llms.txt (https://llmstxt.org): what the site is, its connector, and every dashboard and source of the build,
    in Markdown. Not an HTML page: it is not in the sitemap."""
    order = sorted(artifacts, key=lambda a: (str(artifacts[a].get("created")), a), reverse=True)
    dashboards = "\n".join(f"- [{m['title']}]({SITE_URL}/artifacts/{a}/): {first_sentence(m['description'])}"
                           f" ({LANGS.get(m.get('lang', 'en'), m.get('lang', 'en'))})"
                           for a, m in ((a, artifacts[a]) for a in order))
    catalog = "\n".join(f"- [{s['title']}]({SITE_URL}/sources/{sid}/): {s['publisher']}. Licence: {s['licence']}"
                        f" ({s['licence_url']})" for sid, s in sources.items())
    return f"""# {SITE_NAME}

> A public gallery of live dashboards on open data ({SITE_URL}), and an MCP server ({MCP_URL})
> that lets an assistant search a curated catalog of open datasets, query them with DuckDB and propose a dashboard to
> the gallery. Every dashboard and source states its publisher, licence and attribution. Published by Unytics
> ({UNYTICS_URL}).

The dashboards are computed in the reader's browser from the open data files (or small Parquet mirrors of them). Each
proposal is a pull request on {REPO_URL}, checked by an automated review (usually within a day) before it is merged and published.

## Connector (MCP)

- [MCP server]({MCP_URL}): remote MCP server, no account and no key; its tools: search_sources, query,
  bi_components_reference, run_queries, save_artifact
- [Use in Claude]({SITE_URL}/use-in-claude/): step-by-step guide: add the connector, ask about open data, propose a dashboard
- What it adds to web search: computations with DuckDB on the full files of the catalog, live feeds read when asked,
  a dashboard that stays live in a Claude artifact, and proposals to the gallery. Name the connector in a request
  ("With Open Data Analytics, ..."), or an assistant may just search the web

## About

- [Vision]({SITE_URL}/vision/): why the gallery exists, and the path from a conversation to a published dashboard
- [How it works]({SITE_URL}/how-it-works/): computed in the browser, one HTML file per dashboard, the sandbox, the sources

## Dashboards

{dashboards}

## Sources

{catalog}

## Optional

- [catalog.json]({SITE_URL}/catalog.json): every dashboard and source of this list, as JSON
- [Sitemap]({SITE_URL}/sitemap.xml): every page of the site
- [Repository]({REPO_URL}): the dashboards, the sources, the build of the site and the MCP server (MIT licence)
"""


def host_js() -> str:
    return (ROOT / "scripts" / "host.js").read_text(encoding="utf-8").replace("__BI_COMPONENTS_HOST__", BI_COMPONENTS_HOST)


THEME_SRC = versioned("/assets/theme.js", THEME_JS)
HOST_SRC = versioned("/assets/host.js", host_js())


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
    for f in sorted(STATIC_DIR.iterdir()):
        if f.is_dir():  # static/use-in-claude/: the captures of the guide
            shutil.copytree(f, out / f.name, dirs_exist_ok=True)
        else:
            shutil.copyfile(f, out / f.name)
    write(out / "assets" / "site.css", site_css())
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
    write(out / "how-it-works" / "index.html", how_it_works(artifacts, sources, csp))
    write(out / "vision" / "index.html", vision(csp))
    write(out / "use-in-claude" / "index.html", use_in_claude(artifacts, sources, csp))
    write(out / "404.html", layout("Not found: Open Data Analytics",
                                   '<h1>Not found</h1><p class="lede">This page does not exist. '
                                   'Back to the <a href="/">gallery</a>.</p>', csp=csp, canonical=False))
    write(out / "catalog.json", catalog_json(artifacts, sources))
    write(out / "llms.txt", llms_txt(artifacts, sources))
    write(out / "sitemap.xml", sitemap_xml(out, src, artifacts))  # last: from the pages written above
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
