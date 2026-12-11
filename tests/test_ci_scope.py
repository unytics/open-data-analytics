"""Tests of the scope of the CI of a pull request (scripts/ci_scope.py) and of validate.py --pending-mirror."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import ci_scope  # noqa: E402
import validate  # noqa: E402

ARTIFACTS = {"a": {"sources": ["s1"]}, "b": {"sources": ["s2", "s3"]}, "c": {"sources": ["s3"]}}


def test_a_pull_request_of_save_artifact_renders_its_dashboard_only():
    assert ci_scope.scope(["artifacts/a/dashboard.html", "artifacts/a/meta.yaml"], ARTIFACTS) == ("dashboards", ["a"])
    # A new source: only the artifacts that read it
    assert ci_scope.scope(["artifacts/a/meta.yaml", "sources/s2.yaml"], ARTIFACTS) == ("dashboards", ["a", "b"])


def test_a_mirror_or_a_source_changed_renders_the_artifacts_that_read_it():
    assert ci_scope.scope(["data/s3.parquet", "sources/s3.yaml"], ARTIFACTS) == ("dashboards", ["b", "c"])


def test_a_removed_artifact_has_nothing_to_render():
    assert ci_scope.scope(["artifacts/gone/meta.yaml"], ARTIFACTS) == ("dashboards", [])


def test_code_runs_the_full_suite():
    for path in ["scripts/build_site.py", "mcp/oda_mcp/server.py", ".github/workflows/ci.yml", "tests/test_build.py",
                 "static/x.css", "package.json", "README.md", "sources/README.md", "data/x.csv"]:
        assert ci_scope.scope(["artifacts/a/meta.yaml", path], ARTIFACTS)[0] == "full", path


def test_the_artifacts_waiting_for_a_mirror():
    assert ci_scope.pending(["a", "b", "c"], ARTIFACTS, {"s2"}) == ["b"]
    assert ci_scope.pending(["a", "b"], ARTIFACTS, set()) == []


NEEDS_MIRROR = "sources/s2.yaml: needs mirror: without a mirror, the original must be readable by browsers"


def test_needs_mirror_waits_for_the_maintainer_only_with_the_flag(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(validate, "validate_all", lambda: [NEEDS_MIRROR])
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out"))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    assert validate.main([]) == 1
    assert "ERROR " + NEEDS_MIRROR in capsys.readouterr().out
    assert validate.main(["--pending-mirror"]) == 0
    assert "PENDING " + NEEDS_MIRROR in capsys.readouterr().out
    assert (tmp_path / "out").read_text() == "pending_sources=s2\n"
    assert "Waiting for the mirror (en attente du miroir)" in (tmp_path / "summary").read_text()


def test_other_errors_still_fail_with_the_flag(monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    monkeypatch.setattr(validate, "validate_all", lambda: [NEEDS_MIRROR, "sources/s2.yaml: licence is required"])
    assert validate.main(["--pending-mirror"]) == 1
