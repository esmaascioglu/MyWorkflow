import hashlib

import pytest

from esworkflow import sessions
from esworkflow.embed import pipeline, store
from esworkflow.memory import notes
from esworkflow.search import hybrid
from esworkflow.search.fts import rebuild_chunks, search
from tests.conftest import use_fake_model

needs_vectors = pytest.mark.skipif(not store.available()[0], reason="sqlite-vec cannot load")
APR = "shop.pricing.rules.apply_pricing_rules"


def dim(word: str, size: int = 1024) -> int:
    return int(hashlib.sha1(word.encode()).hexdigest(), 16) % size


def collider(word: str, corpus_words: set[str], size: int = 1024) -> str:
    """A made-up word in the same fake dimension as `word`, a dimension no other corpus word
    uses, so only the vector list can connect the two."""
    target = dim(word, size)
    assert all(dim(w, size) != target for w in corpus_words - {word}), "pick another word"
    return next(f"qz{i}" for i in range(100_000) if dim(f"qz{i}", size) == target)


def test_fuse_and_boost_on_hand_made_lists():
    scores = hybrid.fuse([[1, 2, 3], [3, 4]], rrf_k=60)
    assert scores[3] == pytest.approx(1 / 63 + 1 / 61)
    assert scores[1] == pytest.approx(1 / 61) and scores[4] == pytest.approx(1 / 62)
    assert max(scores, key=scores.get) == 3
    base = {"a": 1.0, "b": 0.5, "c": 0.4, "d": 0.3, "e": 0.2, "f": 0.1, "g": 0.05}
    boosted = hybrid.boost(base, {"a": {"g", "x"}}, factor=0.15)
    assert boosted["g"] == pytest.approx(0.05 + 0.15)
    assert "x" not in boosted  # the boost never adds a node
    assert boosted["a"] == 1.0 and boosted["f"] == 0.1
    close = {"a": 0.0164, "b": 0.0163, "c": 0.0162, "d": 0.0161, "e": 0.0160, "g": 0.0145}
    capped = hybrid.boost(close, {"a": {"g"}}, factor=0.15)
    assert close["e"] < capped["g"] < close["a"]  # re-ordered, but not above its source


def test_keyword_only_without_model(brain):
    hits = hybrid.locate(brain.ctx, "offer price floor", k=3)
    assert hits and all(h.source == "fts" for h in hits)
    assert {h.node_id for h in hits[:3]} & {APR, "shop.pricing.rules._segment_floor"}


@needs_vectors
def test_vector_list_finds_note_with_no_shared_word(brain):
    import re

    from tests.fakes.embed_server import FakeEmbedServer

    server = FakeEmbedServer(dim=1024).start()
    try:
        s = sessions.touch(brain.ctx, "s", "claude")
        notes.add_note(brain.ctx, "zanzibar legacy", "stated", [APR], session=s)
        rebuild_chunks(brain.ctx)
        use_fake_model(brain, server)
        assert pipeline.embed_pending(brain.ctx).ready
        corpus = {
            w
            for (t,) in brain.db.execute("SELECT text FROM chunks")
            for w in re.findall(r"[a-z0-9]+", t.lower())
        }
        query = collider("zanzibar", corpus)
        assert search(brain.ctx, query) == []  # no keyword hit at all
        hits = hybrid.locate(brain.ctx, query, k=3)
        assert hits[0].node_id == APR and hits[0].source == "vec"
    finally:
        server.stop()


@needs_vectors
def test_both_lists_and_fallback_when_server_down(brain, embed_server):
    use_fake_model(brain, embed_server)
    pipeline.embed_pending(brain.ctx)
    hybrid_hits = hybrid.locate(brain.ctx, "offer price floor segment", k=5)
    assert any(h.source == "both" for h in hybrid_hits)
    embed_server.stop()
    # a query embedded before still has its vector (query cache); a new one falls back
    cached = hybrid.locate(brain.ctx, "offer price floor segment", k=5)
    assert [h.node_id for h in cached] == [h.node_id for h in hybrid_hits]
    down = hybrid.locate(brain.ctx, "segment floor of an offer price", k=5)
    brain.ctx.config.raw["embed"]["active"] = ""
    brain.db.execute("UPDATE embed_models SET status = 'building'")
    keyword = hybrid.locate(brain.ctx, "segment floor of an offer price", k=5)
    assert [h.node_id or h.ref_id for h in down] == [h.node_id or h.ref_id for h in keyword]
    assert all(h.source == "fts" for h in down)


@pytest.mark.skipif(not store.available()[0], reason="sqlite-vec cannot load")
def test_query_embedding_cache(brain, embed_server, monkeypatch):
    from esworkflow.embed import pipeline, query_cache
    from esworkflow.search.hybrid import locate

    use_fake_model(brain, embed_server)
    pipeline.embed_pending(brain.ctx)
    before = embed_server.requests
    first = locate(brain.ctx, "segment floor price", k=5)
    assert embed_server.requests == before + 1
    again = locate(brain.ctx, "  Segment   FLOOR price ", k=5)  # same normalized query
    assert embed_server.requests == before + 1
    assert [h.node_id for h in again] == [h.node_id for h in first]
    rows = brain.db.execute("SELECT count(*) FROM query_cache").fetchone()[0]
    assert rows == 1
    # a different query prefix is a different key: the old vector is not reused
    from esworkflow import config as config_mod

    config_mod.set_value(brain.repo / ".es/config.toml", "embed.models.fake", "query_prefix", "q: ")
    brain.ctx.config = config_mod.load_file(brain.repo / ".es/config.toml")
    locate(brain.ctx, "segment floor price", k=5)
    assert embed_server.requests == before + 2
    # only the most recently used rows are kept
    monkeypatch.setattr(query_cache, "MAX_ROWS", 2)
    for q in ("alpha", "beta", "gamma"):
        query_cache.put(brain.ctx, "fake", q, [0.1] * 64)
    assert brain.db.execute("SELECT count(*) FROM query_cache").fetchone()[0] == 2
    assert query_cache.get(brain.ctx, "fake", "gamma") is not None
    assert query_cache.get(brain.ctx, "fake", "alpha") is None
