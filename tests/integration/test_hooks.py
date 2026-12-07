import json
import subprocess
import sys
from pathlib import Path

from esworkflow.guard.flags import set_flag
from esworkflow.guard.gates import GateDecision
from esworkflow.hooks import claude

PAYLOADS = Path(__file__).resolve().parents[1] / "fixtures" / "payloads"
ES_HOOK = Path(sys.executable).parent / "es-hook"


def payload(name: str, repo: Path) -> dict:
    text = (PAYLOADS / name).read_text().replace("{repo}", str(repo))
    return json.loads(text)


def run_hook(event: str, data: dict | str, env=None) -> subprocess.CompletedProcess:
    stdin = data if isinstance(data, str) else json.dumps(data)
    return subprocess.run(
        [str(ES_HOOK), "claude", event],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=60,
        env=env,
    )


def test_adapter_edit_and_write_payloads(tmp_path):
    edit = claude.edit_request(payload("claude-pre-edit.json", tmp_path))
    assert edit.old_text == "    m = PriceModel()" and edit.can_ask
    assert edit.file_path.endswith("apps/shop/shop/api/routes.py")
    write = claude.edit_request(payload("claude-pre-write.json", tmp_path))
    assert write.old_text is None and write.session_id == "sess-write-1"
    replace_all = payload("claude-pre-edit.json", tmp_path)
    replace_all["tool_input"]["replace_all"] = True
    assert claude.edit_request(replace_all).old_text is None
    assert claude.edit_request({"tool_name": "Bash", "tool_input": {"command": "ls"}}) is None


def test_adapter_output_shapes():
    ask = claude.render("pre-edit", GateDecision("ask", "Red flag on x: y.", None, ["x"]))
    assert ask == {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": "Red flag on x: y.",
        }
    }
    deny = claude.render("pre-edit", GateDecision("deny", "r-000: no", None, []))
    assert deny["hookSpecificOutput"]["permissionDecision"] == "deny"
    allow = claude.render("pre-edit", GateDecision("allow", None, "[node] x", ["x"]))
    assert allow == {
        "hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "[node] x"}
    }
    assert "permissionDecision" not in allow["hookSpecificOutput"]
    assert claude.render("pre-edit", GateDecision("allow", None, None, [])) is None
    post = claude.render("post-edit", GateDecision("allow", None, "Changed: x.", ["x"]))
    assert post == {
        "hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "Changed: x."}
    }
    big = claude.render("post-edit", GateDecision("allow", None, "x" * 20_000, []))
    assert len(big["hookSpecificOutput"]["additionalContext"]) <= 9_500


def test_hook_end_to_end_red_flag(brain):
    set_flag(brain.ctx, "shop.api.routes.get_offer", "red", "public offer endpoint", "cli")
    result = run_hook("pre-edit", payload("claude-pre-edit.json", brain.repo))
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout)
    assert out == {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": (
                "Red flag on shop.api.routes.get_offer: public offer endpoint."
            ),
        }
    }


def test_hook_end_to_end_allow_prints_nothing(brain):
    result = run_hook("pre-edit", payload("claude-pre-write.json", brain.repo))
    assert result.returncode == 0 and result.stdout == ""


def test_hook_end_to_end_post_edit(brain):
    set_flag(brain.ctx, "shop.api.routes.get_offer", "red", "public offer endpoint", "cli")
    rules = brain.repo / "apps/shop/shop/pricing/rules.py"
    rules.write_text(
        rules.read_text().replace(
            "    floor = _segment_floor(segment)", "    floor = _segment_floor(segment) + 0"
        )
    )
    result = run_hook("post-edit", payload("claude-post-edit.json", brain.repo))
    assert result.returncode == 0, result.stderr
    context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
    assert "shop.api.routes.get_offer [red: public offer endpoint]" in context


def test_hook_without_brain_prints_nothing(sample_repo, tmp_path):
    for cwd in (sample_repo, tmp_path):
        result = run_hook("pre-edit", payload("claude-pre-edit.json", cwd))
        assert result.returncode == 0 and result.stdout == "" and result.stderr == ""
    assert not (sample_repo / ".es").exists()


def test_hook_bad_input_fails_open(brain):
    for args, stdin in ((["claude", "pre-edit"], "not json"), (["nope", "x"], "{}")):
        result = subprocess.run(
            [str(ES_HOOK), *args], input=stdin, capture_output=True, text=True, timeout=60
        )
        assert result.returncode == 0 and result.stdout == ""


def test_hook_error_fails_open_and_logs(brain):
    db_file = brain.repo / ".es" / "brain.db"
    brain.db.close()
    for extra in ("-wal", "-shm"):
        Path(str(db_file) + extra).unlink(missing_ok=True)
    db_file.write_bytes(b"this is not a database" * 100)
    result = run_hook("pre-edit", payload("claude-pre-edit.json", brain.repo))
    assert result.returncode == 0 and result.stdout == ""
    log = (brain.repo / ".es" / "logs" / "hook-errors.log").read_text()
    assert "Traceback" in log and "DatabaseError" in log


def test_hook_debug_payload(brain, monkeypatch):
    import os

    env = {**os.environ, "ES_HOOK_DEBUG": "1"}
    run_hook("pre-edit", payload("claude-pre-write.json", brain.repo), env=env)
    files = list((brain.repo / ".es" / "logs" / "payloads").glob("pre-edit-*.json"))
    assert len(files) == 1 and "sess-write-1" in files[0].read_text()
