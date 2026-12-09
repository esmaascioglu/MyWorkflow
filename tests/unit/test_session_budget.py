"""Session budget for hook context and `es check --context` (sprint 4 step 3)."""

import dataclasses
import json

from click.testing import CliRunner

from esworkflow import sessions
from esworkflow.cards import budget, usage
from esworkflow.cli import cli
from esworkflow.guard import gates
from esworkflow.guard.flags import set_flag
from esworkflow.timeutil import utc_now

APR = "shop.pricing.rules.apply_pricing_rules"
ROUTES = "apps/shop/shop/api/routes.py"


def spend(ctx, session_id, n_tokens, event="pre-edit"):
    ctx.conn.execute(
        "INSERT INTO hook_log(session_id, provider, event, tokens_added, ms, created_at) "
        "VALUES (?, 'claude', ?, ?, 1.0, ?)",
        (session_id, event, n_tokens, utc_now()),
    )


def test_config_defaults_and_override(brain):
    cfg = brain.ctx.config
    assert cfg.context_window_tokens == 200_000 and cfg.session_share == 0.05
    assert cfg.session_budget_tokens == 10_000
    raw = {**cfg.raw, "cards": {"context_window_tokens": 100_000, "session_share": 0.1}}
    assert dataclasses.replace(cfg, raw=raw).session_budget_tokens == 10_000


def test_session_at_budget_gets_brief_cards(brain):
    ctx = brain.ctx
    set_flag(ctx, APR, "orange", "pricing-critical", "cli")
    sessions.touch(ctx, "fresh", "claude")
    sessions.touch(ctx, "spent", "claude")
    fresh = budget.cards_for_edit(ctx, "fresh", [APR], [])
    assert [c.detail for c in fresh.cards] == ["full"] and not fresh.over_session_budget
    spend(ctx, "spent", 9_999)
    below = budget.cards_for_edit(ctx, "spent", [APR], [])
    assert [c.detail for c in below.cards] == ["full"]
    spend(ctx, "spent", 1)
    sessions.touch(ctx, "spent2", "claude")
    spend(ctx, "spent2", 10_000)
    at = budget.cards_for_edit(ctx, "spent2", [APR], [])
    assert at.over_session_budget and [c.detail for c in at.cards] == ["brief"]


def test_red_flag_still_stops_the_edit_over_budget(brain):
    ctx = brain.ctx
    set_flag(ctx, "shop.api.routes.get_offer", "red", "public offer endpoint", "cli")
    sessions.touch(ctx, "s1", "claude")
    spend(ctx, "s1", 50_000)
    req = gates.EditRequest(
        "s1", "claude", brain.repo, str(brain.repo / ROUTES), "    m = PriceModel()", True
    )
    d = gates.pre_edit(ctx, req)
    assert d.action == "ask"
    assert d.reason == "Red flag on shop.api.routes.get_offer: public offer endpoint."
    deny = gates.pre_edit(ctx, dataclasses.replace(req, can_ask=False))
    assert deny.action == "deny"


def test_context_report(brain, monkeypatch):
    ctx = brain.ctx
    set_flag(ctx, APR, "orange", "pricing-critical", "cli")
    set_flag(ctx, "shop.utils.clamp", "watch", "noisy", "cli")
    sessions.touch(ctx, "ctx-1", "claude")
    budget.cards_for_edit(ctx, "ctx-1", [APR], ["shop.utils.clamp"])
    spend(ctx, "ctx-1", 300)
    spend(ctx, "ctx-1", 200)
    spend(ctx, "ctx-1", 50, event="session-start")
    report = usage.context_report(ctx)
    assert report["session_id"] == "ctx-1"
    assert report["tokens_added"] == 550
    assert report["by_event"] == [
        {"event": "pre-edit", "calls": 2, "tokens": 500},
        {"event": "session-start", "calls": 1, "tokens": 50},
    ]
    assert (report["full_cards"], report["brief_cards"]) == (1, 1)
    assert report["budget_tokens"] == 10_000 and report["budget_share_used"] == 0.055
    assert [c["node_id"] for c in report["largest_cards"]] == [APR, "shop.utils.clamp"]
    assert report["largest_cards"][0]["detail"] == "full"
    monkeypatch.chdir(brain.repo)
    out = CliRunner().invoke(cli, ["check", "--context", "--session", "ctx-1"])
    assert out.exit_code == 0, out.output
    assert "550 tokens added" in out.output and "6% used" in out.output
    assert "1 full, 1 brief" in out.output
    as_json = CliRunner().invoke(cli, ["check", "--context", "--json"])
    assert json.loads(as_json.output)["session_id"] == "ctx-1"
    missing = CliRunner().invoke(cli, ["check", "--context", "--session", "nope"])
    assert missing.exit_code != 0 and "no session nope" in missing.output


def test_context_report_without_sessions(brain, monkeypatch):
    monkeypatch.chdir(brain.repo)
    out = CliRunner().invoke(cli, ["check", "--context"])
    assert out.exit_code != 0 and "no session recorded yet" in out.output


def test_context_report_counts_cards_sent_before_0_1_0(brain):
    """Acceptance (sprint 4): rows written before migration 004 have no detail or tokens; they
    were counted as neither full nor brief, so a session with a card showed none."""
    ctx = brain.ctx
    sessions.touch(ctx, "old-1", "claude")
    ctx.conn.execute(
        "INSERT INTO session_cards(session_id, node_id, card_hash) VALUES ('old-1', ?, 'h')", (APR,)
    )
    report = usage.context_report(ctx, "old-1")
    assert (report["full_cards"], report["brief_cards"], report["unrecorded_cards"]) == (0, 0, 1)
    assert report["largest_cards"] == []
    assert "0 full, 0 brief, 1 of unrecorded size" in usage.render(report)
    sessions.touch(ctx, "new-1", "claude")
    assert "unrecorded" not in usage.render(usage.context_report(ctx, "new-1"))
