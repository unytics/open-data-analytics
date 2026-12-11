"""The tools of the connector "Open Data Analytics", run locally from a checkout of main, for the skill weekly-analysis
(SKILL.md next to this folder). The same code as the MCP server (mcp/oda_mcp), imported, never copied:

    python oda_local.py reference                 # what bi_components_reference answers (rules of a page, tags, tables)
    python oda_local.py search "<words>"          # what search_sources answers
    python oda_local.py query "<one DuckDB statement>"   # what query answers (catalog tables, public https files)
    python oda_local.py build spec.json           # what save_artifact writes, into the checkout, without GitHub

`build` runs `_save` of mcp/oda_mcp/server.py, the body of save_artifact, with every check it makes (gallery.source_problems,
the id and the new sources (check_source, CORS and size of the original: needs-mirror), check_artifact of
scripts/validate.py, validate_dashboard of BI Components on the queries of the page), with a local stand-in for
GitHub and for the database: the files are written into the checkout instead of a pull request, and nothing is
recorded anywhere else. It prints the branch (`artifact/<id>-<sha7 of the files>`, as save_artifact names it), the
files, the commit message, the title, labels and body of the pull request, as JSON. A refused page exits 1 with what
to fix (the same message save_artifact gives).

spec.json:
    {"title": "...", "description": "...", "html_file": "page.html" (the whole page, as for save_artifact),
     "sources": ["catalog-id", ...], "new_sources": [{"id": ..., the whole YAML of sources/<id>.yaml}],
     "tags": ["..."], "artifact_id": "new-id" (optional),
     "notes": {"topic": "...", "why_now": "...", "question": "...",
               "key_figures": [{"figure": "...", "value": "...", "source": "...", "check": "..."}],
               "choices": ["..."], "caveats": ["..."]}}

Settings: --base <git ref> (default origin/main) is what "already in the gallery" is checked against.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]   # .claude/skills/weekly-analysis/scripts/ -> the checkout
sys.path.insert(0, str(ROOT / "mcp"))

from oda_mcp import server  # noqa: E402
from oda_mcp.config import Settings  # noqa: E402
from oda_mcp.engine import Engine, Refused  # noqa: E402
from oda_mcp.fetch import Fetcher, FetchError  # noqa: E402
from oda_mcp.repo import Repository  # noqa: E402
from oda_mcp.texts import describe_source, reference  # noqa: E402

SAVE_FOOTER = "\nOpened by `save_artifact`"


class LocalWriter:
    """The one read save_artifact makes on GitHub (is the id already in the gallery?), answered by git."""

    def __init__(self, base: str) -> None:
        self.base = base

    def read_file(self, path: str, ref: str) -> str | None:
        done = subprocess.run(["git", "-C", str(ROOT), "show", f"{self.base}:{path}"], capture_output=True, text=True)
        return done.stdout if done.returncode == 0 else None


class LocalStore:
    """Keeps the version save_artifact prepares, instead of the database and the pull request."""

    last_error = None

    def __init__(self) -> None:
        self.content: dict | None = None

    def save_version(self, artifact_id: str, content: dict, **_: object) -> tuple[str, int]:
        self.content = content
        return artifact_id, 1

    def promote(self, artifact_id: str, n: int) -> dict:
        return {"html_url": None, "number": None}


def tools(settings: Settings) -> tuple[Repository, Fetcher, Engine]:
    repo = Repository()
    fetcher = Fetcher(settings.cache_dir, max_bytes=settings.max_download_bytes, timeout=settings.download_timeout_s,
                      ttl=settings.cache_ttl_s, max_cache_bytes=settings.max_cache_bytes)
    return repo, fetcher, Engine(settings, repo, fetcher)


def pr_body(saved_body: str, notes: dict) -> str:
    """The notes of the analysis first (topic, question, key figures and their sources, choices, caveats), then the
    body save_artifact writes (page, language, sources and licences, files, mirror), without its last paragraph."""
    figures = notes.get("key_figures") or []
    lines = ["## Weekly analysis", "",
             f"**Topic**: {notes.get('topic', '')}", "",
             f"**Why this week**: {notes.get('why_now', '')}", "",
             f"**Question**: {notes.get('question', '')}", "",
             "**Key figures**:", "",
             *(f"{i}. {f.get('figure', '')}: **{f.get('value', '')}** (source: {f.get('source', '')})"
               + (f"; cross-check: {f['check']}" if f.get("check") else "") for i, f in enumerate(figures, 1)), "",
             "**Choices**:", "", *(f"- {c}" for c in notes.get("choices") or []), "",
             "**Caveats**:", "", *(f"- {c}" for c in notes.get("caveats") or []), "",
             "## Dashboard", ""]
    body = saved_body.split(SAVE_FOOTER)[0].rstrip()
    return "\n".join(lines) + "\n" + body + (
        "\n\nOpened without human review by the scheduled skill `.claude/skills/weekly-analysis/SKILL.md`, with the same "
        "files and checks as `save_artifact`. An independent automated review (`.claude/skills/review-dashboard-prs/`) "
        "decides to merge it, ask for changes or decline it; the maintainer can still intervene.\n")


def build(args: argparse.Namespace, settings: Settings) -> int:
    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    html = Path(spec["html_file"]).read_text(encoding="utf-8")
    repo, fetcher, engine = tools(settings)
    store = LocalStore()
    try:
        out = server._save(settings, repo, LocalWriter(args.base), store, fetcher, engine,  # type: ignore[arg-type]
                           title=spec.get("title", ""), description=spec.get("description", ""), html=html,
                           sources=spec.get("sources") or [], new_sources=spec.get("new_sources") or [],
                           artifact_id=spec.get("artifact_id"), tags=spec.get("tags") or [])
    except ValueError as error:
        print(f"Refused, as save_artifact would refuse it. Fix this and build again:\n{error}", file=sys.stderr)
        return 1
    result = out["structured_content"]
    if result["update"]:
        print(f"artifacts/{result['artifact_id']}/ is already in the gallery: this skill only adds new dashboards.", file=sys.stderr)
        return 1
    content = store.content or {}
    for path, text in content["files"].items():
        target = ROOT / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    message = content["commit_message"].replace("Opened by save_artifact of the MCP server.",
                                                "Opened by the skill weekly-analysis (same files as save_artifact).")
    print(json.dumps({
        "artifact_id": result["artifact_id"], "branch": content["branch"], "files": sorted(content["files"]),
        "needs_mirror": result["needs_mirror"], "gallery_url": result["gallery_url"], "commit_message": message,
        "pr_title": content["pr_title"], "labels": content["labels"],
        "pr_body": pr_body(content["pr_body"], spec.get("notes") or {}),
    }, ensure_ascii=False, indent=2, default=str))
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cache", default=str(Path(tempfile.gettempdir()) / "oda-weekly-cache"))
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("reference")
    s = sub.add_parser("search")
    s.add_argument("text", nargs="?", default="")
    q = sub.add_parser("query")
    q.add_argument("sql")
    b = sub.add_parser("build")
    b.add_argument("spec")
    b.add_argument("--base", default="origin/main")
    args = ap.parse_args(argv)
    settings = Settings(cache_dir=Path(args.cache))

    if args.command == "build":
        return build(args, settings)
    repo, _, engine = tools(settings)
    if args.command == "reference":
        print(reference(repo, engine.capabilities()))
    elif args.command == "search":
        found = [describe_source(repo, sid, source, settings.site_origin) for sid, source in repo.search(args.text)]
        print(json.dumps(found, ensure_ascii=False, indent=2, default=str))
    else:
        try:
            print(json.dumps(engine.query(args.sql), ensure_ascii=False, indent=2, default=str))
        except (Refused, FetchError) as error:
            print(f"query refused: {error}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
