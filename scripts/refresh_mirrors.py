"""Rebuild the Parquet mirrors of data/ from the original files of the catalog (run by hand: no workflow
commits data, to keep the Git history small; mirrors will move to an object storage bucket later).

For each source with a `mirror`, download `original_url`, run `mirror_sql` on it with DuckDB ({input} is the
downloaded file) and write data/<source-id>.parquet. The file is only replaced, and `mirror_refreshed` only
bumped, when the rows changed: a run on unchanged data leaves the repository untouched.

    python scripts/refresh_mirrors.py                 # every mirrored source
    python scripts/refresh_mirrors.py owid-co2        # some of them
    python scripts/refresh_mirrors.py --cache .cache  # keep the downloads, reuse them on the next run
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import shutil
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import duckdb

sys.path.insert(0, str(Path(__file__).resolve().parent))
from catalog import DATA_DIR, ROOT, SOURCES_DIR, load_sources  # noqa: E402

MAX_MIRROR_BYTES = 5_000_000


def download(url: str, dest: Path, attempts: int = 4) -> None:
    for attempt in range(1, attempts + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "open-data-analytics-mirror/1.0"})
            with urllib.request.urlopen(req, timeout=300) as r, open(dest, "wb") as f:
                shutil.copyfileobj(r, f)
            return
        except Exception as e:  # network errors: retry with a pause
            if attempt == attempts:
                raise RuntimeError(f"download failed after {attempts} attempts: {url}: {e}") from e
            print(f"  retry {attempt} after error: {e}", flush=True)
            time.sleep(10 * attempt)


def same_rows(con: duckdb.DuckDBPyConnection, a: Path, b: Path) -> bool:
    try:
        cols_a = con.execute(f"describe select * from '{a}'").fetchall()
        cols_b = con.execute(f"describe select * from '{b}'").fetchall()
        if cols_a != cols_b:
            return False
        diff = con.execute(
            f"select (select count(*) from (select * from '{a}' except all select * from '{b}'))"
            f" + (select count(*) from (select * from '{b}' except all select * from '{a}'))"
        ).fetchone()[0]
        return diff == 0
    except duckdb.Error:
        return False


def set_refreshed(source_id: str, day: str) -> None:
    """Bump mirror_refreshed in the YAML file, keeping the rest of the file (comments, order) as written."""
    path = SOURCES_DIR / f"{source_id}.yaml"
    text = path.read_text(encoding="utf-8")
    if re.search(r"^mirror_refreshed:.*$", text, flags=re.M):
        text = re.sub(r"^mirror_refreshed:.*$", f"mirror_refreshed: {day}", text, flags=re.M)
    else:
        text = text.rstrip("\n") + f"\nmirror_refreshed: {day}\n"
    path.write_text(text, encoding="utf-8")


def refresh(source_id: str, source: dict, cache: Path | None) -> bool:
    """Rebuild one mirror. Returns True when data/<id>.parquet changed."""
    url = source["original_url"]
    name = url.rstrip("/").split("/")[-1].split("?")[0] or "download"
    # keep the extensions DuckDB reads (.csv.gz is decompressed on the fly)
    workdir = cache / source_id if cache else Path(tempfile.mkdtemp(prefix=f"mirror-{source_id}-"))
    workdir.mkdir(parents=True, exist_ok=True)
    raw = workdir / name
    if not (cache and raw.exists()):
        print(f"  downloading {url}", flush=True)
        download(url, raw)
    print(f"  {raw.stat().st_size / 1e6:.1f} MB downloaded", flush=True)

    out = DATA_DIR / f"{source_id}.parquet"
    tmp = workdir / f"{source_id}.new.parquet"
    con = duckdb.connect()
    con.execute("set threads = 1")  # deterministic row order and row groups
    sql = source["mirror_sql"].replace("{input}", str(raw).replace("'", "''"))
    con.execute(f"copy ({sql}) to '{tmp}' (format parquet, compression zstd)")
    rows = con.execute(f"select count(*) from '{tmp}'").fetchone()[0]
    size = tmp.stat().st_size
    print(f"  {rows} rows, {size / 1e6:.2f} MB", flush=True)
    if rows == 0:
        raise RuntimeError(f"{source_id}: the mirror query returned no rows")
    if size > MAX_MIRROR_BYTES:
        raise RuntimeError(f"{source_id}: mirror is {size / 1e6:.1f} MB, over {MAX_MIRROR_BYTES / 1e6:.0f} MB:"
                           " aggregate or filter more in mirror_sql")
    if out.exists() and same_rows(con, out, tmp):
        print("  unchanged", flush=True)
        changed = False
    else:
        DATA_DIR.mkdir(exist_ok=True)
        shutil.copyfile(tmp, out)
        set_refreshed(source_id, dt.date.today().isoformat())
        print(f"  written {out.relative_to(ROOT)}", flush=True)
        changed = True
    con.close()
    if not cache:
        shutil.rmtree(workdir, ignore_errors=True)
    return changed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("ids", nargs="*", help="source ids (default: every source with a mirror)")
    parser.add_argument("--cache", type=Path, help="folder where downloads are kept and reused")
    args = parser.parse_args()

    sources = load_sources()
    ids = args.ids or [i for i, s in sources.items() if s.get("mirror")]
    failed, changed = [], []
    for source_id in ids:
        source = sources.get(source_id)
        if not source or not source.get("mirror"):
            print(f"{source_id}: no such source with a mirror", file=sys.stderr)
            failed.append(source_id)
            continue
        print(f"{source_id}", flush=True)
        try:
            if refresh(source_id, source, args.cache):
                changed.append(source_id)
        except Exception as e:
            print(f"  FAILED: {e}", file=sys.stderr, flush=True)
            failed.append(source_id)
    print(f"\nchanged: {', '.join(changed) or 'none'}")
    if failed:
        print(f"failed: {', '.join(failed)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
