import json

import pytest
from click.testing import CliRunner

from esworkflow import jobs, sessions
from esworkflow.brain import refresh
from esworkflow.cli import cli
from esworkflow.embed import pipeline, store
from esworkflow.graph import query
from esworkflow.guard import gates
from esworkflow.review import review
from esworkflow.vault import sync
from tests.conftest import use_fake_model

needs_vectors = pytest.mark.skipif(not store.available()[0], reason="sqlite-vec cannot load")
APR = "shop.pricing.rules.apply_pricing_rules"
RULES = "apps/shop/shop/pricing/rules.py"


def edit(brain, session_id="s1"):
    sessions.touch(brain.ctx, session_id, "claude")
    path = brain.repo / RULES
    path.write_text(
        path.read_text().replace(
            "price = region_adj(price, region)", "price = region_adj(price, region) * 1"
        )
    )
    gates.post_edit(
        brain.ctx, gates.EditRequest(session_id, "claude", brain.repo, str(path), None, True)
    )
    return sessions.get(brain.ctx, session_id)


def anchored_note(brain):
    path = brain.repo / ".es/vault/20-Data/floor.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    h = query.node(brain.ctx, APR)["content_hash"]
    path.write_text(f"---\nanchors: {{node_ids: [{APR}], node_hashes: {{{APR}: '{h}'}}}}\n---\n")
    sync.sync_vault(brain.ctx)


@needs_vectors
def test_review_submit_embeds_changed_code(brain, embed_server, monkeypatch):
    monkeypatch.setattr(jobs, "start_background", lambda ctx: None)
    use_fake_model(brain, embed_server)
    pipeline.embed_pending(brain.ctx)
    s = edit(brain)
    chunk = brain.db.execute(
        "SELECT id, content_hash FROM chunks WHERE kind='code' AND ref_id=? AND branch='main'",
        (APR,),
    ).fetchone()
    review.review_submit(brain.ctx, s, [], [], [], [])
    row = brain.db.execute(
        "SELECT content_hash FROM chunk_vectors WHERE chunk_id = ?", (chunk["id"],)
    ).fetchone()
    assert row is not None and row[0] == chunk["content_hash"]
    assert jobs.counts(brain.ctx).get("queued", 0) >= 1  # the rest goes to the worker


def test_review_submit_marks_stale_and_queues_enrichment(brain, monkeypatch):
    monkeypatch.setattr(jobs, "start_background", lambda ctx: None)
    anchored_note(brain)
    brain.ctx.config.raw["enrich"] = {"enabled": True}
    s = edit(brain)
    brain.db.execute("UPDATE docs SET status = 'current'")  # as if the index had not run it
    review.review_submit(brain.ctx, s, [], [], [], [])
    status = brain.db.execute("SELECT status FROM docs WHERE path = '20-Data/floor.md'")
    assert status.fetchone()[0] == "stale"
    queued = [j for j in jobs.list_jobs(brain.ctx) if j["kind"] == "enrich"]
    assert [j["target"] for j in queued] == [APR]


def test_status_shows_retrieval(brain, monkeypatch):
    monkeypatch.chdir(brain.repo)
    out = CliRunner().invoke(cli, ["status"]).output
    assert "embeddings: off" in out and "enrichment off" in out
    data = json.loads(CliRunner().invoke(cli, ["status", "--json"]).output)
    assert data["embed_roles"] == {} and data["enriched_notes"] == 0


@needs_vectors
def test_status_with_model(brain, embed_server, monkeypatch):
    use_fake_model(brain, embed_server)
    pipeline.embed_pending(brain.ctx)
    monkeypatch.chdir(brain.repo)
    data = json.loads(CliRunner().invoke(cli, ["status", "--json"]).output)
    for role in ("code", "text"):
        info = data["embed_roles"][role]
        assert info["model"] == "fake" and info["state"] == "ready"
        assert info["embedded_share"] == 1.0
    assert data["vectors_available"] is True


def test_check_warns_about_stale_notes(brain, monkeypatch):
    anchored_note(brain)
    path = brain.repo / RULES
    path.write_text(
        path.read_text().replace(
            "price = region_adj(price, region)", "price = region_adj(price, region) * 1"
        )
    )
    monkeypatch.chdir(brain.repo)
    out = CliRunner().invoke(cli, ["check"])
    assert out.exit_code == 0 and "[warn] stale notes" in out.output
    assert "20-Data/floor.md" in out.output


@needs_vectors
def test_rebuild_keeps_embedding_cache(brain, embed_server):
    use_fake_model(brain, embed_server)
    pipeline.embed_pending(brain.ctx)
    cached = brain.db.execute("SELECT count(*) FROM embed_cache").fetchone()[0]
    requests = embed_server.requests
    refresh(brain.ctx, rebuild=True)
    assert brain.db.execute("SELECT count(*) FROM chunk_vectors").fetchone()[0] == 0
    assert brain.db.execute("SELECT count(*) FROM embed_cache").fetchone()[0] == cached
    report = pipeline.embed_pending(brain.ctx)
    assert report.embedded == 0 and report.cache_hits > 0 and embed_server.requests == requests
    from esworkflow.search.hybrid import locate

    found = [h.node_id for h in locate(brain.ctx, "segment floor", k=5)]
    assert brain.db.execute("SELECT count(*) FROM query_cache").fetchone()[0] > 0
    refresh(brain.ctx, rebuild=True, drop_caches=True)
    assert brain.db.execute("SELECT count(*) FROM embed_cache").fetchone()[0] == 0
    assert brain.db.execute("SELECT count(*) FROM query_cache").fetchone()[0] == 0
    pipeline.embed_pending(brain.ctx)
    assert [h.node_id for h in locate(brain.ctx, "segment floor", k=5)] == found


def test_drop_caches_needs_rebuild(brain, monkeypatch):
    monkeypatch.chdir(brain.repo)
    assert CliRunner().invoke(cli, ["index", "--drop-caches"]).exit_code == 2


def test_after_review_never_raises(brain, monkeypatch):
    def boom(ctx):
        raise OSError("cannot start the worker")

    monkeypatch.setattr(jobs, "start_background", boom)
    s = edit(brain)
    review.after_review(brain.ctx, s.id)  # optional work: never fails the review
