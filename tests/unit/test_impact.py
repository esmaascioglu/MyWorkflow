import pytest

from esworkflow.graph import query
from esworkflow.graph.impact import impact
from esworkflow.timeutil import utc_now

RULES = "apps/shop/shop/pricing/rules.py"


def flag(conn, node_id, level, reason="because"):
    conn.execute(
        "INSERT INTO flags(node_id, level, reason, set_by, set_at) VALUES (?, ?, ?, 'test', ?)",
        (node_id, level, reason, utc_now()),
    )


def rows_by_id(result):
    return {r.node_id: r for r in result.rows}


def test_impact_of_file(brain):
    result = impact(brain.ctx, [RULES])
    rows = rows_by_id(result)
    assert rows["shop.pricing.rules.apply_pricing_rules"].distance == 0
    assert rows["shop.api.routes.get_offer"].distance == 1
    assert rows["shop.api.routes.get_offer"].direction == "caller"
    assert rows["tests.pricing.test_rules.test_floor"].distance == 1
    assert rows["tests.pricing.test_rules.test_region_adj"].distance == 1
    assert all(query.is_internal(r.node_id) for r in result.rows)
    assert "math.floor" not in rows


def test_impact_of_uncommitted_change(brain):
    path = brain.repo / RULES
    path.write_text(path.read_text().replace("price = region_adj(price, region)", "pass"))
    result = impact(brain.ctx, None)
    rows = rows_by_id(result)
    assert result.changed == ["shop.pricing.rules.apply_pricing_rules"]
    assert rows["shop.pricing.rules.apply_pricing_rules"].distance == 0
    assert rows["shop.pricing.rules.apply_pricing_rules"].direction == "changed"
    assert rows["shop.utils.clamp"].direction == "callee"
    assert result.unresolved_out == 0


def test_class_flag_is_effective_on_method(brain):
    flag(brain.db, "shop.pricing.model.PriceModel", "orange", "model contract")
    eff = query.effective_flag(brain.ctx, "shop.pricing.model.PriceModel.predict")
    assert eff.level == "orange" and eff.node_id == "shop.pricing.model.PriceModel"
    flag(brain.db, "shop.pricing.model", "red", "module")
    eff = query.effective_flag(brain.ctx, "shop.pricing.model.PriceModel.predict")
    assert eff.level == "red"


def test_hops_are_respected(brain):
    target = ["shop.utils.clamp"]
    one = rows_by_id(impact(brain.ctx, target, hops=1))
    assert one["shop.pricing.rules.apply_pricing_rules"].distance == 1
    assert "shop.api.routes.get_offer" not in one
    two = rows_by_id(impact(brain.ctx, target, hops=2))
    assert two["shop.api.routes.get_offer"].distance == 2
    zero = rows_by_id(impact(brain.ctx, target, hops=0))
    assert set(zero) == {"shop.utils.clamp"}


def test_order_puts_flags_first(brain):
    flag(brain.db, "tests.pricing.test_rules.test_region_adj", "watch")
    flag(brain.db, "shop.api.routes.get_offer", "red")
    result = impact(brain.ctx, [RULES])
    assert result.rows[0].node_id == "shop.api.routes.get_offer"
    assert result.rows[0].flag == "red"
    assert result.rows[1].flag == "watch"


def test_unresolved_out_and_unknown_target(brain):
    result = impact(brain.ctx, ["shop.utils.load_plugin"])
    assert result.unresolved_out == 1
    with pytest.raises(query.UnknownTarget) as err:
        impact(brain.ctx, ["shop.utils.clam"])
    assert "shop.utils.clamp" in err.value.suggestions
