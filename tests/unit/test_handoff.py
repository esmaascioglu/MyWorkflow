import json

import pytest

from esworkflow import sessions
from esworkflow.graph.index import index_files
from esworkflow.memory import MemoryInputError, episodes, handoff, mistakes

RULES = "apps/shop/shop/pricing/rules.py"


@pytest.fixture
def claude(brain):
    return sessions.touch(brain.ctx, "claude-1", "claude")


@pytest.fixture
def codex(brain):
    return sessions.touch(brain.ctx, "codex-1", "codex")


def edit(brain, session_id):
    path = brain.repo / RULES
    path.write_text(path.read_text().replace("return SEGMENT_FLOORS[segment]", "return 1.0"))
    report = index_files(brain.ctx, [RULES], session_id=session_id)
    for node_id in report.modified:
        brain.db.execute(
            "INSERT INTO session_changes(session_id, node_id, change, snapshot_id, created_at) "
            "VALUES (?, ?, 'modified', ?, 'now')",
            (session_id, node_id, report.snapshot_id),
        )


def test_write_and_read_across_providers(brain, claude, codex):
    edit(brain, claude.id)
    hid = handoff.write_handoff(
        brain.ctx,
        claude,
        goal="lower the segment floor",
        done=["changed _segment_floor"],
        in_progress="tests",
        next=["run tests"],
        decisions=["keep dict"],
        open_questions=["per region?"],
        resume_cmd="pytest apps/shop",
    )
    assert handoff.read_handoff(brain.ctx, claude) is None  # never its own
    got = handoff.read_handoff(brain.ctx, codex)
    assert got.id == hid and got.provider == "claude" and got.branch == "main"
    assert got.nodes == ["shop.pricing.rules._segment_floor"]
    assert got.commit_sha and got.consumed_by == "codex-1"
    row = brain.db.execute("SELECT consumed_by FROM handoffs WHERE id = ?", (hid,)).fetchone()
    assert row[0] == "codex-1"


def test_branch_preference(brain, claude, codex):
    handoff.write_handoff(brain.ctx, claude, goal="on main")
    other = sessions.touch(brain.ctx, "x", "claude")
    brain.db.execute("UPDATE sessions SET branch = 'feature' WHERE id = 'x'")
    handoff.write_handoff(brain.ctx, sessions.get(brain.ctx, "x"), goal="on feature")
    assert other
    assert handoff.read_handoff(brain.ctx, codex).goal == "on main"


def test_word_limit_and_secrets(brain, claude):
    with pytest.raises(MemoryInputError, match="201 words.*about 150"):
        handoff.write_handoff(brain.ctx, claude, goal="word " * 201)
    with pytest.raises(MemoryInputError, match="secret"):
        handoff.write_handoff(brain.ctx, claude, goal="x", resume_cmd="TOKEN=abcdefghijkl1")
    with pytest.raises(MemoryInputError, match="needs a goal"):
        handoff.write_handoff(brain.ctx, claude, goal=" ")


def test_mechanical_handoff(brain, claude):
    edit(brain, claude.id)
    brain.db.execute(
        "INSERT INTO reviews(session_id, provider, changed_nodes, affected_nodes, items, skipped, "
        "started_at) VALUES ('claude-1', 'claude', '[]', '[]', ?, ?, 'now')",
        (
            json.dumps([{"node_id": "a", "invariant": "b", "verdict": "cannot_tell"}]),
            json.dumps(["did not run slow tests"]),
        ),
    )
    hid = handoff.mechanical_handoff(brain.ctx, claude, "x" * 300)
    h = handoff.own_latest(brain.ctx, "claude-1")
    assert h.id == hid and h.mechanical and h.goal == handoff.MECHANICAL_GOAL
    assert h.done == ["shop.pricing.rules._segment_floor"]
    assert len(h.in_progress) == 200
    assert h.open_questions == ["a: b", "did not run slow tests"]
    assert h.resume_cmd == "git status && git diff --stat"
    assert not handoff.has_agent_handoff(brain.ctx, "claude-1")


def test_episode(brain, claude):
    edit(brain, claude.id)
    handoff.write_handoff(brain.ctx, claude, goal="lower the floor")
    mistakes.log_mistake(brain.ctx, "other", "slip", "", [], detected_by="self", session=claude)
    episodes.write_episode(brain.ctx, claude)
    episodes.write_episode(brain.ctx, claude)  # upsert
    rows = brain.db.execute("SELECT * FROM episodes").fetchall()
    assert len(rows) == 1
    assert rows[0]["summary"] == "lower the floor: changed 1 node in 1 file, 1 mistake logged"
    assert json.loads(rows[0]["files"]) == [RULES]
    chunk = brain.db.execute("SELECT text FROM chunks WHERE kind='episode'").fetchone()
    assert "lower the floor" in chunk[0]


def test_handoff_md(brain, claude):
    handoff.write_handoff(
        brain.ctx, claude, goal="lower the floor", next=["run tests"], resume_cmd="pytest"
    )
    text = (brain.repo / ".es/vault/90-Sessions/handoff.md").read_text()
    lines = text.splitlines()
    assert lines[0] == "# Handoff"
    assert "Session: `claude-1` · Provider: claude · Branch: `main`" in lines[2]
    assert "## Goal\n\nlower the floor" in text and "- run tests" in text and "`pytest`" in text
