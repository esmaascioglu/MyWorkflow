import json

import pytest
from click.testing import CliRunner

from esworkflow.cli import cli
from esworkflow.embed import bench, models, pipeline, store
from tests.conftest import use_fake_model
from tests.fakes.embed_server import FakeEmbedServer

pytestmark = pytest.mark.skipif(not store.available()[0], reason="sqlite-vec cannot load")

EVALS = [
    ("lowest allowed offer price for a customer segment", "shop.pricing.rules._segment_floor"),
    ("clamp a value into the range low high", "shop.utils.clamp"),
    ("adjust a price for the region of the buyer", "shop.pricing.rules.region_adj"),
    ("predict the offer price of an item", "shop.pricing.model.PriceModel.predict"),
    ("liveness check status ok", "shop.api.routes.health"),
    ("return the offer for one item", "shop.api.routes.get_offer"),
    ("load a plugin object by name", "shop.utils.load_plugin"),
]


@pytest.fixture
def two_models(brain):
    good = FakeEmbedServer(mode="words").start()
    bad = FakeEmbedServer(mode="random").start()
    use_fake_model(brain, good, key="good", active=False)
    use_fake_model(brain, bad, key="bad", active=False)
    path = bench.evals_path(brain.ctx)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"query": q, "relevant": [r]}) for q, r in EVALS]
    lines.append(json.dumps({"query": "x", "relevant": ["shop.nope"]}))
    path.write_text("\n".join(lines) + "\n")
    try:
        yield good, bad
    finally:
        good.stop()
        bad.stop()


def test_bench_two_models(brain, two_models):
    result = bench.run_bench(brain.ctx, ["good", "bad"])
    assert len(result.queries) == len(EVALS)
    assert result.skipped and "shop.nope" in result.skipped[0]
    good, bad = result.models
    assert good.error is None and bad.error is None
    assert good.modes["vec"].recall[5] > bad.modes["vec"].recall[5]
    assert good.modes["vec"].mrr > bad.modes["vec"].mrr
    assert good.dim == 64 and good.index_bytes == 64 * 4 * good.chunks
    assert good.throughput > 0 and good.modes["hybrid"].p95_ms >= good.modes["hybrid"].p50_ms
    report = result.report_path.read_text()
    assert "| good | vec |" in report and "| bad | vec |" in report and "| - | fts |" in report
    assert "## Worst queries for `good` (hybrid)" in report
    assert not store.table_exists(brain.db, "bench_good")
    latest = bench.read_latest(brain.ctx)
    assert set(latest) == {"code"} and latest["code"]["queries"] == len(EVALS)
    assert [m["key"] for m in latest["code"]["models"]] == ["good", "bad"]
    assert latest["code"]["models"][0]["hybrid"]["recall"]["5"] == round(
        good.modes["hybrid"].recall[5], 4
    )
    # a second run takes every vector from the cache
    requests = two_models[0].requests
    again = bench.run_bench(brain.ctx, ["good"])
    assert again.models[0].embedded == 0 and again.models[0].cache_hits == good.chunks
    assert two_models[0].requests - requests == 1 + len(EVALS)  # probe + one call per query
    table = "\n".join(bench.table_lines(again))
    assert "| good | vec |" in table and "| cached |" in table  # no 0.0 chunks/s


def test_bench_cli_and_init(brain, two_models, monkeypatch):
    monkeypatch.chdir(brain.repo)
    out = CliRunner().invoke(cli, ["bench", "embed", "--models", "good", "--k", "1,3"])
    assert out.exit_code == 0, out.output
    assert "R@1" in out.output and "report:" in out.output
    again = CliRunner().invoke(cli, ["bench", "init"])
    assert again.exit_code == 2 and "not overwritten" in again.output


def test_bench_init_template(brain):
    path = bench.write_template(brain.ctx)
    lines = path.read_text().splitlines()
    assert len(lines) == 5 and all("query" in json.loads(line) for line in lines)


def test_embed_use_switches_model(brain, two_models):
    good, bad = two_models
    use_fake_model(brain, bad, key="bad", active=True)
    assert pipeline.embed_pending(brain.ctx).ready
    old_table = models.get(brain.ctx, "bad").table
    report = pipeline.use_model(brain.ctx, "good", inline=True)
    assert report.ready
    assert brain.ctx.config.embed_code == "good" and brain.ctx.config.embed_text == "good"
    text = (brain.repo / ".es/config.toml").read_text()
    assert 'code = "good"' in text and 'text = "good"' in text
    assert not store.table_exists(brain.db, old_table)
    assert models.ready(brain.ctx, "code").key == "good"
    assert models.get(brain.ctx, "bad") is None


def test_embed_run_cli(brain, monkeypatch, embed_server):
    use_fake_model(brain, embed_server)
    monkeypatch.chdir(brain.repo)
    out = CliRunner().invoke(cli, ["embed", "run"])
    assert out.exit_code == 0 and "embedded" in out.output
    assert "0 chunks to do" in CliRunner().invoke(cli, ["embed", "run"]).output


def test_bench_sends_a_hosted_model_only_allowed_chunks(brain, two_models):
    good, _ = two_models
    use_fake_model(
        brain, good, key="good", active=False, kind="hosted", allow_paths=["apps/shop/shop/pricing"]
    )
    result = bench.run_bench(brain.ctx, ["good"])
    allowed = brain.db.execute(
        "SELECT count(*) FROM chunks WHERE kind = 'code' AND path LIKE 'apps/shop/shop/pricing/%'"
    ).fetchone()[0]
    assert result.models[0].chunks == allowed
    queries = {q["query"] for q in result.queries}
    texts = [t for t in good.inputs if t not in queries and t != "dimension probe"]
    assert len(texts) == allowed


def test_bench_cli_passes_the_role(brain, two_models, monkeypatch):
    seen = {}

    def fake_run(ctx, keys, set_path, ks, *, keep=False, role="code", **kw):
        seen["role"] = role
        raise ValueError("stop here")

    monkeypatch.setattr(bench, "run_bench", fake_run)
    monkeypatch.chdir(brain.repo)
    CliRunner().invoke(cli, ["bench", "embed", "--models", "good", "--role", "text"])
    assert seen == {"role": "text"}
