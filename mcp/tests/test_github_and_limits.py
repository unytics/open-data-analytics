"""GitHubWriter (no merge, ever; GitHub App planned) and the limits per address."""

import base64
import json

import pytest

from oda_mcp.github import GitHubError, GitHubWriter
from oda_mcp.limits import ALL, Limiter, RateLimited, client_address


class Recorder(GitHubWriter):
    def __init__(self):
        super().__init__("unytics/open-data-analytics", lambda: "Bearer test")
        self.requests = []

    def _call(self, method, path, body=None, *, ok404=False):
        self.requests.append((method, path, body))
        if path.startswith("/git/ref/heads/main"):
            return {"object": {"sha": "base"}}
        if path.startswith("/git/ref/heads/"):
            return None
        if path.startswith("/git/commits/base"):
            return {"tree": {"sha": "tree0"}}
        if path == "/git/trees":
            return {"sha": "tree1"}
        if path == "/git/commits":
            return {"sha": "commit1"}
        if path == "/pulls" and method == "POST":
            return {"number": 7, "html_url": "https://github.com/unytics/open-data-analytics/pull/7"}
        if path.startswith("/contents/"):
            return {"content": base64.b64encode(b"id: x\n").decode()}
        if path.startswith("/pulls?"):
            return []
        return {}


def test_a_branch_one_commit_and_a_pull_request_never_a_merge():
    writer = Recorder()
    writer.create_branch_with_files("artifact/x-1234567", "main", {"artifacts/x/dashboard.html": "<p>"}, "Add x")
    pr = writer.open_pull_request("artifact/x-1234567", "main", "Add dashboard: x", "body", ["artifact"])
    assert pr["number"] == 7
    paths = [(m, p) for m, p, _ in writer.requests]
    assert ("POST", "/git/refs") in paths and ("POST", "/pulls") in paths and ("POST", "/issues/7/labels") in paths
    ref = next(body for m, p, body in writer.requests if p == "/git/refs")
    assert ref == {"ref": "refs/heads/artifact/x-1234567", "sha": "commit1"}
    assert not any("merge" in p or m in ("PUT", "PATCH", "DELETE") for m, p in paths)
    assert not any(hasattr(writer, name) for name in ("merge", "merge_pull_request", "push"))
    assert writer.read_file("artifacts/x/meta.yaml", "main") == "id: x\n"


def test_labels_refused_do_not_fail_the_pull_request():
    class NoLabels(Recorder):
        def _call(self, method, path, body=None, *, ok404=False):
            if "/labels" in path:
                raise GitHubError("403")
            return super()._call(method, path, body, ok404=ok404)
    assert NoLabels().open_pull_request("b", "main", "t", "b", ["needs-mirror"])["number"] == 7


def test_token_and_app():
    with pytest.raises(GitHubError):
        GitHubWriter.from_token("", "unytics/open-data-analytics")
    writer = GitHubWriter.from_token("secret-value", "unytics/open-data-analytics")
    assert "secret-value" not in repr(writer.__dict__.get("repo"))
    with pytest.raises(NotImplementedError):
        GitHubWriter.from_app("1", "key", "2", "unytics/open-data-analytics")


def test_limits_per_address_and_for_all():
    limiter = Limiter()
    for _ in range(3):
        limiter.hit("query", "1.2.3.4", 3, 60)
    with pytest.raises(RateLimited, match="try again"):
        limiter.hit("query", "1.2.3.4", 3, 60)
    limiter.hit("query", "5.6.7.8", 3, 60)
    limiter.hit("save_artifact", ALL, 1, 86400)
    with pytest.raises(RateLimited):
        limiter.hit("save_artifact", ALL, 1, 86400)


def test_client_address():
    assert client_address({"CF-Connecting-IP": "1.1.1.1", "X-Forwarded-For": "9.9.9.9"}, "10.0.0.1") == "1.1.1.1"
    assert client_address({"x-forwarded-for": "6.6.6.6, 2.2.2.2"}, "10.0.0.1") == "2.2.2.2"
    assert client_address({}, "3.3.3.3") == "3.3.3.3"


def test_settings_never_show_the_token(settings):
    from dataclasses import replace
    assert "abc123" not in repr(replace(settings, github_token="abc123"))
