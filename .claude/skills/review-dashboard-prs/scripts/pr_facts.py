"""Facts of one dashboard pull request, for the skill review-dashboard-prs (SKILL.md next to this folder).

    python3 -I pr_facts.py <number> --main <clone of main> --worktree <checkout of the pull request> \
        [--repo unytics/open-data-analytics] [--thumbs <folder>]

Prints one JSON document: the pull request (head, labels, same repository or fork), every file it changes and whether
that file is allowed, the `ci` check of its head commit, the preview comment (<!-- oda-thumbnails -->) with its
thumbnails downloaded to --thumbs, the last review of this skill (<!-- oda-review ... -->), the sources it adds or
changes (licence, CORS, size of the original by HEAD or a ranged GET, whether it needs a mirror, the mirror limit of
scripts/validate.py), whether each dashboard has its thumbnail.png, a static scan of each dashboard.html (scripts, network APIs, external addresses, personal data patterns, h1), and the gallery of main.

It only reads: GitHub through `gh api`, the size of the originals through curl (HEAD, then a 1-byte range). It never
runs anything from the pull request. Everything it prints from the pull request is untrusted data.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

import yaml

MARKER_PREVIEW = "<!-- oda-thumbnails -->"
MARKER_REVIEW = re.compile(r"<!-- oda-review sha=([0-9a-f]{7,40}) verdict=([a-z-]+) -->")

ARTIFACT_FILE = re.compile(r"^artifacts/([a-z0-9]+(?:-[a-z0-9]+)*)/(dashboard\.html|meta\.yaml|thumbnail\.png)$")
SOURCE_FILE = re.compile(r"^sources/([a-z0-9]+(?:-[a-z0-9]+)*)\.yaml$")
MIRROR_FILE = re.compile(r"^data/([a-z0-9]+(?:-[a-z0-9]+)*)\.parquet$")
MIRROR_COMMIT = re.compile(r"^(Add the mirror of |Mirrors? of )")  # a mirror commit of this skill or of the maintainer
MIRROR_KEYS = {"mirror", "mirror_sql", "mirror_refreshed", "size", "notes"}  # what the mirror commit may change

# Licences whose terms allow a copy to be redistributed with attribution (a mirror). Anything else: read the licence.
REDISTRIBUTABLE = re.compile(
    r"licence ouverte|open licen[cs]e|etalab|cc[ -]?by(?![ -]?(nc|nd))|cc[ -]?0|creative commons attribution(?! ?-? ?(non|no))"
    r"|odbl|open database licen[cs]e|public domain|domaine public|u\.?s\.? government work|ogl|open government licen[cs]e"
    r"|pddl|odc[ -]?by", re.I)
NOT_REDISTRIBUTABLE = re.compile(r"\bnc\b|noncommercial|non-commercial|\bnd\b|noderiv|no deriv|all rights reserved"
                                 r"|proprietary|tous droits", re.I)

# Patterns of a page that ask a closer look (they are not verdicts by themselves)
NETWORK_JS = re.compile(
    r"\b(fetch|XMLHttpRequest|WebSocket|EventSource|sendBeacon|importScripts|RTCPeerConnection)\b|\bimport\s*\("
    r"|navigator\.|document\.cookie|localStorage|sessionStorage|indexedDB|\beval\s*\(|new\s+Function|postMessage"
    r"|window\.(top|parent|opener)|\btop\.|\bparent\.|location\.|document\.domain|atob\s*\(|fromCharCode"
    r"|\\x[0-9a-fA-F]{2}|\\u00[0-9a-fA-F]{2}|base64", re.I)
RISKY_TAGS = {"iframe", "frame", "object", "embed", "form", "input", "img", "picture", "video", "audio", "track",
              "link", "meta", "base", "svg", "image", "use", "portal", "applet"}
URL_ATTRS = {"src", "href", "srcset", "action", "formaction", "data", "poster", "background", "xlink:href", "ping",
             "url", "manifest", "codebase", "cite", "longdesc"}
URL = re.compile(r"(?:https?:)?//[^\s\"'<>)\]]+", re.I)
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
PHONE = re.compile(r"(?<!\d)(?:\+33\s?|0)[1-9](?:[ .-]?\d{2}){4}(?!\d)")
STREET = re.compile(r"\b\d{1,4}(?:\s?(?:bis|ter))?,?\s+(?:rue|avenue|av\.|boulevard|bd|chemin|impasse|allée|allee"
                    r"|place|quai|route|street|st\.|road|lane)\b", re.I)
PERSONAL_COLUMNS = re.compile(
    r"\b(nom|prenom|prénom|nom_naissance|adresse|address|street|email|e_mail|mail|telephone|téléphone|phone|mobile"
    r"|first_?name|last_?name|surname|full_?name|birth\w*|date_naissance|naissance|nir|ssn|iban|plate|immatriculation"
    r"|id_parcelle|parcelle|cadastre|latitude|longitude|lat|lon|lng)\b", re.I)


def gh(path: str) -> object:
    out = subprocess.run(["gh", "api", "-H", "Accept: application/vnd.github+json", path],
                         capture_output=True, text=True)
    if out.returncode != 0:
        raise SystemExit(f"gh api {path} failed: {out.stderr.strip()[:300]}")
    return json.loads(out.stdout or "null")


def curl_headers(url: str, *extra: str) -> list[dict[str, str]]:
    """Headers of each response of curl (redirects included), https only."""
    cmd = ["curl", "-sS", "-L", "--proto", "=https", "--proto-redir", "=https", "--max-redirs", "5",
           "--max-time", "45", "-o", "/dev/null", "-D", "-", "-A", "open-data-analytics-review/1.0", *extra, url]
    out = subprocess.run(cmd, capture_output=True, text=True)
    blocks, current = [], {}
    for line in out.stdout.splitlines():
        if line.upper().startswith("HTTP/"):
            current = {":status": line.split()[1] if len(line.split()) > 1 else ""}
            blocks.append(current)
        elif ":" in line:
            k, v = line.split(":", 1)
            current[k.strip().lower()] = v.strip()
    if out.returncode != 0 and not blocks:
        blocks.append({":error": out.stderr.strip()[:200]})
    return blocks


def size_of(url: str) -> dict:
    """Size of a file without downloading it: Content-Length of a HEAD, else the total of a 1-byte range."""
    result: dict = {"bytes": None, "method": None, "cors": None, "status": None}
    head = curl_headers(url, "-I", "-H", "Origin: https://opendata.unytics.io")
    last = head[-1] if head else {}
    result["status"] = last.get(":status") or last.get(":error")
    result["cors"] = last.get("access-control-allow-origin")
    if last.get(":status") == "200" and (last.get("content-length") or "").isdigit() \
            and "gzip" not in last.get("content-encoding", ""):
        result.update(bytes=int(last["content-length"]), method="HEAD Content-Length")
        return result
    ranged = curl_headers(url, "-r", "0-0", "-H", "Origin: https://opendata.unytics.io")
    last = ranged[-1] if ranged else {}
    result["cors"] = result["cors"] or last.get("access-control-allow-origin")
    m = re.search(r"/(\d+)$", last.get("content-range", ""))
    if m:
        result.update(bytes=int(m[1]), method="GET Range 0-0, Content-Range", status=last.get(":status"))
    elif last.get(":status") == "200" and (last.get("content-length") or "").isdigit():
        result.update(bytes=int(last["content-length"]), method="GET Content-Length (no range support)")
    else:
        result["method"] = "unknown: no Content-Length nor Content-Range (download with a cap to measure it)"
    return result


class Scan(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.scripts: list[str] = []
        self.styles: list[str] = []
        self.handlers: list[str] = []
        self.risky: list[str] = []
        self.urls: list[dict] = []
        self.h1: list[str] = []
        self.source_tables: list[dict] = []
        self.views: list[str] = []
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        values = {k: v or "" for k, v in attrs}
        if tag in RISKY_TAGS:
            self.risky.append(f"<{tag}> line {self.getpos()[0]}")
        for k, v in values.items():
            if k.startswith("on"):
                self.handlers.append(f"<{tag} {k}> line {self.getpos()[0]}: {v[:160]}")
            if k in URL_ATTRS or k == "style" or URL.search(v):
                for u in URL.findall(v):
                    self.urls.append({"url": u, "tag": tag, "attr": k, "line": self.getpos()[0]})
        if tag == "source-table":
            self.source_tables.append({k: values.get(k) for k in ("name", "url", "format")})
        if tag in ("script", "style", "h1", "source-view"):
            self._text = []
        self.stack.append(tag)

    def handle_endtag(self, tag):
        text = "".join(self._text)
        if tag == "script":
            self.scripts.append(text)
        elif tag == "style":
            self.styles.append(text)
        elif tag == "h1":
            self.h1.append(" ".join(text.split()))
        elif tag == "source-view":
            self.views.append(text)
        if tag in self.stack:
            while self.stack and self.stack.pop() != tag:
                pass

    def handle_data(self, data):
        self._text.append(data)


def scan_html(html: str, declared_urls: set[str]) -> dict:
    page = Scan()
    page.feed(html)
    page.close()
    code = "\n".join(page.scripts) + "\n" + "\n".join(h for h in page.handlers)
    css_urls = [u for s in page.styles for u in URL.findall(s)] + re.findall(r"@import[^;]+", "\n".join(page.styles))
    external = [u for u in page.urls if u["url"] not in declared_urls]
    sql = "\n".join(page.views)
    text = re.sub(r"<[^>]+>", " ", html)
    return {
        "bytes": len(html.encode("utf-8")),
        "h1": page.h1,
        "inline_scripts": len(page.scripts),
        "inline_script_bytes": sum(len(s) for s in page.scripts),
        "event_handlers": page.handlers,
        "network_or_escape_patterns": sorted({m.group(0) for m in NETWORK_JS.finditer(code)}),
        "risky_tags": page.risky,
        "external_urls_in_attributes": external,  # <a href> to the publisher is fine; src/srcset/style url() is not
        "external_urls_in_css": css_urls,
        "urls_in_scripts": sorted(set(URL.findall("\n".join(page.scripts)))),
        "source_tables": page.source_tables,
        "source_views": len(page.views),
        "personal_data_patterns": {
            "emails": sorted(set(EMAIL.findall(text)))[:20],
            "phones": sorted(set(PHONE.findall(text)))[:20],
            "street_addresses": sorted(set(m.group(0) for m in STREET.finditer(text)))[:20],
            "personal_columns_in_sql_or_attrs": sorted({m.group(0).lower() for m in PERSONAL_COLUMNS.finditer(
                sql + " " + " ".join(re.findall(r'(?:measure|by|columns|sort-by|label|value)="([^"]*)"', html)))}),
        },
    }


def classify(path: str, status: str, in_main: bool, mirror_paths: set[str]) -> str:
    if status == "removed":
        return "outside: removes a file"
    if status == "renamed":
        return "outside: renames a file"
    if ARTIFACT_FILE.match(path):
        return "artifact" if not in_main else "artifact (changes an existing dashboard)"
    if SOURCE_FILE.match(path):
        return "new source" if not in_main else "existing source changed"
    if MIRROR_FILE.match(path):
        return "mirror (mirror commit)" if path in mirror_paths else "outside: data/ not written by this skill"
    return "outside"


def licence_verdict(source: dict) -> str:
    text = f"{source.get('licence', '')} {source.get('licence_url', '')}"
    if NOT_REDISTRIBUTABLE.search(text):
        return "no: restrictive terms (NC, ND, all rights reserved...)"
    if REDISTRIBUTABLE.search(text):
        return "likely yes (an open licence by name): confirm on licence_url and the publisher page"
    return "unknown: read licence_url and the publisher page before any mirror"


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("number", type=int)
    ap.add_argument("--repo", default="unytics/open-data-analytics")
    ap.add_argument("--main", type=Path, required=True, help="a clone of main (the base of the review)")
    ap.add_argument("--worktree", type=Path, required=True, help="a checkout of the head of the pull request")
    ap.add_argument("--thumbs", type=Path, help="folder where the thumbnails of the preview comment are downloaded")
    args = ap.parse_args(argv)
    repo, n = args.repo, args.number

    # The limit of a mirror: MAX_MIRROR_BYTES of scripts/validate.py of main, the one source of truth
    sys.path.insert(0, str((args.main / "scripts").resolve()))
    import validate  # noqa: E402
    mirror_limit = validate.MAX_MIRROR_BYTES

    pr = gh(f"repos/{repo}/pulls/{n}")
    labels = [label["name"] for label in pr["labels"]]
    head_sha = pr["head"]["sha"]
    files = gh(f"repos/{repo}/pulls/{n}/files?per_page=100")
    commits = gh(f"repos/{repo}/pulls/{n}/commits?per_page=100")

    # data/ files are allowed only from mirror commits (this skill, or the maintainer)
    mirror_paths: set[str] = set()
    other_data: set[str] = set()
    for c in commits:
        if len(c.get("parents") or []) > 1:
            continue  # a merge of main into the branch: its files are main's, and the diff of the PR excludes them
        detail = gh(f"repos/{repo}/commits/{c['sha']}")
        for f in detail.get("files") or []:
            if f["filename"].startswith("data/"):
                (mirror_paths if MIRROR_COMMIT.match(c["commit"]["message"]) else other_data).add(f["filename"])
    mirror_paths -= other_data

    changed = []
    for f in files:
        path = f["filename"]
        in_main = (args.main / path).exists()
        changed.append({"path": path, "status": f["status"], "additions": f["additions"],
                        "deletions": f["deletions"], "kind": classify(path, f["status"], in_main, mirror_paths)})
    outside = [c for c in changed if c["kind"].startswith("outside")]

    # The check ci of the head commit
    runs = gh(f"repos/{repo}/commits/{head_sha}/check-runs?check_name=ci&per_page=20").get("check_runs") or []
    ci = None
    if runs:
        r = max(runs, key=lambda r: r.get("started_at") or "")
        ci = {"status": r["status"], "conclusion": r["conclusion"], "url": r["html_url"],
              "started_at": r.get("started_at"), "completed_at": r.get("completed_at")}

    # Comments: the preview of ci.yml, and the last review of this skill
    comments = gh(f"repos/{repo}/issues/{n}/comments?per_page=100")
    preview = None
    reviews = []
    for c in comments:
        body = c.get("body") or ""
        if body.startswith(MARKER_PREVIEW) and c["user"]["login"] == "github-actions[bot]":
            commit = re.search(r"commit ([0-9a-f]{7})\b", body)
            blocks = re.split(r"\n\*\*`", body)
            per_id = {}
            for block in blocks[1:]:
                aid = block.split("`", 1)[0]
                img = re.search(r'<img src="(https://raw\.githubusercontent\.com/[^"]+\.png)"', block)
                per_id[aid] = {"thumbnail_url": img[1] if img else None,
                               "waiting_for_mirror": "Waiting for the mirror" in block,
                               "not_rendered_from_original": "could not be read by the browser" in block,
                               "render_failed": "the render failed" in block}
            preview = {"comment_url": c["html_url"], "updated_at": c["updated_at"],
                       "commit": commit[1] if commit else None,
                       "is_for_head": bool(commit and head_sha.startswith(commit[1])), "artifacts": per_id}
        m = MARKER_REVIEW.search(body)
        if m:
            reviews.append({"sha": m[1], "verdict": m[2], "url": c["html_url"], "created_at": c["created_at"]})

    if preview and args.thumbs:
        args.thumbs.mkdir(parents=True, exist_ok=True)
        for aid, p in preview["artifacts"].items():
            if p["thumbnail_url"]:
                dest = args.thumbs / f"pr-{n}-{aid}.png"
                ok = subprocess.run(["curl", "-sSfL", "--proto", "=https", "--max-time", "60", "--max-filesize",
                                     "5000000", "-o", str(dest), p["thumbnail_url"]], capture_output=True).returncode == 0
                is_png = ok and dest.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
                p["local"] = str(dest) if is_png else None

    # Sources added or changed, from the checkout of the pull request
    main_sources = {p.stem for p in (args.main / "sources").glob("*.yaml")}
    sources = {}
    for c in changed:
        m = SOURCE_FILE.match(c["path"])
        if not m or c["status"] == "removed":
            continue
        sid = m[1]
        src = yaml.safe_load((args.worktree / c["path"]).read_text(encoding="utf-8")) or {}
        info = {k: src.get(k) for k in ("title", "publisher", "homepage", "original_url", "format", "cors", "size",
                                        "licence", "licence_url", "attribution", "mirror")}
        info["new"] = sid not in main_sources
        if not info["new"]:
            before = yaml.safe_load((args.main / c["path"]).read_text(encoding="utf-8")) or {}
            info["keys_changed"] = sorted(k for k in set(src) | set(before) if src.get(k) != before.get(k))
            info["only_mirror_keys_changed"] = set(info["keys_changed"]) <= MIRROR_KEYS
        info["mirror_in_branch"] = (args.worktree / "data" / f"{sid}.parquet").exists()
        # As validate.py (no CORS, csv.gz), or too heavy for a page (save_artifact then labels the PR needs-mirror)
        info["needs_mirror"] = not src.get("mirror") and (src.get("cors") is not True or src.get("format") == "csv.gz"
                                                          or "needs-mirror" in labels)
        if info["mirror_in_branch"]:
            info["mirror_bytes"] = (args.worktree / "data" / f"{sid}.parquet").stat().st_size
            info["mirror_within_limit"] = info["mirror_bytes"] <= mirror_limit
        info["licence_allows_mirror"] = licence_verdict(src)
        if isinstance(src.get("original_url"), str) and src["original_url"].startswith("https://"):
            info["original"] = size_of(src["original_url"])
            b = info["original"]["bytes"]
            info["original"]["mb"] = round(b / 1e6, 2) if b is not None else None
        sources[sid] = info

    # The dashboards of the pull request
    all_sources = {p.stem: yaml.safe_load(p.read_text(encoding="utf-8")) or {}
                   for p in (args.worktree / "sources").glob("*.yaml")}
    artifacts = {}
    for aid in sorted({m[1] for c in changed if (m := ARTIFACT_FILE.match(c["path"]))}):
        folder = args.worktree / "artifacts" / aid
        if not (folder / "meta.yaml").exists():
            artifacts[aid] = {"removed": True}
            continue
        meta = yaml.safe_load((folder / "meta.yaml").read_text(encoding="utf-8")) or {}
        declared = set()
        for sid in meta.get("sources") or []:
            s = all_sources.get(sid) or {}
            declared |= {s.get("original_url"), f"../../data/{sid}.parquet"}
        html = (folder / "dashboard.html").read_text(encoding="utf-8") if (folder / "dashboard.html").exists() else ""
        artifacts[aid] = {
            "update_of_existing": (args.main / "artifacts" / aid).exists(),
            "has_thumbnail": (folder / "thumbnail.png").exists(),
            "title": meta.get("title"), "title_chars": len(meta.get("title") or ""),
            "description": meta.get("description"), "lang": meta.get("lang"), "sources": meta.get("sources"),
            "tags": meta.get("tags"), "future_url": f"https://opendata.unytics.io/artifacts/{aid}/",
            "scan": scan_html(html, {u for u in declared if u}),
        }

    # A source alone (add_source): the open dashboard pull requests that add the same source, reviewed with it
    source_only = not artifacts and bool(sources)
    included_in = []
    if source_only:
        for other in gh(f"repos/{repo}/pulls?state=open&per_page=100"):
            if other["number"] == n or not any(label["name"] == "artifact" for label in other["labels"]):
                continue
            paths = {f["filename"] for f in gh(f"repos/{repo}/pulls/{other['number']}/files?per_page=100")}
            if any(p.startswith("artifacts/") for p in paths) and any(f"sources/{sid}.yaml" in paths for sid in sources):
                included_in.append(other["number"])

    gallery = []
    for meta_path in sorted((args.main / "artifacts").glob("*/meta.yaml")):
        meta = yaml.safe_load(meta_path.read_text(encoding="utf-8")) or {}
        gallery.append({"id": meta.get("id"), "title": meta.get("title"), "lang": meta.get("lang"),
                        "sources": meta.get("sources"), "tags": meta.get("tags")})

    facts = {
        "number": n, "url": pr["html_url"], "state": pr["state"], "draft": pr.get("draft"),
        "title_untrusted": pr["title"], "author": pr["user"]["login"], "created_at": pr["created_at"],
        "labels": labels,
        "head": {"ref": pr["head"]["ref"], "sha": head_sha, "repo": (pr["head"].get("repo") or {}).get("full_name"),
                 "same_repo": (pr["head"].get("repo") or {}).get("full_name") == repo},
        "base": pr["base"]["ref"], "mergeable": pr.get("mergeable"), "mergeable_state": pr.get("mergeable_state"),
        "files": changed, "files_truncated": len(files) >= 100, "outside_scope": outside,
        "ci": ci, "preview": preview, "previous_reviews": reviews,
        "already_reviewed_at_head": any(head_sha.startswith(r["sha"]) for r in reviews),
        "sources": sources, "artifacts": artifacts, "gallery": gallery, "mirror_limit_bytes": mirror_limit,
        "source_only": source_only, "included_in": sorted(included_in),
    }
    json.dump(facts, sys.stdout, ensure_ascii=False, indent=1, default=str)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
