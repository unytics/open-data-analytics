"""Wait for the CI of a pull request, or for the deployment of a merge, for the skill review-dashboard-prs.

    python3 -I wait.py ci <number> [--minutes 40]             # the check `ci` of the current head, and its preview
    python3 -I wait.py deploy <merge sha> <artifact id> [--minutes 40]   # deploy.yml, then the live page

ci: polls the check run `ci` of the head commit of the pull request (read again at every poll: a push moves it) until
it is completed and the preview comment (<!-- oda-thumbnails -->) names that commit, then prints one JSON line
{"head", "status", "conclusion", "url", "preview_for_head"}. Exit 0 when green, 1 when red, 2 on timeout.

deploy: polls the workflow run `deploy` of the merge commit on main until completed, then the page
https://opendata.unytics.io/artifacts/<id>/ until it answers 200 with its id in the body (the Cloudflare cache may lag
a few minutes after the purge). Prints one JSON line. Exit 0 when the page is live, 1 when the deploy failed, 2 on
timeout.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time

REPO = "unytics/open-data-analytics"
SITE = "https://opendata.unytics.io"
MARKER_PREVIEW = "<!-- oda-thumbnails -->"


def gh(path: str):
    out = subprocess.run(["gh", "api", path], capture_output=True, text=True)
    if out.returncode != 0:
        print(f"gh api {path}: {out.stderr.strip()[:200]}", file=sys.stderr)
        return None
    return json.loads(out.stdout or "null")


def wait_ci(repo: str, number: int, deadline: float) -> int:
    state = {}
    while time.time() < deadline:
        pr = gh(f"repos/{repo}/pulls/{number}") or {}
        head = (pr.get("head") or {}).get("sha", "")
        runs = (gh(f"repos/{repo}/commits/{head}/check-runs?check_name=ci") or {}).get("check_runs") or []
        run = max(runs, key=lambda r: r.get("started_at") or "") if runs else None
        comments = gh(f"repos/{repo}/issues/{number}/comments?per_page=100") or []
        preview = [c for c in comments if (c.get("body") or "").startswith(MARKER_PREVIEW)]
        preview_for_head = bool(preview and f"commit {head[:7]}" in preview[-1]["body"])
        state = {"head": head, "status": run and run["status"], "conclusion": run and run["conclusion"],
                 "url": run and run["html_url"], "preview_for_head": preview_for_head}
        # The preview job runs after ci: wait for it too (2 more minutes at most once ci is done)
        if run and run["status"] == "completed":
            done_at = state.setdefault("_done", time.time())
            if preview_for_head or time.time() - done_at > 120:
                break
        time.sleep(30)
    else:
        # Out of time: a timeout only if ci itself is not done (a missing preview is reported by preview_for_head)
        if state.get("status") != "completed":
            state["timeout"] = True
    state.pop("_done", None)
    print(json.dumps(state))
    if state.get("timeout"):
        return 2
    return 0 if state.get("conclusion") == "success" else 1


def wait_deploy(repo: str, sha: str, aid: str, deadline: float) -> int:
    sha = (gh(f"repos/{repo}/commits/{sha}") or {}).get("sha", sha)  # head_sha= needs the full id
    state: dict = {"sha": sha, "artifact": aid}
    while time.time() < deadline:
        runs = (gh(f"repos/{repo}/actions/runs?head_sha={sha}&event=push&per_page=20") or {}).get("workflow_runs") or []
        deploy = [r for r in runs if r.get("name") == "deploy"]
        if deploy:
            r = deploy[0]
            state.update(deploy_status=r["status"], deploy_conclusion=r["conclusion"], deploy_url=r["html_url"])
            if r["status"] == "completed":
                break
        time.sleep(30)
    else:
        state["timeout"] = "deploy"
        print(json.dumps(state))
        return 2
    if state.get("deploy_conclusion") != "success":
        print(json.dumps(state))
        return 1
    url = f"{SITE}/artifacts/{aid}/"
    while time.time() < deadline:
        out = subprocess.run(["curl", "-sS", "-L", "--max-time", "30", "-o", "-", "-w", "\n%{http_code}",
                              f"{url}?review={int(time.time())}"], capture_output=True, text=True)
        body, _, code = out.stdout.rpartition("\n")
        state.update(page=url, http=code)
        if code == "200" and aid in body:
            print(json.dumps(state))
            return 0
        time.sleep(30)
    state["timeout"] = "page"
    print(json.dumps(state))
    return 2


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["ci", "deploy"])
    ap.add_argument("args", nargs="+")
    ap.add_argument("--repo", default=REPO)
    ap.add_argument("--minutes", type=float, default=40)
    a = ap.parse_args(argv)
    deadline = time.time() + a.minutes * 60
    if a.what == "ci":
        return wait_ci(a.repo, int(a.args[0]), deadline)
    if len(a.args) != 2:
        ap.error("deploy <merge sha> <artifact id>")
    return wait_deploy(a.repo, a.args[0], a.args[1], deadline)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
