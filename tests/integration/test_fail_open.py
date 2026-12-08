"""Fail-open audit (sprint 4 step 7.5): an exception anywhere on a hook path gives exit code 0,
no output, and a logged error."""

import io
import json
import sys

import pytest

from esworkflow.guard import gates
from esworkflow.hooks import main as hook_main

RULES = "apps/shop/shop/pricing/rules.py"
GATES = {
    "pre-edit": "pre_edit",
    "post-edit": "post_edit",
    "session-start": "session_start",
    "stop": "stop",
    "session-end": "session_end",
    "pre-compact": "pre_compact",
}
CODEX_PATCH = (
    "*** Begin Patch\n*** Update File: " + RULES + "\n@@\n-    floor = _segment_floor(segment)\n"
    "+    floor = _segment_floor(segment)\n*** End Patch\n"
)


def payload(repo, provider, event):
    data = {"session_id": f"fo-{provider}-{event}", "cwd": str(repo)}
    if event in ("pre-edit", "post-edit"):
        if provider == "claude":
            data["tool_name"] = "Edit"
            data["tool_input"] = {
                "file_path": str(repo / RULES),
                "old_string": "    floor = _segment_floor(segment)",
                "replace_all": False,
            }
        else:
            data["tool_name"] = "apply_patch"
            data["tool_input"] = {"command": CODEX_PATCH}
    return json.dumps(data)


def boom(*args, **kwargs):
    raise RuntimeError("injected")


def run_main(monkeypatch, argv, stdin):
    monkeypatch.setattr(sys, "argv", ["es-hook", *argv])
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    with pytest.raises(SystemExit) as exit_info:
        hook_main.main()
    return exit_info.value.code, out.getvalue()


@pytest.mark.parametrize("provider", ["claude", "codex"])
@pytest.mark.parametrize("event", list(GATES))
def test_exception_in_gate_fails_open(brain, monkeypatch, provider, event):
    monkeypatch.setattr(gates, GATES[event], boom)
    code, out = run_main(monkeypatch, [provider, event], payload(brain.repo, provider, event))
    assert code == 0 and out == ""
    row = brain.db.execute(
        "SELECT error FROM hook_log WHERE session_id = ? AND error IS NOT NULL",
        (f"fo-{provider}-{event}",),
    ).fetchone()
    assert row is not None and "RuntimeError: injected" in row["error"]
    log = (brain.repo / ".es" / "logs" / "hook-errors.log").read_text()
    assert "injected" in log


@pytest.mark.parametrize("target", ["find_brain", "_adapter", "_run"])
def test_exception_before_the_gates_fails_open(brain, monkeypatch, target):
    monkeypatch.setattr(hook_main, target, boom)
    code, out = run_main(
        monkeypatch, ["claude", "pre-edit"], payload(brain.repo, "claude", "pre-edit")
    )
    assert code == 0 and out == ""


def test_broken_stdout_fails_open(brain, monkeypatch):
    monkeypatch.setattr(hook_main, "run", lambda argv, stdin: '{"x": 1}')

    class Broken(io.StringIO):
        def write(self, text):
            raise BrokenPipeError

    monkeypatch.setattr(sys, "argv", ["es-hook", "claude", "stop"])
    monkeypatch.setattr(sys, "stdin", io.StringIO("{}"))
    monkeypatch.setattr(sys, "stdout", Broken())
    with pytest.raises(SystemExit) as exit_info:
        hook_main.main()
    assert exit_info.value.code == 0


def test_bad_input_fails_open(brain, monkeypatch):
    for argv, stdin in [
        (["claude", "pre-edit"], "not json"),
        (["claude", "pre-edit"], "[1, 2]"),
        (["nobody", "pre-edit"], "{}"),
        (["claude"], "{}"),
    ]:
        assert run_main(monkeypatch, argv, stdin) == (0, "")
