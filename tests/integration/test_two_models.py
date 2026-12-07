"""A code embedding model and a text embedding model, each with its own chunks and search."""

import pytest

from esworkflow import config as config_mod
from esworkflow import sessions
from esworkflow.embed import models, pipeline, store
from esworkflow.memory import mistakes, notes
from esworkflow.search import hybrid
from esworkflow.search.fts import rebuild_chunks
from tests.fakes.embed_server import FakeEmbedServer

pytestmark = pytest.mark.skipif(not store.available()[0], reason="sqlite-vec cannot load")
APR = "shop.pricing.rules.apply_pricing_rules"


@pytest.fixture
def two(brain):
    code = FakeEmbedServer(dim=64).start()
    text = FakeEmbedServer(dim=32).start()
    path = brain.repo / ".es/config.toml"
    for key, server in (("code-m", code), ("text-m", text)):
        config_mod.set_value(path, f"embed.models.{key}", "base_url", server.url)
        config_mod.set_value(path, f"embed.models.{key}", "model", key)
    config_mod.set_value(path, "embed", "code", "code-m")
    config_mod.set_value(path, "embed", "text", "text-m")
    brain.ctx.config = config_mod.load_file(path)
    s = sessions.touch(brain.ctx, "s", "claude")
    notes.add_note(brain.ctx, "zanzibar legacy discount", "stated", [APR], session=s)
    mistakes.log_mistake(
        brain.ctx,
        "other",
        "zanzibar rounding was wrong",
        "",
        [APR],
        detected_by="user",
        session=None,
    )
    rebuild_chunks(brain.ctx)
    try:
        yield brain, code, text
    finally:
        code.stop()
        text.stop()


def kinds_in(brain, key):
    rows = brain.db.execute(
        "SELECT DISTINCT c.kind FROM chunk_vectors cv JOIN chunks c ON c.id = cv.chunk_id "
        "WHERE cv.model_key = ?",
        (key,),
    )
    return {r[0] for r in rows}


def test_each_model_embeds_its_kinds(two):
    brain, code, text = two
    report = pipeline.embed_pending(brain.ctx)
    assert report.ready and report.model == "code-m+text-m"
    assert kinds_in(brain, "code-m") == {"code", "mistake"}
    assert kinds_in(brain, "text-m") == {"note", "mistake"}
    assert models.get(brain.ctx, "code-m").dim == 64 and models.get(brain.ctx, "text-m").dim == 32
    assert pipeline.embed_pending(brain.ctx).embedded == 0


def test_search_uses_both_models_and_survives_one_down(two):
    brain, code, text = two
    pipeline.embed_pending(brain.ctx)
    both = hybrid.locate(brain.ctx, "zanzibar discount price floor", k=5)
    assert any(h.source in ("vec", "both") for h in both)
    code.stop()  # the code model's server goes down: the text model still answers
    notes_only = hybrid.locate(
        brain.ctx, "zanzibar discount", k=3, kinds=["note", "claim", "episode", "mistake"]
    )
    assert notes_only and notes_only[0].source == "both"
    requests = text.requests
    hybrid.locate(brain.ctx, "zanzibar", k=3, kinds=["note"])
    assert text.requests == requests + 1  # only the text model was asked for a note search


def test_use_switches_one_role(two):
    brain, code, text = two
    pipeline.embed_pending(brain.ctx)
    other = FakeEmbedServer(dim=48).start()
    try:
        path = brain.repo / ".es/config.toml"
        config_mod.set_value(path, "embed.models.text-2", "base_url", other.url)
        config_mod.set_value(path, "embed.models.text-2", "model", "text-2")
        brain.ctx.config = config_mod.load_file(path)
        report = pipeline.use_model(brain.ctx, "text-2", "text", inline=True)
        assert report.ready
        assert brain.ctx.config.embed_text == "text-2"
        assert brain.ctx.config.embed_code == "code-m"
        assert models.get(brain.ctx, "text-m") is None  # no role uses it any more
        assert models.get(brain.ctx, "code-m").status == "ready"
        assert kinds_in(brain, "text-2") == {"note", "mistake"}
    finally:
        other.stop()


def test_one_model_for_both_roles_still_works(brain, embed_server):
    from tests.conftest import use_fake_model

    use_fake_model(brain, embed_server)
    assert brain.ctx.config.embed_roles == {"code": "fake", "text": "fake"}
    report = pipeline.embed_pending(brain.ctx)
    assert report.ready and report.model == "fake"
