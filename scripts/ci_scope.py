"""What the CI of a pull request has to check, from the files it changes (ci.yml).

    python scripts/ci_scope.py <base>                  # the files changed since <base> (git diff <base> HEAD)
    python scripts/ci_scope.py <base> --pending a,b    # and the artifacts that read the sources a, b (needs mirror)

Prints, and appends to $GITHUB_OUTPUT when it is set:
- scope=dashboards when the pull request changes only dashboards and sources (artifacts/<id>/..., sources/<id>.yaml,
  data/<id>.parquet: what save_artifact and a maintainer adding a mirror write), scope=full otherwise (code, site,
  workflows, tests, anything else);
- artifacts=<id>,<id>: the artifacts of the branch that changed, or that read a source or a mirror that changed;
- pending=<id>,<id>: those of them that read one of the sources given with --pending.

A push to main and a run by hand always check everything: ci.yml does not call this script for them.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from catalog import ARTIFACTS_DIR, ROOT, load_artifacts  # noqa: E402

ARTIFACT_PATH = re.compile(r"^artifacts/([^/]+)/")
SOURCE_PATH = re.compile(r"^sources/([^/]+)\.yaml$")
MIRROR_PATH = re.compile(r"^data/([^/]+)\.parquet$")


def scope(changed: list[str], artifacts: dict[str, dict]) -> tuple[str, list[str]]:
    """("dashboards" or "full", the ids of the artifacts to render) for the files changed."""
    ids, sources, full = set(), set(), False
    for path in changed:
        if m := ARTIFACT_PATH.match(path):
            ids.add(m[1])
        elif m := SOURCE_PATH.match(path) or MIRROR_PATH.match(path):
            sources.add(m[1])
        else:
            full = True
    ids |= {aid for aid, meta in artifacts.items() if sources & set(meta.get("sources") or [])}
    # Only the artifacts of the branch: a removed one has nothing to render
    return ("full" if full else "dashboards"), sorted(i for i in ids if i in artifacts)


def pending(ids: list[str], artifacts: dict[str, dict], sources: set[str]) -> list[str]:
    return [aid for aid in ids if sources & set(artifacts[aid].get("sources") or [])]


def main(argv: list[str]) -> int:
    base = argv[0]
    waiting = set(argv[argv.index("--pending") + 1].split(",")) - {""} if "--pending" in argv else set()
    changed = subprocess.run(["git", "diff", "--name-only", "--no-renames", base, "HEAD"], cwd=ROOT,
                             capture_output=True, text=True, check=True).stdout.split()
    artifacts = load_artifacts(ARTIFACTS_DIR)
    kind, ids = scope(changed, artifacts)
    out = {"scope": kind, "artifacts": ",".join(ids), "pending": ",".join(pending(ids, artifacts, waiting))}
    print(f"{len(changed)} file(s) changed")
    for key, value in out.items():
        print(f"{key}={value}")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.writelines(f"{key}={value}\n" for key, value in out.items())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
