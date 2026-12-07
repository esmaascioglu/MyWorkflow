import pytest

from esworkflow import sessions
from esworkflow.guard import gates
from esworkflow.guard.flags import set_flag
from esworkflow.guard.rules import add_rule
from esworkflow.memory import MemoryInputError
from esworkflow.memory import mistakes as mistakes_mod
from esworkflow.review import review

APR = "shop.pricing.rules.apply_pricing_rules"
RULES = "apps/shop/shop/pricing/rules.py"


@pytest.fixture
def changed(brain):
    s = sessions.touch(brain.ctx, "rev-1", "claude")
    path = brain.repo / RULES
    path.write_text(
        path.read_text().replace(
            "price = region_adj(price, region)", "price = region_adj(price, region) * 1"
        )
    )
    req = gates.EditRequest(s.id, "claude", brain.repo, str(path), None, True)
    gates.post_edit(brain.ctx, req)
    return s


def test_packet(brain, changed):
    set_flag(brain.ctx, "shop.api.routes.get_offer", "red", "endpoint", "cli")
    add_rule(brain.ctx, "offer_price <= predicted_price", "review", {"nodes": [APR]})
    mistakes_mod.log_mistake(
        brain.ctx, "missed_caller", "old slip", "", [APR], detected_by="user", session=None
    )
    packet = review.review_start(brain.ctx, changed)
    assert [c["node_id"] for c in packet["changed_nodes"]] == [APR]
    assert packet["changed_nodes"][0]["change"] == "modified"
    affected = {a["node_id"]: a for a in packet["affected_nodes"]}
    assert affected["shop.api.routes.get_offer"]["distance"] == 1
    assert affected["shop.api.routes.get_offer"]["flag"] == "red"
    assert packet["invariants"] == [
        {"node_id": APR, "text": "offer_price <= predicted_price", "rule_id": "r-002"}
    ]
    test_ids = [t["id"] for t in packet["tests"]]
    assert test_ids[0] == "apps/shop/tests/pricing/test_rules.py::test_floor"
    assert packet["tests"][0]["cwd"] == "apps/shop"
    assert packet["tests"][0]["command"] == (
        "cd apps/shop && venv/bin/python -m pytest tests/pricing/test_rules.py::test_floor"
    )
    assert packet["similar_mistakes"] == [
        {"id": "m-0001", "kind": "missed_caller", "what": "old slip"}
    ]
    assert "review_submit" in packet["instructions"]


def test_uncommitted_change_without_hook_is_found(brain):
    s = sessions.touch(brain.ctx, "rev-2", "codex")
    path = brain.repo / "apps/shop/shop/utils.py"
    path.write_text(path.read_text().replace("max(low, min(value, high))", "min(high, value)"))
    packet = review.review_start(brain.ctx, s)
    assert {c["node_id"]: c["change"] for c in packet["changed_nodes"]} == {
        "shop.utils.clamp": "modified"
    }


def test_submit_violated_item_logs_check_mistake(brain, changed):
    review.review_start(brain.ctx, changed)
    items = [
        {"node_id": APR, "invariant": "floor holds", "verdict": "violated", "evidence": "x"},
        {"node_id": APR, "invariant": "rounding", "verdict": "cannot_tell", "evidence": "?"},
    ]
    result = review.review_submit(
        brain.ctx, changed, items, [{"id": "t::a", "passed": True}], ["slow tests"], []
    )
    assert len(result["mistakes_logged"]) == 1
    m = mistakes_mod.get(brain.ctx, result["mistakes_logged"])[0]
    assert m.kind == "broke_invariant" and m.detected_by == "check" and m.node_ids == [APR]
    assert result["open_questions"] == [f"{APR}: rounding", "slow tests"]
    again = review.review_submit(brain.ctx, changed, items, [], ["slow tests"], [])
    assert again["review_id"] == result["review_id"] and again["mistakes_logged"] == []
    assert brain.db.execute("SELECT count(*) FROM reviews").fetchone()[0] == 1
    assert brain.db.execute("SELECT count(*) FROM mistakes").fetchone()[0] == 1
    assert brain.db.execute("SELECT count(*) FROM episodes").fetchone()[0] == 1


def test_submit_self_mistakes_and_failed_tests(brain, changed):
    result = review.review_submit(
        brain.ctx,
        changed,
        [{"node_id": APR, "invariant": "x", "verdict": "violated", "evidence": "y"}],
        [{"id": "tests/a.py::t", "passed": False}],
        [],
        [{"kind": "missed_caller", "what": "forgot get_offer", "node_ids": [APR]}],
    )
    kinds = sorted(
        (m.kind, m.detected_by) for m in mistakes_mod.get(brain.ctx, result["mistakes_logged"])
    )
    assert kinds == [("missed_caller", "self"), ("skipped_test", "check")]


def test_submit_validation(brain, changed):
    with pytest.raises(MemoryInputError, match="verdict"):
        review.review_submit(brain.ctx, changed, [{"verdict": "maybe"}], [], [], [])
    with pytest.raises(MemoryInputError, match="kind"):
        review.review_submit(brain.ctx, changed, [], [], [], [{"kind": "x", "what": "y"}])


def test_review_covers_changes(brain, changed):
    assert not review.review_covers_changes(brain.ctx, changed.id)
    review.review_submit(brain.ctx, changed, [], [], [], [])
    assert review.review_covers_changes(brain.ctx, changed.id)
    path = brain.repo / RULES
    path.write_text(path.read_text().replace("return SEGMENT_FLOORS[segment]", "return 2.0"))
    gates.post_edit(
        brain.ctx, gates.EditRequest(changed.id, "claude", brain.repo, str(path), None, True)
    )
    assert not review.review_covers_changes(brain.ctx, changed.id)


def test_packet_is_capped(brain, changed):
    from esworkflow import jsoncap

    big = {"a": [{"x": "y" * 100}] * 200, "b": "z"}
    out = jsoncap.cap(big, 8000)
    assert out["truncated"] is True and jsoncap.size(out) <= 8000
    assert jsoncap.cap({"a": 1}) == {"a": 1}


def test_project_python_lookup(brain, changed, tmp_path):
    import shutil

    from tests.conftest import git

    # the fixture keeps its environment in the source root (apps/shop/venv)
    assert review.project_python(brain.ctx, "apps/shop") == "venv/bin/python"
    # an environment at the repository root, seen from the source root
    shutil.rmtree(brain.repo / "apps/shop/venv")
    (brain.repo / ".venv/bin").mkdir(parents=True)
    (brain.repo / ".venv/bin/python").write_text("")
    assert review.project_python(brain.ctx, "apps/shop") == "../../.venv/bin/python"
    assert review.project_python(brain.ctx, ".") == ".venv/bin/python"
    # a linked worktree uses the main worktree's untracked environment
    wt = tmp_path / "wt"
    git(brain.repo, "worktree", "add", "-q", "-b", "feature", str(wt))
    import shutil as sh

    sh.rmtree(wt / "apps/shop/venv", ignore_errors=True)
    from esworkflow.brain import open_ctx

    wctx = open_ctx(wt)
    found = review.project_python(wctx, "apps/shop")
    assert found.endswith(".venv/bin/python") and found.startswith("/")
    wctx.close()
    shutil.rmtree(brain.repo / ".venv")
    assert review.project_python(brain.ctx, "apps/shop") == "python"


def test_instructions_list_kinds_and_severities(brain, changed):
    packet = review.review_start(brain.ctx, changed)
    for word in (*mistakes_mod.KINDS, *mistakes_mod.SEVERITIES):
        assert word in packet["instructions"]


def test_tests_run_shape_is_strict(brain, changed):
    for bad in (
        {"id": "t::x", "result": "failed"},
        {"id": "t::x", "passed": "false"},
        {"passed": False},
        {"id": "t::x", "status": "failed"},
    ):
        with pytest.raises(MemoryInputError, match="tests_run"):
            review.review_submit(brain.ctx, changed, [], [bad], [], [])
    with pytest.raises(MemoryInputError, match="severity"):
        review.review_submit(
            brain.ctx, changed, [], [], [], [{"kind": "other", "what": "x", "severity": "critical"}]
        )


def test_each_failed_test_is_logged_unless_named_exactly(brain, changed):
    result = review.review_submit(
        brain.ctx,
        changed,
        [],
        [
            {"id": "tests/a.py::test_x", "passed": False},
            {"id": "tests/a.py::test_y", "passed": False},
            {"id": "tests/a.py::test_z", "passed": False},
        ],
        [],
        [
            {"kind": "skipped_test", "what": "did not fix tests/a.py::test_x_variant"},
            {"kind": "skipped_test", "what": "left tests/a.py::test_y failing on purpose"},
        ],
    )
    logged = mistakes_mod.get(brain.ctx, result["mistakes_logged"])
    checks = sorted(m.what for m in logged if m.detected_by == "check")
    assert checks == [
        "Test failed and was not fixed: tests/a.py::test_x",
        "Test failed and was not fixed: tests/a.py::test_z",
    ]


def test_mentions():
    assert review.mentions("broke tests/a.py::test_x.", "tests/a.py::test_x")
    assert not review.mentions("tests/a.py::test_x_variant", "tests/a.py::test_x")
    assert not review.mentions("other/tests/a.py::test_x", "tests/a.py::test_x")
