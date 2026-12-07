import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from esworkflow.adapters import claude_setup
from esworkflow.cli import cli
from tests.conftest import git


def test_setup_writes_settings_inside_brain(brain):
    exe = Path("/opt/my tools/es-hook")
    settings, instructions = claude_setup.setup_claude(brain.ctx, exe)
    assert settings.as_posix().endswith(".es/adapters/claude/settings.json")
    assert instructions.as_posix().endswith(".es/adapters/instructions.md")
    data = json.loads(settings.read_text())
    pre = data["hooks"]["PreToolUse"][0]
    assert pre["matcher"] == "Edit|Write|MultiEdit|NotebookEdit"
    assert pre["hooks"][0] == {
        "type": "command",
        "command": "'/opt/my tools/es-hook' claude pre-edit",
        "timeout": 10,
    }
    post = data["hooks"]["PostToolUse"][0]["hooks"][0]
    assert post["command"].endswith("claude post-edit") and post["timeout"] == 20
    assert "Do not edit files under `.es/`" in instructions.read_text()
    assert not (brain.repo / ".claude").exists()
    assert git(brain.repo, "status", "--porcelain") == ""


def test_cc_argv(brain):
    argv = claude_setup.cc_argv(brain.ctx, ["-p", "hello"])
    assert argv[0] == "claude" and argv[1] == "--settings"
    assert argv[2].endswith(".es/adapters/claude/settings.json")
    assert argv[3] == "--append-system-prompt-file" and argv[4].endswith("instructions.md")
    assert argv[5:] == ["-p", "hello"]


def test_cli_setup_and_cc(brain, monkeypatch):
    monkeypatch.chdir(brain.repo)
    result = CliRunner().invoke(cli, ["setup", "claude"])
    assert result.exit_code == 0 and "settings.json" in result.output
    calls = []
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr("os.execvp", lambda prog, argv: calls.append(argv))
    result = CliRunner().invoke(cli, ["cc", "--model", "x", "-p", "hi"])
    assert result.exit_code == 0, result.output
    assert calls and calls[0][5:] == ["--model", "x", "-p", "hi"]


def test_cc_without_claude(brain, monkeypatch):
    monkeypatch.chdir(brain.repo)
    real_which = __import__("shutil").which
    monkeypatch.setattr("shutil.which", lambda name: None if name == "claude" else real_which(name))
    result = CliRunner().invoke(cli, ["cc"])
    assert result.exit_code == 2 and "claude command is not on PATH" in result.output


@pytest.mark.parametrize("name", ["es-hook"])
def test_hook_executable_found(name):
    assert claude_setup.hook_executable().name == name
