import json
from pathlib import Path

import pytest

from esworkflow import sessions
from esworkflow.guard import gates
from esworkflow.hooks import claude
from esworkflow.hooks.main import run
from esworkflow.memory import handoff, mistakes
from esworkflow.review import review

RULES = "apps/shop/shop/pricing/rules.py"


def edit(brain, session_id, old="price = region_adj(price, region)", new=None):
    path = brain.repo / RULES
    path.write_text(path.read_text().replace(old, new or old + " * 1"))
    gates.post_edit(
        brain.ctx, gates.EditRequest(session_id, "claude", brain.repo, str(path), None, True)
    )


def stop(brain, sid="s1", active=False):
    return gates.stop(brain.ctx, sid, "claude", brain.repo, active, "last words")


def test_stop_allows_without_changes(brain):
    assert stop(brain).action == "allow"


def test_stop_blocks_until_review_then_again_after_edit(brain):
    sessions.touch(brain.ctx, "s1", "claude")
    edit(brain, "s1")
    first = stop(brain)
    assert first.action == "block" and first.reason == gates.STOP_REASON
    assert sessions.get(brain.ctx, "s1").last_message == "last words"
    review.review_submit(brain.ctx, sessions.get(brain.ctx, "s1"), [], [], [], [])
    assert stop(brain).action == "allow"
    edit(brain, "s1", "return SEGMENT_FLOORS[segment]", "return 3.0")
    assert stop(brain).action == "block"


def test_stop_gives_up_after_two_blocks(brain):
    sessions.touch(brain.ctx, "s1", "claude")
    edit(brain, "s1")
    assert stop(brain).action == "block"
    assert stop(brain, active=True).action == "block"
    third = stop(brain, active=True)
    assert third.action == "allow"
    logged = mistakes.list_mistakes(brain.ctx)
    assert [(m.kind, m.what, m.detected_by) for m in logged] == [
        ("other", "session ended without a review", "check")
    ]
    own = handoff.own_latest(brain.ctx, "s1")
    assert own.mechanical and own.in_progress == "last words"
    assert stop(brain, active=True).action == "allow"
    assert len(mistakes.list_mistakes(brain.ctx)) == 1


def test_session_start_returns_handoff_of_other_provider(brain):
    codex = sessions.touch(brain.ctx, "cx-1", "codex")
    handoff.write_handoff(
        brain.ctx, codex, goal="lower floors", done=["a"], next=["b"], resume_cmd="pytest"
    )
    context = gates.session_start(brain.ctx, "cc-1", "claude", brain.repo, "startup")
    lines = context.splitlines()
    assert lines[0].startswith("Brain handoff from the previous session (codex, ")
    assert lines[0].endswith("branch main):")
    assert lines[1:] == ["goal: lower floors", "done: a", "next: b", "resume: pytest"]
    assert gates.session_start(brain.ctx, "cx-1", "codex", brain.repo, "startup") is None


def test_session_start_after_compact_uses_own_handoff(brain):
    own = sessions.touch(brain.ctx, "cc-1", "claude")
    other = sessions.touch(brain.ctx, "cx-1", "codex")
    handoff.write_handoff(brain.ctx, own, goal="mine")
    handoff.write_handoff(brain.ctx, other, goal="theirs")
    context = gates.session_start(brain.ctx, "cc-1", "claude", brain.repo, "compact")
    assert "goal: mine" in context


def test_session_start_budget(brain):
    s = sessions.touch(brain.ctx, "x", "codex")
    handoff.write_handoff(brain.ctx, s, goal="g", done=["word " * 60] * 3)
    context = gates.session_start(brain.ctx, "y", "claude", brain.repo, "startup")
    assert gates.tokens(context) <= 400


def test_session_end_and_pre_compact(brain):
    sessions.touch(brain.ctx, "s1", "claude")
    edit(brain, "s1")
    gates.pre_compact(brain.ctx, "s1", "claude", brain.repo)
    assert handoff.own_latest(brain.ctx, "s1").mechanical
    gates.session_end(brain.ctx, "s1", "claude", brain.repo)
    assert sessions.get(brain.ctx, "s1").ended_at
    assert brain.db.execute("SELECT count(*) FROM episodes").fetchone()[0] == 1
    assert brain.db.execute("SELECT count(*) FROM handoffs").fetchone()[0] == 1


def test_session_end_writes_mechanical_handoff_when_none(brain):
    sessions.touch(brain.ctx, "s1", "claude")
    edit(brain, "s1")
    gates.session_end(brain.ctx, "s1", "claude", brain.repo)
    assert handoff.own_latest(brain.ctx, "s1").mechanical
    sessions.touch(brain.ctx, "s2", "claude")
    gates.session_end(brain.ctx, "s2", "claude", brain.repo)  # no changes: no handoff
    assert handoff.own_latest(brain.ctx, "s2") is None


def test_adapter_shapes():
    assert claude.render_stop(gates.StopDecision("block", "why")) == {
        "decision": "block",
        "reason": "why",
    }
    assert claude.render_stop(gates.StopDecision("allow")) is None
    assert claude.render_session_start("ctx") == {
        "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": "ctx"}
    }
    assert claude.render_session_start(None) is None


@pytest.mark.parametrize("event", ["session-start", "stop", "session-end", "pre-compact"])
def test_hook_entry_point(brain, event):
    payload = {
        "session_id": "e2e",
        "cwd": str(brain.repo),
        "hook_event_name": event,
        "source": "startup",
        "stop_hook_active": False,
        "last_assistant_message": "done",
    }
    out = run(["claude", event], json.dumps(payload))
    assert out is None  # nothing to say for a fresh session without changes
    rows = brain.db.execute(
        "SELECT event, error FROM hook_log WHERE session_id = 'e2e' ORDER BY id"
    )
    assert [(r["event"], r["error"]) for r in rows] == [(event, None)]
    assert not (Path(brain.repo) / ".es/logs/hook-errors.log").exists()


def test_hook_entry_point_stop_blocks(brain):
    sessions.touch(brain.ctx, "s1", "claude")
    edit(brain, "s1")
    payload = {
        "session_id": "s1",
        "cwd": str(brain.repo),
        "stop_hook_active": False,
        "last_assistant_message": "done",
    }
    out = json.loads(run(["claude", "stop"], json.dumps(payload)))
    assert out == {"decision": "block", "reason": gates.STOP_REASON}


def test_session_start_keeps_the_handoff_when_vault_queueing_fails(brain, monkeypatch):
    def broken(ctx):
        raise OSError("database is locked")

    monkeypatch.setattr(gates, "_queue_vault_sync", broken)
    s = sessions.touch(brain.ctx, "cx-1", "codex")
    handoff.write_handoff(brain.ctx, s, goal="keep going")
    context = gates.session_start(brain.ctx, "cc-1", "claude", brain.repo, "startup")
    assert context and "goal: keep going" in context
    log = (brain.ctx.brain / "logs" / "hook-errors.log").read_text()
    assert "session-start vault sync" in log and "database is locked" in log
