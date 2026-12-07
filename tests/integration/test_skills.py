import json

from click.testing import CliRunner

from esworkflow.adapters import skills
from esworkflow.cli import cli
from tests.conftest import git


def test_install_for_both_clients(brain, isolated_home):
    claude = skills.install_skills(brain.ctx, "claude")
    codex = skills.install_skills(brain.ctx, "codex")
    assert len(claude.written) == len(codex.written) == 4
    edit = isolated_home / ".claude/skills/brain-edit/SKILL.md"
    text = edit.read_text()
    assert text.startswith("---\nname: brain-edit\ndescription: Use before editing code")
    assert skills.written_by_es(text)
    assert (isolated_home / ".agents/skills/brain-review/SKILL.md").is_file()
    manifest = json.loads((brain.repo / ".es/adapters/manifest.json").read_text())
    assert str(edit) in manifest["files"] and len(manifest["files"]) == 8
    again = skills.install_skills(brain.ctx, "claude")
    assert len(again.unchanged) == 4 and again.written == []


def test_persons_skill_is_never_overwritten(brain, isolated_home):
    mine = isolated_home / ".claude/skills/brain-notes/SKILL.md"
    mine.parent.mkdir(parents=True)
    mine.write_text("---\nname: brain-notes\ndescription: my own\n---\nmine\n")
    report = skills.install_skills(brain.ctx, "claude")
    assert report.kept == [mine] and mine.read_text().endswith("mine\n")
    skills.install_skills(brain.ctx, "claude")
    edited = isolated_home / ".claude/skills/brain-edit/SKILL.md"
    edited.write_text(edited.read_text().replace("1. Call", "1. Please call"))
    report = skills.install_skills(brain.ctx, "claude")
    assert edited in report.kept and "Please call" in edited.read_text()


def test_outdated_es_skill_is_updated(brain, isolated_home):
    skills.install_skills(brain.ctx, "claude")
    target = isolated_home / ".claude/skills/brain-review/SKILL.md"
    body = "---\nname: brain-review\ndescription: old\n---\nold text\n"
    target.write_text(
        f"{body}\n<!-- written by EsWorkflow (es setup); sha1={skills._sha1(body)} -->\n"
    )
    report = skills.install_skills(brain.ctx, "claude")
    assert target in report.written and "review_submit" in target.read_text()


def test_setup_claude_installs_skills_and_instructions(brain, isolated_home, monkeypatch):
    monkeypatch.chdir(brain.repo)
    result = CliRunner().invoke(cli, ["setup", "claude"])
    assert result.exit_code == 0, result.output
    assert result.output.count("SKILL.md") == 4
    instructions = (brain.repo / ".es/adapters/instructions.md").read_text()
    assert instructions.startswith('This repository has a brain MCP server named "brain".')
    assert "use the brain-review skill" in instructions
    assert git(brain.repo, "status", "--porcelain") == ""
