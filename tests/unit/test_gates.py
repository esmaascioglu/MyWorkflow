from pathlib import Path

from esworkflow.guard import gates
from esworkflow.guard.flags import set_flag

ROUTES = "apps/shop/shop/api/routes.py"
RULES = "apps/shop/shop/pricing/rules.py"


def req(brain, rel, old_text=None, *, can_ask=True, session="s1"):
    return gates.EditRequest(
        session_id=session,
        provider="claude",
        cwd=brain.repo,
        file_path=str(brain.repo / rel),
        old_text=old_text,
        can_ask=can_ask,
    )


def test_red_direct_asks(brain):
    set_flag(brain.ctx, "shop.api.routes.get_offer", "red", "public offer endpoint", "cli")
    d = gates.pre_edit(brain.ctx, req(brain, ROUTES, "    m = PriceModel()"))
    assert d.action == "ask"
    assert d.reason == "Red flag on shop.api.routes.get_offer: public offer endpoint."
    assert d.node_ids == ["shop.api.routes.get_offer"]


def test_red_direct_denies_without_prompt(brain):
    set_flag(brain.ctx, "shop.api.routes.get_offer", "red", "public offer endpoint", "cli")
    d = gates.pre_edit(brain.ctx, req(brain, ROUTES, "    m = PriceModel()", can_ask=False))
    assert d.action == "deny"
    assert (
        "Ask the developer. They can allow one edit with: es approve shop.api.routes.get_offer"
        in (d.reason)
    )


def test_red_through_caller(brain):
    set_flag(brain.ctx, "shop.api.routes.get_offer", "red", "public offer endpoint", "cli")
    d = gates.pre_edit(brain.ctx, req(brain, RULES, "    floor = _segment_floor(segment)"))
    assert d.action == "ask"
    assert d.reason.startswith("This edit affects red-flagged shop.api.routes.get_offer")
    assert d.node_ids == ["shop.pricing.rules.apply_pricing_rules"]


def test_red_on_class_applies_to_method(brain):
    set_flag(brain.ctx, "shop.pricing.model.PriceModel", "red", "model contract", "cli")
    d = gates.pre_edit(
        brain.ctx, req(brain, "apps/shop/shop/pricing/model.py", "        self.factor = 1.1")
    )
    assert d.action == "ask"
    assert "Red flag on shop.pricing.model.PriceModel.__init__" in d.reason
    assert "set on shop.pricing.model.PriceModel" in d.reason


def test_orange_direct_gives_card(brain):
    set_flag(brain.ctx, "shop.pricing.rules.apply_pricing_rules", "orange", "money", "cli")
    d = gates.pre_edit(brain.ctx, req(brain, RULES, "    floor = _segment_floor(segment)"))
    assert d.action == "allow" and d.reason is None
    assert d.context.startswith(
        "[node] shop.pricing.rules.apply_pricing_rules (function, 11 lines)"
    )
    assert "flag: orange (money)" in d.context
    assert "does: Apply the segment floor" in d.context
    assert "callers: 2" in d.context
    assert "tests: tests.pricing.test_rules.test_floor" in d.context


def test_orange_indirect_gives_brief_card(brain):
    set_flag(brain.ctx, "shop.utils.clamp", "orange", "shared helper", "cli")
    d = gates.pre_edit(brain.ctx, req(brain, RULES, "    floor = _segment_floor(segment)"))
    assert d.action == "allow"
    assert d.context == (
        "[node] shop.utils.clamp flag=orange callers=1 mistakes=0 (brain.node_card for details)"
    )


def test_no_flag_no_context(brain):
    d = gates.pre_edit(brain.ctx, req(brain, RULES, "    floor = _segment_floor(segment)"))
    assert d.action == "allow" and d.context is None and d.reason is None


def test_brain_folder_is_denied(brain):
    d = gates.pre_edit(brain.ctx, req(brain, ".es/vault/00-Home.md"))
    assert d.action == "deny" and d.reason.startswith("r-000:")


def test_outside_repo_is_denied(brain, tmp_path):
    r = req(brain, RULES)
    r.file_path = str(tmp_path / "elsewhere.py")
    d = gates.pre_edit(brain.ctx, r)
    assert d.action == "deny" and d.reason.startswith("r-001:")


def test_non_python_file_is_allowed(brain):
    set_flag(brain.ctx, "shop.api.routes.get_offer", "red", "public offer endpoint", "cli")
    d = gates.pre_edit(brain.ctx, req(brain, "README.md"))
    assert d.action == "allow" and d.context is None


def test_edit_in_unflagged_function_of_flagged_file(brain):
    set_flag(brain.ctx, "shop.api.routes.get_offer", "red", "public offer endpoint", "cli")
    d = gates.pre_edit(brain.ctx, req(brain, ROUTES, '    return {"status": "ok"}'))
    assert d.action == "allow" and d.context is None
    assert d.node_ids == ["shop.api.routes.health"]


def test_full_overwrite_touches_all_nodes(brain):
    set_flag(brain.ctx, "shop.api.routes.get_offer", "red", "public offer endpoint", "cli")
    d = gates.pre_edit(brain.ctx, req(brain, ROUTES, None))
    assert d.action == "ask"


def test_same_card_not_sent_twice(brain):
    set_flag(brain.ctx, "shop.pricing.rules.apply_pricing_rules", "orange", "money", "cli")
    r = req(brain, RULES, "    floor = _segment_floor(segment)")
    first = gates.pre_edit(brain.ctx, r)
    second = gates.pre_edit(brain.ctx, r)
    assert first.context and first.cards == 1
    assert second.context is None and second.cache_hits == 1
    other = gates.pre_edit(
        brain.ctx, req(brain, RULES, "    floor = _segment_floor(segment)", session="s2")
    )
    assert other.context


def test_hook_log_rows(brain):
    gates.pre_edit(brain.ctx, req(brain, ".es/x.md"))
    row = brain.db.execute("SELECT * FROM hook_log ORDER BY id DESC LIMIT 1").fetchone()
    assert row["event"] == "pre-edit" and row["decision"] == "deny" and row["ms"] >= 0
    assert brain.db.execute("SELECT count(*) FROM sessions WHERE id = 's1'").fetchone()[0] == 1


def test_post_edit_records_change_and_reports_flagged_caller(brain):
    set_flag(brain.ctx, "shop.api.routes.get_offer", "red", "public offer endpoint", "cli")
    path: Path = brain.repo / RULES
    path.write_text(
        path.read_text().replace(
            "price = region_adj(price, region)", "price = region_adj(price, region) * 1"
        )
    )
    d = gates.post_edit(brain.ctx, req(brain, RULES, session="s9"))
    assert d.action == "allow"
    assert d.context == (
        "Changed: shop.pricing.rules.apply_pricing_rules.\n"
        "Flagged code that depends on this change: shop.api.routes.get_offer "
        "[red: public offer endpoint].\n"
        "Check these before you continue."
    )
    rows = brain.db.execute("SELECT * FROM session_changes WHERE session_id = 's9'").fetchall()
    assert [(r["node_id"], r["change"]) for r in rows] == [
        ("shop.pricing.rules.apply_pricing_rules", "modified")
    ]
    snap = brain.db.execute("SELECT * FROM snapshots WHERE id = ?", (rows[0]["snapshot_id"],))
    assert snap.fetchone()["session_id"] == "s9"


def test_post_edit_without_flags_is_silent(brain):
    path: Path = brain.repo / RULES
    path.write_text(path.read_text().replace("return SEGMENT_FLOORS[segment]", "return 3.0"))
    d = gates.post_edit(brain.ctx, req(brain, RULES))
    assert d.context is None and d.node_ids == ["shop.pricing.rules._segment_floor"]


def test_post_context_budget():
    class Row:
        def __init__(self, i):
            self.node_id, self.flag, self.reason = f"pkg.mod.function_{i}", "red", "x" * 40

    text = gates._post_context([f"pkg.changed_{i}" for i in range(50)], [Row(i) for i in range(50)])
    assert gates.tokens(text) <= gates.POST_EDIT_BUDGET
    assert "more" in text and text.endswith("Check these before you continue.")
