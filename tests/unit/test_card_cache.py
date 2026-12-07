import pytest

from esworkflow import sessions
from esworkflow.cards import cache
from esworkflow.cards.card import build_card
from esworkflow.graph import query
from esworkflow.graph.index import index_files
from esworkflow.guard import flags, rules
from esworkflow.memory import lessons, mistakes, notes

APR = "shop.pricing.rules.apply_pricing_rules"


@pytest.fixture
def sess(brain):
    return sessions.touch(brain.ctx, "s", "claude")


def card(brain, node_id=APR, detail="full"):
    return cache.get(brain.ctx, node_id, detail).text


def test_cache_hit_and_miss(brain):
    first, hit1 = cache.get_with_status(brain.ctx, APR)
    second, hit2 = cache.get_with_status(brain.ctx, APR)
    assert (hit1, hit2) == (False, True) and first == second


def test_deleting_the_cache_changes_no_card(brain, sess):
    flags.set_flag(brain.ctx, "shop.api.routes.get_offer", "red", "endpoint", "cli")
    notes.add_note(brain.ctx, "a fact", "stated", [APR], session=sess)
    mistakes.log_mistake(
        brain.ctx, "other", "a slip", "", ["shop.utils.clamp"], detected_by="self", session=sess
    )
    ids = query.all_current_ids(brain.ctx)
    before = {(n, d): card(brain, n, d) for n in ids for d in ("full", "brief")}
    cache.invalidate_all(brain.ctx)
    after = {(n, d): card(brain, n, d) for n in ids for d in ("full", "brief")}
    assert before == after
    fresh = {(n, d): build_card(brain.ctx, n, d).text for n in ids for d in ("full", "brief")}
    assert fresh == before


def test_flag_change_shows_on_node_children_and_callers(brain):
    model = "shop.pricing.model.PriceModel"
    card(brain, model + ".predict")
    card(brain, model + "._features")
    card(brain, "shop.utils.clamp", "brief")
    flags.set_flag(brain.ctx, model, "orange", "model contract", "cli")
    assert "flag: orange (model contract, set on" in card(brain, model + ".predict")
    assert f"flagged: {model}.predict [orange]" in card(brain, model + "._features")
    flags.set_flag(brain.ctx, "shop.utils.clamp", "watch", "noisy", "cli")
    assert "flag=watch" in card(brain, "shop.utils.clamp", "brief")
    flags.remove_flag(brain.ctx, model)
    assert "flag:" not in card(brain, model + ".predict")


def test_note_shows_on_node_and_children(brain, sess):
    card(brain, "shop.pricing.model.PriceModel.predict")
    notes.add_note(
        brain.ctx, "class fact", "stated", ["shop.pricing.model.PriceModel"], session=sess
    )
    assert "class fact" in card(brain, "shop.pricing.model.PriceModel.predict")
    notes.retire(brain.ctx, "n-0001")
    assert "class fact" not in card(brain, "shop.pricing.model.PriceModel.predict")


def test_mistake_shows_on_node_and_neighbours(brain, sess):
    card(brain)
    card(brain, "shop.api.routes.get_offer")
    mistakes.log_mistake(
        brain.ctx, "other", "slip here", "", [APR], detected_by="self", session=sess
    )
    assert "slip here" in card(brain)
    assert "slip here" in card(brain, "shop.api.routes.get_offer")
    assert "mistakes=1" in card(brain, APR, "brief")


def test_rule_changes_show_everywhere(brain):
    card(brain)
    rule_id = rules.add_rule(
        brain.ctx, "prices stay positive", "review", {"nodes": ["shop.pricing.rules"]}
    )
    assert "invariants: prices stay positive" in card(brain)
    rules.remove_rule(brain.ctx, rule_id)
    assert "invariants" not in card(brain)


def test_accepted_lesson_shows_as_invariant(brain, sess):
    for _ in range(3):
        mistakes.log_mistake(
            brain.ctx,
            "missed_caller",
            "Callers move together.",
            "",
            [APR],
            detected_by="self",
            session=sess,
        )
    card(brain)
    lessons.accept(brain.ctx, "L-01")
    assert "invariants: Callers move together." in card(brain)


def test_new_caller_updates_callee_card(brain):
    assert "callers: 1" in card(brain, "shop.utils.clamp")
    path = brain.repo / "apps/shop/shop/api/routes.py"
    path.write_text(path.read_text() + "\n\ndef extra():\n    return clamp(1, 0, 2)\n")
    path.write_text(
        path.read_text().replace(
            "from shop.utils import traced", "from shop.utils import clamp, traced"
        )
    )
    index_files(brain.ctx, ["apps/shop/shop/api/routes.py"])
    assert "callers: 2" in card(brain, "shop.utils.clamp")


def test_hook_log_counts_cache_hits(brain, sess):
    from esworkflow.guard import gates

    flags.set_flag(brain.ctx, APR, "orange", "money", "cli")
    req = gates.EditRequest(
        "s-a",
        "claude",
        brain.repo,
        str(brain.repo / "apps/shop/shop/pricing/rules.py"),
        "    floor = _segment_floor(segment)",
        True,
    )
    gates.pre_edit(brain.ctx, req)
    req.session_id = "s-b"
    gates.pre_edit(brain.ctx, req)
    rows = brain.db.execute("SELECT cards, cache_hits FROM hook_log ORDER BY id").fetchall()
    assert [(r["cards"], r["cache_hits"]) for r in rows][-2:] == [(1, 0), (1, 1)]
