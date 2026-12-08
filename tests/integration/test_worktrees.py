"""Hardening (sprint 4 step 7.2): a linked worktree on a feature branch shares the brain."""

import json

from esworkflow import sessions
from esworkflow.brain import open_ctx
from esworkflow.hooks.main import run
from esworkflow.memory import handoff
from tests.conftest import git

RULES = "apps/shop/shop/pricing/rules.py"
NODE = "shop.pricing.rules._segment_floor"


def current_text(conn, branch, node_id):
    row = conn.execute(
        "SELECT text FROM node_versions WHERE branch = ? AND node_id = ? AND valid_to IS NULL",
        (branch, node_id),
    ).fetchone()
    return row["text"] if row else None


def test_linked_worktree(brain, tmp_path, monkeypatch):
    wt = tmp_path / "wt"
    git(brain.repo, "worktree", "add", "-q", "-b", "feature", str(wt))
    main_before = current_text(brain.db, "main", NODE)
    path = wt / RULES
    old = "    return SEGMENT_FLOORS[segment]"
    payload = {
        "session_id": "wt-1",
        "cwd": str(wt),
        "tool_name": "Edit",
        "tool_input": {"file_path": str(path), "old_string": old, "replace_all": False},
    }
    monkeypatch.chdir(wt)
    run(["claude", "pre-edit"], json.dumps(payload))  # finds the brain through the .git file
    path.write_text(path.read_text().replace(old, "    return 0.0"))
    run(["claude", "post-edit"], json.dumps(payload))

    rows = brain.db.execute(
        "SELECT event, error FROM hook_log WHERE session_id = 'wt-1' ORDER BY id"
    ).fetchall()
    assert [(r["event"], r["error"]) for r in rows] == [("pre-edit", None), ("post-edit", None)]
    session = brain.db.execute("SELECT branch FROM sessions WHERE id = 'wt-1'").fetchone()
    assert session["branch"] == "feature"
    changed = brain.db.execute(
        "SELECT node_id FROM session_changes WHERE session_id = 'wt-1'"
    ).fetchall()
    assert [r["node_id"] for r in changed] == [NODE]
    assert "return 0.0" in current_text(brain.db, "feature", NODE)
    assert current_text(brain.db, "main", NODE) == main_before  # main is not touched
    assert not (wt / ".es").exists()

    wctx = open_ctx(wt)
    try:
        session_obj = sessions.touch(wctx, "wt-1", "claude", wt)
        handoff.write_handoff(wctx, session_obj, goal="floors on the feature branch")
    finally:
        wctx.close()
    found = handoff.latest(open_ctx(brain.repo))
    assert found.goal == "floors on the feature branch" and found.branch == "feature"
    seed = brain.db.execute(
        "SELECT author FROM snapshots WHERE branch = 'feature' AND kind = 'seed'"
    ).fetchone()
    assert seed["author"] == "seeded from main"
    assert git(brain.repo, "status", "--porcelain") == ""
