import sqlite3

import pytest

from esworkflow.embed import store
from esworkflow.embed.client import cosine_from_distance, normalize
from tests.fakes.embed_server import word_vector

OK, REASON = store.available()
needs_vectors = pytest.mark.skipif(not OK, reason=f"sqlite-vec cannot load here: {REASON}")


def vec(text):
    return normalize(word_vector(text))


@needs_vectors
def test_table_insert_query_filters():
    conn = sqlite3.connect(":memory:")
    table = store.ensure_table(conn, "Local Model-1", 64)
    assert table == "vec_local_model_1"
    rows = [
        (1, "offer price floor rules", "code", "main", "shop"),
        (2, "offer price floor rules extra", "code", "feature", "shop"),
        (3, "offer price floor note", "note", "main", ""),
        (4, "health check endpoint", "code", "main", "api"),
    ]
    for chunk_id, text, kind, branch, top in rows:
        store.upsert(conn, table, chunk_id, vec(text), kind, branch, top)
    hits = store.knn(conn, table, vec("offer price floor rules"), 3, "code", ["main"])
    assert [h[0] for h in hits] == [1, 4]
    assert cosine_from_distance(hits[0][1]) == pytest.approx(1.0, abs=1e-6)
    both = store.knn(conn, table, vec("offer price floor rules"), 3, "code", ["main", "feature"])
    assert [h[0] for h in both][:2] == [1, 2]
    assert [h[0] for h in store.knn(conn, table, vec("floor note"), 5, "note", None)] == [3]
    store.upsert(conn, table, 1, vec("health check endpoint"), "code", "main", "api")
    hits = store.knn(conn, table, vec("health check endpoint"), 2, "code", ["main"])
    assert {h[0] for h in hits} == {1, 4}
    assert store.get_vector(conn, table, 4) == pytest.approx(vec("health check endpoint"), abs=1e-6)
    store.delete(conn, table, [1, 4])
    assert store.knn(conn, table, vec("health"), 5, "code", ["main"]) == []
    store.drop_table(conn, table)
    assert not store.table_exists(conn, table)


def test_unavailable_gives_clear_message(monkeypatch):
    def broken(conn):
        raise AttributeError("'sqlite3.Connection' object has no attribute 'enable_load_extension'")

    monkeypatch.setattr(store, "_load", broken)
    ok, reason = store.available()
    assert ok is False and "Keyword search still works" in reason and "uv python install" in reason
    with pytest.raises(store.VectorsUnavailable):
        store.enable(sqlite3.connect(":memory:"))


def test_product_works_without_vectors(brain, monkeypatch):
    def broken(conn):
        raise AttributeError("no extension support")

    monkeypatch.setattr(store, "_load", broken)
    from esworkflow.guard import gates
    from esworkflow.search.fts import search

    assert search(brain.ctx, "offer price floor")
    d = gates.pre_edit(
        brain.ctx,
        gates.EditRequest(
            "s", "claude", brain.repo, str(brain.repo / "apps/shop/shop/utils.py"), None, True
        ),
    )
    assert d.action == "allow"
