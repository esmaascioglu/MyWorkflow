"""Path audit (sprint 4 step 7.6): a full scenario writes only to the brain folder, the exclude
file, the git hooks folder and `.codex/`."""

import hashlib
import json
import sys
from pathlib import Path

from click.testing import CliRunner

from esworkflow import backup
from esworkflow.adapters import codex_setup, skills
from esworkflow.adapters.claude_setup import setup_claude
from esworkflow.brain import open_ctx
from esworkflow.cli import cli
from esworkflow.enrich.job import run_enrich
from esworkflow.guard.check import install_pre_commit
from esworkflow.hooks.main import run
from esworkflow.review import review
from esworkflow.sessions import touch
from tests.conftest import git

FAKE_ENRICH = Path(__file__).resolve().parents[1] / "fakes" / "enrich_cmd.py"
RULES = "apps/shop/shop/pricing/rules.py"
ALLOWED_TOP = {".es", ".codex"}
GIT_ALLOWED = {"info/exclude"}  # and everything under hooks/
GIT_WATCHED = ("HEAD", "config", "description", "packed-refs", "refs", "info")


def snapshot(repo: Path) -> dict[str, str]:
    out = {}
    for path in sorted(repo.rglob("*")):
        rel = path.relative_to(repo)
        top = rel.parts[0]
        if not path.is_file() or top in ALLOWED_TOP:
            continue
        if top == ".git":
            inner = Path(*rel.parts[1:]).as_posix()
            if inner in GIT_ALLOWED or not inner.startswith(GIT_WATCHED):
                continue
        out[rel.as_posix()] = hashlib.sha1(path.read_bytes()).hexdigest()
    return out


def test_full_scenario_touches_only_allowed_places(sample_repo, monkeypatch, tmp_path):
    repo = sample_repo
    before = snapshot(repo)
    monkeypatch.chdir(repo)
    assert CliRunner().invoke(cli, ["init", "--scope", "apps/shop"]).exit_code == 0

    ctx = open_ctx(repo)
    setup_claude(ctx, hook_exe=tmp_path / "es-hook", mcp_exe=tmp_path / "es-mcp")
    skills.install_skills(ctx, "claude")
    codex_setup.setup_codex(ctx, tmp_path / "es-hook", tmp_path / "es-mcp")
    assert install_pre_commit(repo, "/x/es", ctx=ctx).installed
    ctx.close()

    edit = {
        "cwd": str(repo),
        "tool_name": "Edit",
        "tool_input": {
            "file_path": str(repo / RULES),
            "old_string": "    floor = _segment_floor(segment)",
            "replace_all": False,
        },
    }
    for provider in ("claude", "codex"):
        sid = {"session_id": f"audit-{provider}"}
        run([provider, "session-start"], json.dumps({**sid, "cwd": str(repo)}))
        if provider == "claude":
            run([provider, "pre-edit"], json.dumps({**sid, **edit}))
            run([provider, "post-edit"], json.dumps({**sid, **edit}))
        run([provider, "pre-compact"], json.dumps({**sid, "cwd": str(repo)}))
        run([provider, "stop"], json.dumps({**sid, "cwd": str(repo)}))
        run([provider, "session-end"], json.dumps({**sid, "cwd": str(repo)}))

    ctx = open_ctx(repo)
    session = touch(ctx, "audit-claude", "claude", repo)
    review.review_start(ctx, session)
    review.review_submit(ctx, session, [], [], ["nothing to test"], [])
    monkeypatch.setenv("ENRICH_FAKE_LOG", str(tmp_path / "enrich.log"))
    ctx.config.raw["enrich"] = {"command": [sys.executable, str(FAKE_ENRICH)], "max_nodes": 2}
    assert len(run_enrich(ctx).written) == 2
    made = backup.make_backup(ctx, to=tmp_path / "backups")
    ctx.close()

    assert snapshot(repo) == before
    assert git(repo, "status", "--porcelain") == ""
    assert not str(made.path).startswith(str(repo))
    assert (repo / ".git" / "hooks" / "pre-commit").is_file()
