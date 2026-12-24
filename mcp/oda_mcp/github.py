"""Pull requests on the repository of the gallery, through the REST API of GitHub.

`GitHubWriter` does five things and no more: read a file of the base branch, read the state of a pull request, create a
branch, commit files on it (one commit, through the Git data API), and open a pull request (with a label when it can). It has no method that
merges, pushes to the base branch or deletes anything: the daily review of the gallery merges (README.md), and the ruleset of `main`
(pull request and the `ci` check required) refuses anything else anyway.

Two ways to authenticate:
- `GitHubWriter.from_token(token, repo)`: a fine-grained personal access token limited to the repository, with
  Contents and Pull requests in read and write (GITHUB_TOKEN_ODA). The pull requests are opened as its owner.
- `GitHubWriter.from_app(app_id, private_key, installation_id, repo)`: a GitHub App installed on the repository,
  so that the pull requests come from a bot. Planned, not implemented yet: the class is ready for it (each request
  asks `self._auth()` for its header).
"""

from __future__ import annotations

import base64
import json
import os
import ssl
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

API = "https://api.github.com"


class GitHubError(RuntimeError):
    """A refusal or a failure of GitHub: its message never holds the token."""


def _context() -> ssl.SSLContext:
    cafile = os.environ.get("SSL_CERT_FILE") or os.environ.get("REQUESTS_CA_BUNDLE")
    return ssl.create_default_context(cafile=cafile if cafile and Path(cafile).exists() else None)


class GitHubWriter:
    def __init__(self, repo: str, auth: Callable[[], str], *, api: str = API) -> None:
        self.repo = repo
        self._auth = auth
        self.api = api

    @classmethod
    def from_token(cls, token: str, repo: str) -> "GitHubWriter":
        if not token:
            raise GitHubError("No token")
        return cls(repo, lambda: f"Bearer {token}")

    @classmethod
    def from_app(cls, app_id: str, private_key: str, installation_id: str, repo: str) -> "GitHubWriter":
        """A GitHub App: a JWT signed with the private key of the App, exchanged for an installation token (one
        hour), renewed before it expires. Planned: see README.md, roadmap."""
        raise NotImplementedError("GitHub App authentication is planned: use from_token for now.")

    # --- HTTP ---------------------------------------------------------------------------------------------------

    def _call(self, method: str, path: str, body: dict | None = None, *, ok404: bool = False) -> dict | list | None:
        request = urllib.request.Request(
            f"{self.api}/repos/{self.repo}{path}", method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": self._auth(), "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "open-data-analytics-mcp",
                     **({"Content-Type": "application/json"} if body is not None else {})},
        )
        try:
            with urllib.request.urlopen(request, timeout=30, context=_context()) as response:
                data = response.read()
                return json.loads(data) if data else {}
        except urllib.error.HTTPError as error:
            if ok404 and error.code == 404:
                return None
            try:
                detail = json.loads(error.read()).get("message", "")
            except Exception:  # noqa: BLE001
                detail = ""
            raise GitHubError(f"GitHub answered {error.code} to {method} {path.split('?')[0]}: {detail[:200]}") from None
        except urllib.error.URLError as error:
            raise GitHubError(f"GitHub cannot be reached: {error.reason}") from None

    # --- what save_artifact uses --------------------------------------------------------------------------------

    def read_file(self, path: str, ref: str) -> str | None:
        found = self._call("GET", f"/contents/{path}?ref={ref}", ok404=True)
        if not isinstance(found, dict) or "content" not in found:
            return None
        return base64.b64decode(found["content"]).decode("utf-8")

    def branch_sha(self, branch: str) -> str | None:
        found = self._call("GET", f"/git/ref/heads/{branch}", ok404=True)
        return found["object"]["sha"] if isinstance(found, dict) else None

    def find_pull_request(self, branch: str) -> dict | None:
        owner = self.repo.split("/")[0]
        found = self._call("GET", f"/pulls?state=open&head={owner}:{branch}")
        return found[0] if isinstance(found, list) and found else None

    def pull_request_state(self, number: int) -> str | None:
        """"open", "closed" (without merge) or "merged"; None when there is no such pull request."""
        found = self._call("GET", f"/pulls/{int(number)}", ok404=True)
        if not isinstance(found, dict):
            return None
        return "merged" if found.get("merged_at") else str(found.get("state") or "") or None

    def create_branch_with_files(self, branch: str, base: str, files: dict[str, str], message: str) -> str:
        """Creates `branch` from `base` with one commit that writes `files` ({path: text}). Returns its sha."""
        base_sha = self.branch_sha(base)
        if base_sha is None:
            raise GitHubError(f"No branch {base}")
        base_commit = self._call("GET", f"/git/commits/{base_sha}")
        tree = self._call("POST", "/git/trees", {
            "base_tree": base_commit["tree"]["sha"],
            "tree": [{"path": path, "mode": "100644", "type": "blob", "content": text} for path, text in files.items()],
        })
        commit = self._call("POST", "/git/commits", {"message": message, "tree": tree["sha"], "parents": [base_sha]})
        self._call("POST", "/git/refs", {"ref": f"refs/heads/{branch}", "sha": commit["sha"]})
        return commit["sha"]

    def open_pull_request(self, branch: str, base: str, title: str, body: str, labels: list[str] = ()) -> dict:
        pr = self._call("POST", "/pulls", {"title": title, "head": branch, "base": base, "body": body,
                                          "maintainer_can_modify": True})
        if labels:
            try:
                self._call("POST", f"/issues/{pr['number']}/labels", {"labels": list(labels)})
            except GitHubError:
                pass  # the token may not set labels: the title and the body say it too
        return pr
