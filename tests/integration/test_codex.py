import json
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from click.testing import CliRunner

from esworkflow.adapters import codex_setup
from esworkflow.cli import cli
from esworkflow.guard import approvals
from esworkflow.guard.flags import set_flag
from esworkflow.hooks import codex
from esworkflow.hooks.main import run
from tests.conftest import git

FIX = Path(__file__).resolve().parents[1] / "fixtures"
ES_HOOK = Path(sys.executable).parent / "es-hook"


def patch(name: str) -> str:
    return (FIX / "patches" / name).read_text()


def payload(repo: Path, patch_name: str, session="codex-sess-1") -> dict:
    data = json.loads((FIX / "payloads" / "codex-pre-edit.json").read_text())
    data["cwd"] = str(repo)
    data["session_id"] = session
    data["tool_input"]["command"] = patch(patch_name)
    return data


def test_parse_patch_all_actions():
    files = codex.parse_patch(patch("multi.patch"))
    assert [(f.path, f.action) for f in files] == [
        ("apps/shop/shop/pricing/rules.py", "update"),
        ("apps/shop/shop/pricing/new_rules.py", "add"),
        ("apps/shop/shop/old.py", "delete"),
        ("apps/shop/shop/utils.py", "move"),
    ]
    rules = files[0]
    assert len(rules.hunks) == 2
    assert rules.hunks[0].old_text == (
        "    floor = _segment_floor(segment)\n"
        "    price = u.clamp(price, floor, 10_000)\n"
        "    price = region_adj(price, region)"
    )
    assert rules.hunks[1].old_text.endswith("    return SEGMENT_FLOORS[segment]")
    assert files[3].move_to == "apps/shop/shop/helpers.py"
    assert files[3].hunks[0].old_text == "def clamp(value, low, high):"


def test_parse_errors():
    with pytest.raises(codex.PatchError):
        codex.parse_patch("no patch here")
    with pytest.raises(codex.PatchError):
        codex.parse_patch("*** Begin Patch\n*** Update File: a.py\n-x\n")


def test_edit_requests():
    data = {
        "session_id": "s",
        "cwd": "/r",
        "tool_name": "apply_patch",
        "tool_input": {"command": patch("multi.patch")},
    }
    requests, paths, parsed = codex.edit_requests(data)
    assert parsed and len(requests) == 6  # 2 hunks, add, delete, move source and target
    assert all(r.can_ask is False and r.provider == "codex" for r in requests)
    assert paths[-1] == "apps/shop/shop/helpers.py"
    broken = {
        "session_id": "s",
        "cwd": "/r",
        "tool_input": {"command": "*** Begin Patch\n*** Update File: a/b.py\n???\n*** End Patch"},
    }
    requests, paths, parsed = codex.edit_requests(broken)
    assert not parsed and paths == ["a/b.py"] and requests[0].old_text is None


def test_red_patch_denied_until_approved_once(brain):
    set_flag(brain.ctx, "shop.api.routes.get_offer", "red", "public offer endpoint", "cli")
    out = json.loads(run(["codex", "pre-edit"], json.dumps(payload(brain.repo, "red.patch"))))
    spec = out["hookSpecificOutput"]
    assert spec["permissionDecision"] == "deny"
    assert spec["permissionDecisionReason"].startswith(
        "Red flag on shop.api.routes.get_offer: public offer endpoint."
    )
    assert "es approve shop.api.routes.get_offer" in spec["permissionDecisionReason"]
    approvals.grant(brain.ctx, "shop.api.routes.get_offer")
    allowed = run(["codex", "pre-edit"], json.dumps(payload(brain.repo, "red.patch")))
    data = json.loads(allowed)
    assert "permissionDecision" not in data["hookSpecificOutput"]
    assert data["hookSpecificOutput"]["additionalContext"].startswith(
        "[node] shop.api.routes.get_offer"
    )
    again = json.loads(run(["codex", "pre-edit"], json.dumps(payload(brain.repo, "red.patch"))))
    assert again["hookSpecificOutput"]["permissionDecision"] == "deny"
    used = approvals.list_approvals(brain.ctx)[0]
    assert used.used_by_session == "codex-sess-1" and not used.active


def test_unrelated_hunk_in_red_file_allowed(brain):
    set_flag(brain.ctx, "shop.api.routes.get_offer", "red", "public offer endpoint", "cli")
    assert run(["codex", "pre-edit"], json.dumps(payload(brain.repo, "health.patch"))) is None


def test_codex_never_gets_ask():
    from esworkflow.guard.gates import GateDecision

    out = codex.render("pre-edit", GateDecision("ask", "x", None, []))
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_codex_session_start_has_instructions(brain):
    out = json.loads(
        run(
            ["codex", "session-start"],
            json.dumps({"session_id": "c1", "cwd": str(brain.repo), "source": "startup"}),
        )
    )
    text = out["hookSpecificOutput"]["additionalContext"]
    assert text.startswith('This repository has a brain MCP server named "brain".')


def test_codex_post_edit(brain):
    set_flag(brain.ctx, "shop.api.routes.get_offer", "red", "public offer endpoint", "cli")
    rules = brain.repo / "apps/shop/shop/pricing/rules.py"
    rules.write_text(rules.read_text().replace("10_000)", "20_000)", 1))
    data = payload(brain.repo, "multi.patch")
    data["hook_event_name"] = "PostToolUse"
    out = json.loads(run(["codex", "post-edit"], json.dumps(data)))
    assert out["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert "shop.api.routes.get_offer [red" in out["hookSpecificOutput"]["additionalContext"]


def test_setup_codex_and_clean_status(brain, isolated_home):
    result = codex_setup.setup_codex(brain.ctx, Path("/x/es-hook"), Path("/x/es-mcp"))
    assert [p.name for p in result.written] == ["hooks.json", "config.toml"]
    hooks = json.loads((brain.repo / ".codex/hooks.json").read_text())["hooks"]
    assert hooks["PreToolUse"][0]["matcher"] == "apply_patch|Edit|Write"
    assert hooks["PreToolUse"][0]["hooks"][0]["command"] == "/x/es-hook codex pre-edit"
    assert hooks["SessionEnd"][0]["hooks"][0]["timeout"] == 3
    config = tomllib.loads((brain.repo / ".codex/config.toml").read_text())
    assert config["mcp_servers"]["brain"] == {
        "command": "/x/es-mcp",
        "args": [],
        "startup_timeout_sec": 20,
        "env": {"ES_PROVIDER": "codex"},
    }
    assert (isolated_home / ".agents/skills/brain-edit/SKILL.md").is_file()
    assert git(brain.repo, "status", "--porcelain") == ""
    assert codex_setup.has_codex_entry(brain.ctx)
    assert not (brain.repo / "AGENTS.md").exists()


def test_merge_into_existing_untracked_files(brain):
    folder = brain.repo / ".codex"
    folder.mkdir()
    (folder / "config.toml").write_text(
        '# my settings\nmodel = "x"\n\n[mcp_servers.brain]\ncommand = "old"\n\n'
        '[mcp_servers.brain.env]\nA = "1"\n\n[mcp_servers.other]\ncommand = "keep"\n'
    )
    (folder / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "Stop": [
                        {"hooks": [{"type": "command", "command": "my-own-stop"}]},
                        {"hooks": [{"type": "command", "command": "/old/es-hook codex stop"}]},
                    ]
                }
            }
        )
    )
    result = codex_setup.setup_codex(brain.ctx, Path("/x/es-hook"), Path("/x/es-mcp"))
    assert len(result.backups) == 2
    text = (folder / "config.toml").read_text()
    assert text.startswith("# my settings") and "old" not in text
    config = tomllib.loads(text)
    assert config["model"] == "x" and config["mcp_servers"]["other"] == {"command": "keep"}
    assert config["mcp_servers"]["brain"]["env"] == {"ES_PROVIDER": "codex"}
    stop = json.loads((folder / "hooks.json").read_text())["hooks"]["Stop"]
    assert [e["hooks"][0]["command"] for e in stop] == ["my-own-stop", "/x/es-hook codex stop"]


def test_tracked_files_are_never_changed(brain):
    folder = brain.repo / ".codex"
    folder.mkdir()
    (folder / "config.toml").write_text('model = "team"\n')
    git(brain.repo, "add", ".codex/config.toml")
    git(brain.repo, "commit", "-qm", "team config")
    result = codex_setup.setup_codex(brain.ctx, Path("/x/es-hook"), Path("/x/es-mcp"))
    assert (folder / "config.toml").read_text() == 'model = "team"\n'
    assert [p.name for p, _ in result.skipped] == ["config.toml"]
    assert "[mcp_servers.brain]" in result.skipped[0][1]
    assert git(brain.repo, "status", "--porcelain") == ""


def test_cli_approve_and_list(brain, monkeypatch):
    monkeypatch.chdir(brain.repo)
    out = CliRunner().invoke(cli, ["approve", "shop.api.routes.get_offer", "--minutes", "5"])
    assert out.exit_code == 0 and "approved one edit of shop.api.routes.get_offer" in out.output
    listed = CliRunner().invoke(cli, ["approve", "--list"])
    assert "shop.api.routes.get_offer" in listed.output and "active" in listed.output
    bad = CliRunner().invoke(cli, ["approve", "shop.nope"])
    assert bad.exit_code == 2


def test_cli_setup_codex_and_cx(brain, monkeypatch):
    monkeypatch.chdir(brain.repo)
    result = CliRunner().invoke(cli, ["setup", "codex"])
    assert result.exit_code == 0 and "/hooks" in result.output
    calls = []
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr("os.execvp", lambda prog, argv: calls.append(argv))
    assert CliRunner().invoke(cli, ["cx", "--model", "m"]).exit_code == 0
    assert calls == [["codex", "--model", "m"]]


def test_codex_hook_as_subprocess(brain):
    set_flag(brain.ctx, "shop.api.routes.get_offer", "red", "public offer endpoint", "cli")
    proc = subprocess.run(
        [str(ES_HOOK), "codex", "pre-edit"],
        input=json.dumps(payload(brain.repo, "red.patch")),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0
    assert json.loads(proc.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
