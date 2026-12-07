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
