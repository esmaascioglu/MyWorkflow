import pytest

from esworkflow.embed import models, pipeline, store
from esworkflow.graph.index import index_files
from esworkflow.search.fts import rebuild_chunks
from tests.conftest import use_fake_model

OK, REASON = store.available()
pytestmark = pytest.mark.skipif(not OK, reason=f"sqlite-vec cannot load here: {REASON}")

RULES = "apps/shop/shop/pricing/rules.py"


def test_nothing_without_active_model(brain):
    report = pipeline.embed_pending(brain.ctx)
    assert report.skipped and report.embedded == 0


def test_embed_all_then_nothing(brain, embed_server):
    use_fake_model(brain, embed_server)
    first = pipeline.embed_pending(brain.ctx)
    chunks = brain.db.execute("SELECT count(*) FROM chunks").fetchone()[0]
    assert first.error is None and first.embedded == chunks and first.ready
    assert models.get(brain.ctx, "fake").status == "ready"
    assert models.get(brain.ctx, "fake").dim == 64
    second = pipeline.embed_pending(brain.ctx)
    assert second.embedded == 0 and second.cache_hits == 0 and second.seen == 0


def test_changed_function_embeds_one_chunk(brain, embed_server):
    use_fake_model(brain, embed_server)
    pipeline.embed_pending(brain.ctx)
    path = brain.repo / RULES
    path.write_text(path.read_text().replace("return SEGMENT_FLOORS[segment]", "return 1.0"))
    index_files(brain.ctx, [RULES])
    rebuild_chunks(brain.ctx)
    report = pipeline.embed_pending(brain.ctx)
    assert report.embedded == 1 and report.seen == 1


def test_rebuild_uses_only_the_cache(brain, embed_server):
    use_fake_model(brain, embed_server)
    pipeline.embed_pending(brain.ctx)
    requests = embed_server.requests
    model = models.get(brain.ctx, "fake")
    store.drop_table(brain.db, model.table)
    brain.db.execute("DELETE FROM chunk_vectors")
    brain.db.execute("DELETE FROM embed_models")
    store.ensure_table(brain.db, "fake", 64)
    models.register(brain.ctx, "fake", 64)
    report = pipeline.embed_pending(brain.ctx, client=_no_calls())
    assert report.embedded == 0 and report.cache_hits > 0 and report.error is None
    assert embed_server.requests == requests


def test_server_down_reports_failures(brain, embed_server):
    use_fake_model(brain, embed_server)
    pipeline.embed_pending(brain.ctx, limit=0)  # registers the model while the server is up
    embed_server.fail_next = 100
    report = pipeline.embed_pending(
        brain.ctx,
        client=models.client_for(brain.ctx, "fake").__class__(
            models.model_config(brain.ctx, "fake"), sleep=lambda s: None
        ),
    )
    assert report.failed > 0 and report.error and report.embedded == 0
    assert report.pending > 0 and not report.ready


def test_hosted_model_respects_allow_paths(brain, embed_server):
    use_fake_model(brain, embed_server, key="hosted", kind="hosted")
    brain.ctx.config.embed_models["hosted"]["allow_paths"] = ["apps/shop/shop/api/"]
    report = pipeline.embed_pending(brain.ctx)
    paths = {
        r[0]
        for r in brain.db.execute(
            "SELECT c.path FROM chunk_vectors cv JOIN chunks c ON c.id = cv.chunk_id"
        )
    }
    assert "apps/shop/shop/api/routes.py" in paths and report.embedded > 0
    assert all(p and p.startswith("apps/shop/shop/api/") for p in paths)  # no memory, no vault


def test_top_dir_and_match_path(brain):
    assert pipeline.top_dir(brain.ctx, "apps/shop/shop/pricing/rules.py") == "shop"
    assert pipeline.top_dir(brain.ctx, None) == ""


class _no_calls:
    def embed(self, texts):
        raise AssertionError("the cache should have been used")

    def probe(self):
        raise AssertionError("no probe needed")


def test_changing_the_prefix_does_not_reuse_old_vectors(brain, embed_server):
    from esworkflow import config as config_mod

    use_fake_model(brain, embed_server)
    pipeline.embed_pending(brain.ctx)
    first = models.cache_key(brain.ctx, "fake")
    path = brain.repo / ".es/config.toml"
    config_mod.set_value(path, "embed.models.fake", "document_prefix", "text: ")
    brain.ctx.config = config_mod.load_file(path)
    assert models.cache_key(brain.ctx, "fake") != first
    brain.db.execute("DELETE FROM chunk_vectors")
    report = pipeline.embed_pending(brain.ctx)
    assert report.cache_hits == 0 and report.embedded > 0
    assert all(t.startswith("text: ") for t in embed_server.inputs[-report.embedded :])


def test_old_chunk_format_is_rebuilt_before_embedding(brain, embed_server):
    """An upgraded brain holds chunks from older builders until `es index` runs: they are
    rebuilt first, so no vector is spent on text the next index would replace."""
    use_fake_model(brain, embed_server)
    brain.db.execute(
        "UPDATE chunks SET text = 'old format ' || text, content_hash = 'sha1:old' || id "
        "WHERE kind = 'code'"
    )
    brain.db.execute("DELETE FROM meta WHERE key LIKE 'chunk_format:%'")
    report = pipeline.embed_pending(brain.ctx)
    assert report.error is None and report.embedded > 0
    assert not any(t.startswith("old format") for t in embed_server.inputs)
    texts = [r[0] for r in brain.db.execute("SELECT text FROM chunks WHERE kind = 'code'")]
    assert texts and all(t.startswith("python # ") for t in texts)
    key = f"chunk_format:{brain.ctx.branch}"
    assert brain.db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()[0] == "3"


def test_current_chunk_format_is_not_rebuilt(brain, embed_server, monkeypatch):
    from esworkflow.embed import chunks

    use_fake_model(brain, embed_server)
    pipeline.embed_pending(brain.ctx)  # es init recorded the format
    monkeypatch.setattr(chunks, "rebuild_chunks", lambda ctx: pytest.fail("rebuilt again"))
    assert chunks.ensure_current(brain.ctx) is None
    pipeline.embed_pending(brain.ctx)


# ---- review findings: hosted allow_paths, model changes, time budget ------------------------


@pytest.mark.parametrize(
    ("allow", "path", "ok"),
    [
        (["src"], "src/a.py", True),
        (["src/"], "src/a.py", True),
        (["src"], "src_private/a.py", False),
        (["vault/notes"], "vault/notes-secret/x.md", False),
        (["src"], "src", True),
        ([""], "src/a.py", False),
        (["/"], "src/a.py", False),
    ],
)
def test_allow_paths_match_whole_components(allow, path, ok):
    cfg = {"kind": "hosted", "allow_paths": allow}
    assert pipeline.allowed(cfg, {"kind": "code", "path": path}) is ok


def test_hosted_model_with_allow_paths_becomes_ready(brain, embed_server):
    use_fake_model(brain, embed_server, kind="hosted", allow_paths=["apps/shop/shop/pricing"])
    report = pipeline.embed_pending(brain.ctx)
    assert report.error is None and report.pending == 0 and report.ready
    assert models.get(brain.ctx, "fake").status == "ready"
    sent = set(embed_server.inputs) - {"dimension probe"}
    paths = {
        r[0]
        for r in brain.db.execute(
            "SELECT path FROM chunks WHERE text IN (SELECT value FROM json_each(?))",
            (__import__("json").dumps(sorted(sent)),),
        )
    }
    assert paths and all(p.startswith("apps/shop/shop/pricing/") for p in paths)


def test_changed_server_model_under_same_key_reembeds(brain, embed_server):
    from esworkflow import config as config_mod
    from tests.fakes.embed_server import FakeEmbedServer

    use_fake_model(brain, embed_server)
    first = pipeline.embed_pending(brain.ctx)
    other = FakeEmbedServer(dim=32).start()
    try:
        path = brain.repo / ".es" / "config.toml"
        config_mod.set_value(path, "embed.models.fake", "base_url", other.url)
        config_mod.set_value(path, "embed.models.fake", "model", "another-model")
        brain.ctx.config = config_mod.load_file(path)
        report = pipeline.embed_pending(brain.ctx)  # a new dimension: no sqlite-vec error
        assert report.error is None and report.embedded == first.embedded and report.ready
        model = models.get(brain.ctx, "fake")
        assert model.dim == 32 and model.server_model == "another-model"
    finally:
        other.stop()


def test_changed_document_prefix_reembeds(brain, embed_server):
    use_fake_model(brain, embed_server)
    first = pipeline.embed_pending(brain.ctx)
    use_fake_model(brain, embed_server, document_prefix="passage: ")
    report = pipeline.embed_pending(brain.ctx)
    assert report.embedded == first.embedded  # every vector was made without the prefix


def test_server_that_changed_dimension_is_reported_not_raised(brain, embed_server):
    use_fake_model(brain, embed_server)
    pipeline.embed_pending(brain.ctx)
    brain.db.execute("UPDATE chunks SET content_hash = 'sha1:x' || id WHERE kind = 'code'")
    embed_server.dim = 32  # same config, the server now serves another model
    report = pipeline.embed_pending(brain.ctx)
    assert report.error and "now returns 32-dimensional vectors" in report.error


def test_time_budget_bounds_a_hanging_server(brain, embed_server):
    import socket
    import time

    from esworkflow import config as config_mod

    use_fake_model(brain, embed_server)
    pipeline.embed_pending(brain.ctx)
    brain.db.execute("UPDATE chunks SET content_hash = 'sha1:x' || id WHERE kind = 'code'")
    with socket.socket() as hang:  # accepts connections, never answers
        hang.bind(("127.0.0.1", 0))
        hang.listen(8)
        path = brain.repo / ".es" / "config.toml"
        url = f"http://127.0.0.1:{hang.getsockname()[1]}/v1"
        config_mod.set_value(path, "embed.models.fake", "base_url", url)
        brain.ctx.config = config_mod.load_file(path)
        started = time.perf_counter()
        report = pipeline.embed_pending(brain.ctx, time_budget_s=2)
        spent = time.perf_counter() - started
    assert report.error and spent < 5  # no retry waits, no request past the budget
