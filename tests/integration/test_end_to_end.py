"""Sprint 2 step 14: a task started in Claude Code continues in Codex from the handoff."""

import json
from pathlib import Path

from esworkflow.guard import approvals
from esworkflow.guard.flags import set_flag
from esworkflow.hooks.main import run
from esworkflow.mcp import tools

FIX = Path(__file__).resolve().parents[1] / "fixtures"
APR = "shop.pricing.rules.apply_pricing_rules"
RULES = "apps/shop/shop/pricing/rules.py"


def hook(provider, event, payload):
    out = run([provider, event], json.dumps(payload))
    return json.loads(out) if out else None


def test_claude_then_codex(brain, monkeypatch):
    repo = brain.repo
    monkeypatch.chdir(repo)
    set_flag(brain.ctx, "shop.api.routes.get_offer", "orange", "public offer endpoint", "cli")
    set_flag(brain.ctx, APR, "orange", "pricing-critical", "cli")

    # ---- session A: Claude Code ----
    a = {"session_id": "A", "cwd": str(repo)}
    assert hook("claude", "session-start", {**a, "source": "startup"}) is None
    edit = {
        **a,
        "tool_name": "Edit",
        "tool_input": {
            "file_path": str(repo / RULES),
            "old_string": "    floor = _segment_floor(segment)",
            "new_string": "    floor = _segment_floor(segment) * 1.0",
            "replace_all": False,
        },
    }
    pre = hook("claude", "pre-edit", edit)
    assert pre["hookSpecificOutput"]["additionalContext"].startswith(f"[node] {APR}")
    path = repo / RULES
    path.write_text(
        path.read_text().replace(
            "    floor = _segment_floor(segment)", "    floor = _segment_floor(segment) * 1.0"
        )
    )
    post = hook("claude", "post-edit", edit)
    assert (
        "shop.api.routes.get_offer [orange: public offer endpoint]"
        in (post["hookSpecificOutput"]["additionalContext"])
    )

    monkeypatch.setenv("ES_PROVIDER", "claude")
    monkeypatch.setenv("ES_SESSION_ID", "A")
    assert tools.call(
        "note_add",
        text="segment floors are applied before rounding",
        kind="inferred",
        node_ids=[APR],
    ) == {"id": "n-0001"}
    blocked = hook(
        "claude", "stop", {**a, "stop_hook_active": False, "last_assistant_message": "done"}
    )
    assert blocked["decision"] == "block"
    packet = tools.call("review_start")
    assert [c["node_id"] for c in packet["changed_nodes"]] == [APR]
    assert "shop.api.routes.get_offer" in {x["node_id"] for x in packet["affected_nodes"]}
    submitted = tools.call(
        "review_submit",
        items=[],
        tests_run=[{"id": packet["tests"][0]["id"], "passed": True}],
        skipped=[],
        mistakes=[
            {"kind": "missed_caller", "what": "did not check get_offer first", "node_ids": [APR]}
        ],
    )
    assert submitted["mistakes_logged"] == ["m-0001"]
    written = tools.call(
        "handoff_write",
        goal="make floors multiplicative",
        done=["changed apply_pricing_rules"],
        next=["update get_offer"],
        resume_cmd="git diff",
    )
    assert written["id"] == 1
    assert (
        hook("claude", "stop", {**a, "stop_hook_active": False, "last_assistant_message": "done"})
        is None
    )
    assert hook("claude", "session-end", a) is None

    # ---- between the sessions the developer raises the flag on the endpoint ----
    set_flag(brain.ctx, "shop.api.routes.get_offer", "red", "public offer endpoint", "cli")

    # ---- session B: Codex ----
    monkeypatch.setenv("ES_PROVIDER", "codex")
    monkeypatch.setenv("ES_SESSION_ID", "B")
    b = {"session_id": "B", "cwd": str(repo)}
    start = hook("codex", "session-start", {**b, "source": "startup"})
    context = start["hookSpecificOutput"]["additionalContext"]
    assert context.startswith('This repository has a brain MCP server named "brain".')
    assert "Brain handoff from the previous session (claude," in context
    assert "goal: make floors multiplicative" in context
    card = tools.call("node_card", target=APR)["cards"][0]["text"]
    assert "segment floors are applied before rounding" in card
    assert "m-0001" in card and "did not check get_offer first" in card

    patch = (FIX / "patches" / "red.patch").read_text()
    payload = {**b, "tool_name": "apply_patch", "tool_input": {"command": patch}}
    denied = hook("codex", "pre-edit", payload)
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert (
        "es approve shop.api.routes.get_offer"
        in (denied["hookSpecificOutput"]["permissionDecisionReason"])
    )
    approvals.grant(brain.ctx, "shop.api.routes.get_offer")
    allowed = hook("codex", "pre-edit", payload)
    assert "permissionDecision" not in (allowed or {}).get("hookSpecificOutput", {})

    # ---- generated files ----
    vault = repo / ".es" / "vault"
    mistakes_md = (vault / "95-Memory" / "past-mistakes.md").read_text()
    assert "### m-0001" in mistakes_md and "did not check get_offer first" in mistakes_md
    handoff_md = (vault / "90-Sessions" / "handoff.md").read_text()
    assert "make floors multiplicative" in handoff_md and "Provider: claude" in handoff_md
    row = brain.db.execute("SELECT consumed_by FROM handoffs WHERE id = 1").fetchone()
    assert row[0] == "B"
