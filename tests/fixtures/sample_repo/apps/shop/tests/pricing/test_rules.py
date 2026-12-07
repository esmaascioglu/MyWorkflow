from shop.pricing.rules import apply_pricing_rules, region_adj


def test_floor():
    assert apply_pricing_rules(1.0, "retail", "eu") >= 5.0


def test_region_adj():
    assert region_adj(10.0, "eu") == 10.0
