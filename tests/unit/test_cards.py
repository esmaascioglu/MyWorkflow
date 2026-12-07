from pathlib import Path

import pytest

from esworkflow import sessions
from esworkflow.cards import budget, cache
from esworkflow.cards.card import build_card
from esworkflow.graph.index import index_files
from esworkflow.guard.flags import set_flag
from esworkflow.guard.rules import add_rule
from esworkflow.memory import mistakes, notes
from esworkflow.tokens import tokens

GOLDEN = Path(__file__).resolve().parents[1] / "fixtures" / "cards"
APR = "shop.pricing.rules.apply_pricing_rules"
RULES = "apps/shop/shop/pricing/rules.py"


def known_state(brain):
    ctx = brain.ctx
    claude = sessions.touch(ctx, "sess-claude", "claude")
    codex = sessions.touch(ctx, "sess-codex", "codex")
    path = brain.repo / RULES
    path.write_text(
        path.read_text().replace(
            "price = region_adj(price, region)", "price = region_adj(price, region) * 1"
        )
    )
    index_files(ctx, [RULES], session_id=claude.id)
    set_flag(ctx, APR, "orange", "pricing-critical", "cli")
    set_flag(ctx, "shop.api.routes.get_offer", "red", "public offer endpoint", "cli")
    add_rule(ctx, "offer_price <= predicted_price", "review", {"nodes": [APR]})
    mistakes.log_mistake(
        ctx,
        "missed_caller",
        "get_offer was not updated",
        "",
        [APR],
        detected_by="reviewer",
        session=codex,
    )
    notes.add_note(
        ctx, "region adjustment runs only when the flag is on", "stated", [APR], session=claude
    )
    conn = ctx.conn
    conn.execute("UPDATE mistakes SET created_at = '2026-12-02T10:00:00Z'")
    conn.execute("UPDATE notes SET created_at = '2026-12-03T10:00:00Z'")
    conn.execute(
        "UPDATE snapshots SET created_at = '2026-12-04T10:00:00Z' WHERE session_id = ?",
        (claude.id,),
    )
    cache.invalidate_all(ctx)


def test_full_card_golden(brain):
    known_state(brain)
    card = build_card(brain.ctx, APR)
    expected = (GOLDEN / "full.txt").read_text().rstrip("\n")
    assert card.text == expected
    assert card.tokens <= 500


def test_brief_card_golden(brain):
    known_state(brain)
    card = build_card(brain.ctx, APR, "brief")
    assert card.text == (GOLDEN / "brief.txt").read_text().rstrip("\n")


def test_card_stays_in_budget_and_keeps_flag_and_invariants(brain):
    ctx = brain.ctx
    s = sessions.touch(ctx, "s", "claude")
    set_flag(ctx, APR, "orange", "x" * 300, "cli")
    add_rule(ctx, "invariant one " + "y" * 200, "review", {"nodes": [APR]})
    add_rule(ctx, "invariant two", "review", {"nodes": ["shop.pricing.rules"]})
    for i in range(8):
        mistakes.log_mistake(
            ctx, "other", f"mistake {i} " + "z" * 390, "", [APR], detected_by="self", session=s
        )
        notes.add_note(ctx, f"note {i} " + "w" * 280, "inferred", [APR], session=s)
    card = build_card(ctx, APR)
    assert card.tokens <= 500
    lines = card.text.splitlines()
    assert lines[1].startswith("flag: orange (") and len(lines[1]) < 200
    assert "invariant one" in card.text and "invariant two" in card.text
    assert all(len(line) <= 220 for line in lines)


def test_budget_full_then_brief(brain, monkeypatch):
    ctx = brain.ctx
    s = sessions.touch(ctx, "s", "claude")
    nodes = [
        APR,
        "shop.pricing.rules.region_adj",
        "shop.pricing.rules._segment_floor",
        "shop.pricing.rules.adjust_all",
        "shop.utils.clamp",
        "shop.utils.load_plugin",
    ]
    for node_id in nodes:
        for i in range(3):
            notes.add_note(
                ctx, f"{node_id} fact {i} " + "v" * 250, "inferred", [node_id], session=s
            )
            mistakes.log_mistake(
                ctx,
                "other",
                f"{node_id} slip {i} " + "u" * 300,
                "",
                [node_id],
                detected_by="self",
                session=s,
            )
    result = budget.cards_for_edit(ctx, "s", nodes, [])
    details = [c.detail for c in result.cards]
    assert details[0] == "full" and "brief" in details
    assert details == sorted(details, key=lambda d: d != "full")
    full_tokens = sum(c.tokens for c in result.cards if c.detail == "full")
    assert full_tokens <= 1500
    assert len(result.text) <= 9500
    again = budget.cards_for_edit(ctx, "s", nodes, [])
    assert again.cards == [] and len(again.skipped) == len(nodes)


def test_no_card_without_knowledge(brain):
    result = budget.cards_for_edit(brain.ctx, "s", ["shop.utils.clamp"], [])
    assert result.cards == []


def test_watch_flag_gets_full_card(brain):
    set_flag(brain.ctx, "shop.utils.clamp", "watch", "noisy", "cli")
    result = budget.cards_for_edit(brain.ctx, "s", ["shop.utils.clamp"], [])
    assert [c.detail for c in result.cards] == ["full"]


@pytest.mark.parametrize("detail", ["full", "brief"])
def test_card_has_no_imperatives(brain, detail):
    known_state(brain)
    text = build_card(brain.ctx, APR, detail).text
    for word in ("Check ", "Do not", "Make sure", "You must"):
        assert word not in text
    assert tokens(text) > 0
