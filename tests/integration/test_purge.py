"""`es purge` (sprint 4 step 6)."""

from pathlib import Path

import pytest
from click.testing import CliRunner

from esworkflow.adapters import codex_setup, skills
from esworkflow.adapters.claude_setup import setup_claude
from esworkflow.cli import cli
from esworkflow.guard.check import install_pre_commit
from esworkflow.purge import make_plan
from tests.conftest import git

HOOK, MCP = Path("/x/es-hook"), Path("/x/es-mcp")


@pytest.fixture
def full_setup(brain, isolated_home):
    """es init (the fixture), both setups and the pre-commit hook."""
    setup_claude(brain.ctx, hook_exe=HOOK, mcp_exe=MCP)
    skills.install_skills(brain.ctx, "claude")
    codex_setup.setup_codex(brain.ctx, HOOK, MCP)
    installed = install_pre_commit(brain.repo, "/x/es", ctx=brain.ctx)
    assert installed.installed
    brain.ctx.conn.close()
    return brain


def purge(repo, monkeypatch, *args):
    monkeypatch.chdir(repo)
    return CliRunner().invoke(cli, ["purge", *args], catch_exceptions=False)


def exclude_of(repo):
    return repo / ".git" / "info" / "exclude"


def skill_files(home):
    return sorted(p.relative_to(home).as_posix() for p in home.rglob("SKILL.md"))


def test_purge_after_full_setup_leaves_a_clean_repo(full_setup, monkeypatch, isolated_home):
    repo = full_setup.repo
    exclude = exclude_of(repo)
    exclude.write_text(exclude.read_text() + "*.local-notes\n")  # the developer's own line
    skills_before = skill_files(isolated_home)
    assert len(skills_before) == 8
    result = purge(repo, monkeypatch, "--yes")
    assert result.exit_code == 0, result.output
    assert "backups under ~/.es-backups/ are not touched" in result.output
    assert not (repo / ".es").exists() and not (repo / ".codex").exists()
    assert not (repo / ".git" / "hooks" / "pre-commit").exists()
    lines = exclude.read_text().splitlines()
    assert "*.local-notes" in lines
    assert not {".es/", ".codex/hooks.json", ".codex/config.toml"} & set(lines)
    assert git(repo, "status", "--porcelain") == ""
    assert skill_files(isolated_home) == skills_before  # kept without --skills


def test_dry_run_changes_nothing(full_setup, monkeypatch):
    repo = full_setup.repo
    before = exclude_of(repo).read_text()
    result = purge(repo, monkeypatch, "--dry-run")
    assert result.exit_code == 0
    assert f"remove {repo / '.es'}" in result.output
    assert "remove from the exclude file: .es/" in result.output
    assert (repo / ".es").is_dir() and (repo / ".codex" / "hooks.json").is_file()
    assert exclude_of(repo).read_text() == before


def test_changed_pre_commit_hook_is_kept(full_setup, monkeypatch):
    repo = full_setup.repo
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text(hook.read_text() + "echo mine\n")
    result = purge(repo, monkeypatch, "--yes")
    assert "keep" in result.output and "changed after es wrote it" in result.output
    assert hook.read_text().endswith("echo mine\n")


def test_developer_codex_file_keeps_its_own_entries(brain, monkeypatch, isolated_home):
    repo = brain.repo
    (repo / ".codex").mkdir()
    (repo / ".codex" / "config.toml").write_text('model = "x"\n\n[profiles.mine]\nmodel = "y"\n')
    before = git(repo, "status", "--porcelain")
    codex_setup.setup_codex(brain.ctx, HOOK, MCP)
    assert "mcp_servers.brain" in (repo / ".codex" / "config.toml").read_text()
    brain.ctx.conn.close()
    plan = make_plan(repo)
    actions = {Path(s.path).name: s.action for s in plan.steps}
    assert actions["config.toml"] == "clean" and actions["hooks.json"] == "remove"
    purge(repo, monkeypatch, "--yes")
    text = (repo / ".codex" / "config.toml").read_text()
    assert text == 'model = "x"\n\n[profiles.mine]\nmodel = "y"\n'
    assert not (repo / ".codex" / "hooks.json").exists()
    assert git(repo, "status", "--porcelain") == before


def test_skills_flag_removes_only_unchanged_skills(full_setup, monkeypatch, isolated_home):
    changed = skills.skills_dir("codex", isolated_home) / "brain-edit" / "SKILL.md"
    changed.write_text(changed.read_text().replace("Use", "I use", 1))
    result = purge(full_setup.repo, monkeypatch, "--yes", "--skills")
    assert result.exit_code == 0
    assert skill_files(isolated_home) == [changed.relative_to(isolated_home).as_posix()]


def test_nothing_to_purge(sample_repo, monkeypatch):
    result = purge(sample_repo, monkeypatch, "--yes")
    assert result.exit_code == 0 and "nothing to remove" in result.output
