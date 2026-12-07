import pytest

from esworkflow.graph.query import UnknownTarget
from esworkflow.guard import flags, rules


def test_brain_folder_is_denied(brain):
    ctx = brain.ctx
    hit = rules.check_path(ctx, ".es/brain.db")
    assert hit and hit.rule_id == "r-000"
    hit = rules.check_path(ctx, str(brain.repo / ".es" / "vault" / "x.md"))
    assert hit and hit.rule_id == "r-000"


def test_outside_repo_is_denied(brain, tmp_path):
    hit = rules.check_path(brain.ctx, str(tmp_path / "elsewhere.py"))
    assert hit and hit.rule_id == "r-001"
    hit = rules.check_path(brain.ctx, "../escape.py")
    assert hit and hit.rule_id == "r-001"


def test_normal_file_is_allowed(brain):
    assert rules.check_path(brain.ctx, "shop/pricing/rules.py") is None
    assert rules.check_path(brain.ctx, str(brain.repo / "apps/shop/shop/pricing/rules.py")) is None


def test_custom_rule(brain):
    rule_id = rules.add_rule(
        brain.ctx, "No edits to migrations", "path", {"deny_write": ["**/migrations/**"]}
    )
    assert rule_id == "r-002"
    hit = rules.check_path(brain.ctx, "apps/shop/migrations/0001_init.py")
    assert hit and hit.rule_id == "r-002"
    assert rules.check_path(brain.ctx, "migrations/0001.py").rule_id == "r-002"
    assert rules.check_path(brain.ctx, "apps/shop/shop/models.py") is None
    rules.add_rule(brain.ctx, "Lock files", "path", {"deny_write": ["*.lock"]}, severity="warn")
    assert rules.check_path(brain.ctx, "uv.lock") is None
    assert [h.rule_id for h in rules.check_path_all(brain.ctx, "uv.lock")] == ["r-003"]
    rules.remove_rule(brain.ctx, "r-002")
    assert rules.check_path(brain.ctx, "apps/shop/migrations/0001_init.py") is None


def test_built_in_rules_cannot_be_removed(brain):
    for rule_id in ("r-000", "r-001"):
        with pytest.raises(rules.RuleError):
            rules.remove_rule(brain.ctx, rule_id)
    assert {r["id"] for r in rules.list_rules(brain.ctx)} >= {"r-000", "r-001"}


def test_flags(brain):
    ctx = brain.ctx
    flags.set_flag(ctx, "shop.api.routes.get_offer", "red", "public endpoint", "cli")
    flags.set_flag(ctx, "shop.utils.clamp", "orange", "shared helper", "cli")
    listed = flags.list_flags(ctx)
    assert [f["node_id"] for f in listed] == ["shop.api.routes.get_offer", "shop.utils.clamp"]
    flags.set_flag(ctx, "shop.utils.clamp", "watch", "less critical", "cli")
    assert flags.list_flags(ctx)[1]["level"] == "watch"
    assert flags.remove_flag(ctx, "shop.utils.clamp") is True
    assert flags.remove_flag(ctx, "shop.utils.clamp") is False
    with pytest.raises(UnknownTarget) as err:
        flags.set_flag(ctx, "shop.api.routes.get_ofer", "red", "x", "cli")
    assert "shop.api.routes.get_offer" in err.value.suggestions
    with pytest.raises(flags.FlagError):
        flags.set_flag(ctx, "shop.utils.clamp", "purple", "x", "cli")
    with pytest.raises(flags.FlagError):
        flags.set_flag(ctx, "shop.utils.clamp", "red", "  ", "cli")
