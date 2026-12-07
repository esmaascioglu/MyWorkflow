import pytest

from esworkflow import sessions
from esworkflow.embed import pipeline, store
from esworkflow.guard import gates
from esworkflow.guard.flags import set_flag
from esworkflow.mcp import tools
from esworkflow.memory import mistakes
from esworkflow.review import review
from tests.conftest import use_fake_model

pytestmark = pytest.mark.skipif(not store.available()[0], reason="sqlite-vec cannot load")
APR = "shop.pricing.rules.apply_pricing_rules"
LIKE_APR = (
    "apply pricing rules price segment region floor segment floor clamp price floor "
    "region adj price round value decimal quantize math floor price"
)


@pytest.fixture
def similar_setup(brain, embed_server):
    use_fake_model(brain, embed_server)
    set_flag(brain.ctx, APR, "orange", "money", "cli")
    mistakes.log_mistake(
        brain.ctx,
        "wrong_assumption",
        LIKE_APR,
        "",
        ["shop.api.routes.health"],
        detected_by="user",
        session=None,
    )
    assert pipeline.embed_pending(brain.ctx).ready
    return brain


def test_similar_in_mcp_card_not_in_hook_card(similar_setup, monkeypatch):
    brain = similar_setup
    hook = gates.pre_edit(
        brain.ctx,
        gates.EditRequest(
            "hook-session",
            "claude",
            brain.repo,
            str(brain.repo / "apps/shop/shop/pricing/rules.py"),
            "    floor = _segment_floor(segment)",
            True,
        ),
    )
    assert hook.context and "m-0001" not in hook.context
    monkeypatch.chdir(brain.repo)
    monkeypatch.setenv("ES_PROVIDER", "claude")
    card = tools.call("node_card", target=APR)["cards"][0]["text"]
    assert "m-0001" in card and "(similar)" in card
    found = mistakes.for_node(brain.ctx, APR, use_vectors=True)
    assert [(m.id, m.relation) for m in found] == [("m-0001", "similar")]
    assert mistakes.for_node(brain.ctx, APR) == []


def test_hook_reuses_a_cached_vector_card(similar_setup, monkeypatch):
    brain = similar_setup
    monkeypatch.chdir(brain.repo)
    tools.call("node_card", target=APR)  # builds and caches the 'full-vec' card
    hook = gates.pre_edit(
        brain.ctx,
        gates.EditRequest(
            "other-session",
            "claude",
            brain.repo,
            str(brain.repo / "apps/shop/shop/pricing/rules.py"),
            "    floor = _segment_floor(segment)",
            True,
        ),
    )
    assert "m-0001" in hook.context and "(similar)" in hook.context


def test_review_packet_lists_similar_mistakes(similar_setup):
    brain = similar_setup
    s = sessions.touch(brain.ctx, "s1", "claude")
    path = brain.repo / "apps/shop/shop/pricing/rules.py"
    path.write_text(
        path.read_text().replace(
            "price = region_adj(price, region)", "price = region_adj(price, region) * 1"
        )
    )
    gates.post_edit(brain.ctx, gates.EditRequest(s.id, "claude", brain.repo, str(path), None, True))
    pipeline.embed_pending(brain.ctx)
    packet = review.review_start(brain.ctx, s)
    assert [m["id"] for m in packet["similar_mistakes"]] == ["m-0001"]


def test_lesson_matching_by_vector(brain, embed_server):
    use_fake_model(brain, embed_server)
    pipeline.embed_pending(brain.ctx)
    first = mistakes.log_mistake(
        brain.ctx,
        "missed_caller",
        "forgot to update the offer route",
        "",
        [],
        detected_by="user",
        session=None,
    )
    pipeline.embed_pending(brain.ctx)
    near = mistakes.log_mistake(
        brain.ctx,
        "missed_caller",
        "forgot to update the offer route again",
        "",
        [],
        detected_by="user",
        session=None,
        use_vectors=True,
    )
    assert near.lesson_id == first.lesson_id and near.lesson_count == 2
    far = mistakes.log_mistake(
        brain.ctx,
        "missed_caller",
        "cache keys collide on unicode",
        "",
        [],
        detected_by="user",
        session=None,
        use_vectors=True,
    )
    assert far.lesson_id != first.lesson_id
    plain = mistakes.log_mistake(
        brain.ctx,
        "missed_caller",
        "forgot to update the offer route",
        "",
        [],
        detected_by="user",
        session=None,
    )
    assert plain.lesson_id not in (first.lesson_id,)  # without vectors: no shared node, no join


def test_hosted_text_model_never_gets_memory_text_unless_allowed(brain, embed_server):
    from esworkflow.embed import similar

    use_fake_model(brain, embed_server, kind="hosted", allow_paths=["apps/"])
    pipeline.embed_pending(brain.ctx)
    requests = embed_server.requests
    assert similar.text_vector(brain.ctx, "forgot to update the offer route") is None
    assert embed_server.requests == requests
    use_fake_model(brain, embed_server, kind="hosted", allow_paths=["apps/", "memory"])
    assert similar.text_vector(brain.ctx, "forgot to update the offer route") is not None
