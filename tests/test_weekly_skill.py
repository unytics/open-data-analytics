"""Tests of the skill weekly-analysis (.claude/skills/weekly-analysis/): its text keeps the checks of the repository
and the independent review, and its helper builds the files with the code of save_artifact."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / ".claude" / "skills" / "weekly-analysis"


def test_the_skill_has_its_frontmatter_and_its_checks():
    text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    assert text.startswith("---\nname: weekly-analysis\ndescription: ")
    # The rules of the repository, the same code as save_artifact, the review skill in a separate subagent
    for needed in ("scripts/validate.py", "scripts/render.mjs", "scripts/refresh_mirrors.py", "MAX_MIRROR_BYTES",
                   ".claude/skills/review-dashboard-prs/SKILL.md", "subagent", "oda_local.py", "artifact/<id>-<sha7",
                   "never merge yourself", "Ce que tu dois faire"):
        assert needed in text, needed
    # Publishing goes through git, never through the connector's save_artifact; GitHub through REST only
    assert "no `save_artifact`" in text and "gh api" in text and "gh pr " not in text
    # The guardrails of an unattended run
    for guard in ("elections", "casualt", "individual people", "if in doubt", "At most **one** pull request"):
        assert guard in text, guard


def test_the_helper_uses_the_code_of_save_artifact_not_a_copy():
    source = (SKILL / "scripts" / "oda_local.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert {"oda_mcp", "oda_mcp.config", "oda_mcp.engine", "oda_mcp.repo"} <= imported
    assert "server._save(" in source
    # It never talks to GitHub itself: the skill opens the pull request with git and gh api
    assert "GitHubWriter" not in source and "api.github.com" not in source
