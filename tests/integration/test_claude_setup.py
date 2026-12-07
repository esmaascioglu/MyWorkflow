import json
from pathlib import Path

from click.testing import CliRunner

from esworkflow.adapters import claude_setup
from esworkflow.cli import cli
from tests.conftest import git


def test_setup_writes_settings_inside_brain(brain):
    written = claude_setup.setup_claude(
        brain.ctx, Path("/opt/my tools/es-hook"), Path("/opt/bin/es-mcp")
    )
    settings, mcp, instructions = written
    assert settings.as_posix().endswith(".es/adapters/claude/settings.json")
    assert mcp.as_posix().endswith(".es/adapters/claude/mcp.json")
    assert instructions.as_posix().endswith(".es/adapters/instructions.md")
    hooks = json.loads(settings.read_text())["hooks"]
    pre = hooks["PreToolUse"][0]
    assert pre["matcher"] == "Edit|Write|MultiEdit|NotebookEdit"
    assert pre["hooks"][0] == {
        "type": "command",
        "command": "'/opt/my tools/es-hook' claude pre-edit",
        "timeout": 10,
    }
    assert hooks["PostToolUse"][0]["hooks"][0]["timeout"] == 20
    for name, event, timeout in (
        ("SessionStart", "session-start", 10),
        ("Stop", "stop", 10),
        ("SessionEnd", "session-end", 5),
        ("PreCompact", "pre-compact", 10),
    ):
        entry = hooks[name][0]
        assert "matcher" not in entry
        assert entry["hooks"][0]["command"].endswith(f"claude {event}")
        assert entry["hooks"][0]["timeout"] == timeout
    assert json.loads(mcp.read_text()) == {
        "mcpServers": {
            "brain": {
                "type": "stdio",
                "command": "/opt/bin/es-mcp",
                "args": [],
                "env": {"ES_PROVIDER": "claude"},
            }
        }
    }
    assert not (brain.repo / ".claude").exists()
    assert git(brain.repo, "status", "--porcelain") == ""


def test_cc_argv(brain):
    argv = claude_setup.cc_argv(brain.ctx, ["-p", "hello"])
    assert argv[0] == "claude"
    assert argv[1] == "--settings" and argv[2].endswith(".es/adapters/claude/settings.json")
    assert argv[3] == "--mcp-config" and argv[4].endswith(".es/adapters/claude/mcp.json")
    assert argv[5] == "--append-system-prompt-file" and argv[6].endswith("instructions.md")
    assert argv[7:] == ["-p", "hello"]


def test_cli_setup_and_cc(brain, monkeypatch):
    monkeypatch.chdir(brain.repo)
    result = CliRunner().invoke(cli, ["setup", "claude"])
    assert result.exit_code == 0 and "mcp.json" in result.output
    calls = []
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr("os.execvp", lambda prog, argv: calls.append(argv))
    result = CliRunner().invoke(cli, ["cc", "--model", "x", "-p", "hi"])
    assert result.exit_code == 0, result.output
    assert calls and calls[0][7:] == ["--model", "x", "-p", "hi"]


def test_cc_without_claude(brain, monkeypatch):
    monkeypatch.chdir(brain.repo)
    real_which = __import__("shutil").which
    monkeypatch.setattr("shutil.which", lambda name: None if name == "claude" else real_which(name))
    result = CliRunner().invoke(cli, ["cc"])
    assert result.exit_code == 2 and "claude command is not on PATH" in result.output


def test_executables_found():
    assert claude_setup.hook_executable().name == "es-hook"
    assert claude_setup.executable("es-mcp").name == "es-mcp"
