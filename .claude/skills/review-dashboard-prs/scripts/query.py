"""Recompute figures of a dashboard with DuckDB, for the skill review-dashboard-prs (SKILL.md next to this folder).

Local (default): the tables of the page as the page declares them, then its <source-view>s, then your SQL.

    python3 -I query.py --worktree <checkout of the pull request> --artifact <id> --list
    python3 -I query.py --worktree <checkout> --artifact <id> "select ... from <table or view of the page>"

Each <source-table name url format> of artifacts/<id>/dashboard.html becomes a table: a mirror (../../data/x.parquet)
is read from the checkout, an original https file is downloaded once with curl (https only, at most --max-mb) into
--cache. They are loaded into memory, then DuckDB is locked (no file, no network, no configuration change) before the
<source-view>s of the page and your SQL run: neither can read anything else. The SQL of the page is untrusted text; it
only ever runs inside this locked DuckDB.

Remote: one statement through the `query` tool of the public MCP server (catalog tables by table name, or
read_csv_auto('https://...') on a public file), 500 rows at most:

    python3 -I query.py --remote "select count(*) from owid_co2"
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

MCP_URL = "https://opendata.unytics.io/mcp"
READERS = {
    "parquet": "read_parquet('{p}')",
    "csv": "read_csv_auto('{p}')",
    "csv.gz": "read_csv_auto('{p}')",
    "tsv": "read_csv_auto('{p}', delim = '\t')",
    "json": "read_json_auto('{p}')",
}


class Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.tables: list[dict] = []
        self.views: list[tuple[str, str]] = []
        self._view: str | None = None
        self._sql: list[str] = []

    def handle_starttag(self, tag, attrs):
        values = {k: v or "" for k, v in attrs}
        if tag == "source-table":
            self.tables.append(values)
        elif tag == "source-view":
            self._view, self._sql = values.get("name", ""), []

    def handle_endtag(self, tag):
        if tag == "source-view" and self._view is not None:
            self.views.append((self._view, "".join(self._sql)))
            self._view = None

    def handle_data(self, data):
        if self._view is not None:
            self._sql.append(data)


def ident(name: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        raise SystemExit(f"not a plain table name: {name!r}")
    return f'"{name}"'


def download(url: str, cache: Path, max_mb: float) -> Path:
    cache.mkdir(parents=True, exist_ok=True)
    dest = cache / hashlib.sha256(url.encode()).hexdigest()[:16]
    if not dest.exists():
        tmp = dest.with_suffix(".part")
        cmd = ["curl", "-sSfL", "--proto", "=https", "--proto-redir", "=https", "--max-redirs", "5", "--max-time",
               "300", "--max-filesize", str(int(max_mb * 1e6)), "-A", "open-data-analytics-review/1.0", "-o", str(tmp),
               url]
        out = subprocess.run(cmd, capture_output=True, text=True)
        if out.returncode != 0:
            tmp.unlink(missing_ok=True)
            raise SystemExit(f"download failed ({out.returncode}, over {max_mb} MB if 63): {url}: {out.stderr.strip()}")
        tmp.rename(dest)
    return dest


def local(args) -> int:
    import duckdb

    folder = args.worktree / "artifacts" / args.artifact
    page = Page()
    page.feed((folder / "dashboard.html").read_text(encoding="utf-8"))
    con = duckdb.connect()
    con.execute("set memory_limit = '2GB'")
    for t in page.tables:
        name, url, fmt = t.get("name", ""), t.get("url", ""), t.get("format", "")
        if url.startswith("../../data/"):
            path = (args.worktree / url.removeprefix("../../")).resolve()
            if not path.is_relative_to((args.worktree / "data").resolve()):
                raise SystemExit(f"mirror outside data/: {url}")
        elif url.startswith("https://"):
            path = download(url, args.cache, args.max_mb)
        else:
            raise SystemExit(f"<source-table {name}>: url is neither a mirror nor https: {url}")
        reader = READERS.get(fmt)
        if not reader:
            raise SystemExit(f"<source-table {name}>: unknown format {fmt!r}")
        con.execute(f"create table {ident(name)} as select * from " + reader.format(p=str(path).replace("'", "''")))
    # From here on DuckDB reads nothing else: the SQL of the page and the queries run on the tables above only
    con.execute("set enable_external_access = false")
    con.execute("set lock_configuration = true")
    for name, sql in page.views:
        con.execute(f"create view {ident(name)} as {sql}")
    if args.list or not args.sql:
        for name, kind in [(t.get("name"), "table") for t in page.tables] + [(v, "view") for v, _ in page.views]:
            cols = con.execute(f"describe {ident(name)}").fetchall()
            n = con.execute(f"select count(*) from {ident(name)}").fetchone()[0]
            print(f"{kind} {name}: {n} rows; " + ", ".join(f"{c[0]} {c[1]}" for c in cols))
        if not args.sql:
            return 0
    cur = con.execute(args.sql)
    cols = [d[0] for d in cur.description]
    rows = cur.fetchmany(args.rows + 1)
    print_rows(cols, rows[: args.rows], truncated=len(rows) > args.rows)
    return 0


def print_rows(cols: list[str], rows: list, truncated: bool = False) -> None:
    cells = [[str(c) for c in cols]] + [["" if v is None else str(v) for v in r] for r in rows]
    widths = [min(40, max(len(r[i]) for r in cells)) for i in range(len(cols))]
    for k, r in enumerate(cells):
        print(" | ".join(v[:40].ljust(w) for v, w in zip(r, widths)))
        if k == 0:
            print("-+-".join("-" * w for w in widths))
    print(f"{len(rows)} row(s)" + (" (truncated)" if truncated else ""))


def remote(args) -> int:
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                       "params": {"name": "query", "arguments": {"sql": args.sql}}})
    out = subprocess.run(["curl", "-sS", "--max-time", "90", "-X", "POST", MCP_URL, "-H", "Content-Type: application/json",
                          "-H", "Accept: application/json, text/event-stream", "-H", "MCP-Protocol-Version: 2025-06-18",
                          "--data-binary", "@-"], input=body, capture_output=True, text=True)
    if out.returncode != 0:
        raise SystemExit(f"MCP query failed: {out.stderr.strip()}")
    text = out.stdout
    if text.lstrip().startswith("event:") or "\ndata:" in text:
        text = next(line[5:] for line in text.splitlines() if line.startswith("data:"))
    answer = json.loads(text)
    result = answer.get("result") or {}
    data = result.get("structuredContent")
    if result.get("isError") or not data:
        print(json.dumps(answer.get("error") or result.get("content"), ensure_ascii=False)[:2000])
        return 1
    print_rows(data["columns"], data["rows"][: args.rows], truncated=data.get("truncated", False))
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sql", nargs="?")
    ap.add_argument("--worktree", type=Path)
    ap.add_argument("--artifact")
    ap.add_argument("--cache", type=Path, default=Path.home() / ".cache" / "oda-review")
    ap.add_argument("--max-mb", type=float, default=200.0, help="largest original downloaded (MB)")
    ap.add_argument("--rows", type=int, default=50)
    ap.add_argument("--list", action="store_true", help="the tables and views of the page, with columns and rows")
    ap.add_argument("--remote", action="store_true", help="through the query tool of the public MCP server")
    args = ap.parse_args(argv)
    if args.remote:
        if not args.sql:
            ap.error("--remote needs the SQL")
        return remote(args)
    if not (args.worktree and args.artifact):
        ap.error("--worktree and --artifact are needed (or --remote)")
    return local(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
