import sys
from pathlib import Path

import pytest

from esworkflow import jobs
from esworkflow.brain import refresh
from esworkflow.cards.cache import get as card
from esworkflow.enrich import job, prompt
from esworkflow.vault import frontmatter

FAKE = Path(__file__).resolve().parents[1] / "fakes" / "enrich_cmd.py"
APR = "shop.pricing.rules.apply_pricing_rules"


@pytest.fixture
def fake_cmd(brain, monkeypatch, tmp_path):
    log = tmp_path / "calls.log"
    monkeypatch.setenv("ENRICH_FAKE_LOG", str(log))
    brain.ctx.config.raw["enrich"] = {"command": [sys.executable, str(FAKE)], "max_nodes": 3}
    return log


def calls(log: Path) -> int:
    return len(log.read_text().splitlines()) if log.exists() else 0


def note(brain, node_id=APR) -> Path:
    return brain.repo / ".es/vault" / job.note_rel(node_id)


def test_note_written_with_inferred_claims_and_card(brain, fake_cmd):
    report = job.run_enrich(brain.ctx, node=APR)
    assert report.written == [APR] and report.calls == 1
    fm, body = frontmatter.parse_strict(note(brain).read_text())
    assert fm["generated_by"] == "es-enrich" and fm["knowledge"]["confidence"] == "inferred"
    assert fm["contract"]["invariants"][0] == "the result is at least the segment floor"
    assert "Guardrail hint: Every offer price passes through here. [inferred]" in body
    assert "Is the floor per region or per state? [question] ^c-" in body
    labels = {r[0] for r in brain.db.execute("SELECT label FROM claims")}
    assert labels == {"inferred", "question"}
    text = card(brain.ctx, APR).text
    assert "does: Applies floors, region adjustment and rounding to a price" in text
    assert "the result is at least the segment floor (" in text
    assert "open: Is the floor per region or per state?" in text


def test_second_run_uses_the_cache(brain, fake_cmd):
    job.run_enrich(brain.ctx, node=APR)
    again = job.run_enrich(brain.ctx, node=APR)
    assert again.calls == 0 and again.cached == [APR] and calls(fake_cmd) == 1


def test_cached_rerun_leaves_an_identical_note_alone(brain, fake_cmd):
    """A re-run with the same answer rewrites nothing: no new mtime for the session-start sync
    scan to report, no forced re-sync."""
    job.run_enrich(brain.ctx, node=APR)
    path = note(brain)
    before = path.stat().st_mtime_ns
    again = job.run_enrich(brain.ctx, node=APR)
    assert again.calls == 0 and again.cached == [APR]
    assert again.unchanged == [APR] and again.written == []
    assert path.stat().st_mtime_ns == before


def test_edited_note_is_kept(brain, fake_cmd):
    job.run_enrich(brain.ctx, node=APR)
    path = note(brain)
    path.write_text(path.read_text() + "\nMy own remark.\n")
    brain.db.execute("DELETE FROM enrich_cache")
    report = job.run_enrich(brain.ctx, node=APR)
    assert report.kept == [APR] and report.calls == 0
    assert path.read_text().endswith("My own remark.\n")


def test_invalid_answer_fails_without_writing(brain, fake_cmd, monkeypatch):
    monkeypatch.setenv("ENRICH_FAKE_MODE", "invalid")
    report = job.run_enrich(brain.ctx, node="shop.utils.clamp")
    assert report.failed and report.calls == 3 and "missing keys" in report.failed[0][1]
    assert not note(brain, "shop.utils.clamp").read_text().count("es-enrich")
    jobs.enqueue(brain.ctx, "enrich", "shop.utils.clamp")
    worker = jobs.run_worker(brain.ctx)
    assert worker.failed == 1


def test_never_verified(brain, fake_cmd, monkeypatch):
    monkeypatch.setenv("ENRICH_FAKE_MODE", "verified")
    job.run_enrich(brain.ctx, node=APR)
    labels = {r[0] for r in brain.db.execute("SELECT label FROM claims")}
    assert "verified" not in labels
    assert "[verified]" not in note(brain).read_text()


def test_skeleton_does_not_overwrite_enriched_note(brain, fake_cmd):
    job.run_enrich(brain.ctx, node=APR)
    before = note(brain).read_text()
    refresh(brain.ctx)
    assert note(brain).read_text() == before


def test_selection_and_command():
    from esworkflow.config import Config

    cfg = Config()
    assert prompt.PROMPT_VERSION == "v1"
    assert "--json-schema" not in cfg.enrich_command

    class Ctx:
        config = cfg

    cmd = job.command(Ctx())
    assert cmd[0] == "claude" and cmd[-2] == "--json-schema"


def test_select_nodes_flagged_first(brain):
    from esworkflow.guard.flags import set_flag

    set_flag(brain.ctx, "shop.api.routes.health", "watch", "x", "cli")
    nodes = job.select_nodes(brain.ctx, 3)
    assert nodes[0] == "shop.api.routes.health" and len(nodes) == 3


def test_parse_answer_shapes():
    import json

    body = {
        "summary": "a b",
        "invariants": [],
        "side_effects": "none",
        "guardrail_hint": None,
        "open_questions": [],
    }
    assert prompt.parse_answer(json.dumps({"structured_output": body}))["summary"] == "a b"
    assert prompt.parse_answer("```json\n" + json.dumps(body) + "\n```")["side_effects"] == "none"
    with pytest.raises(prompt.EnrichError):
        prompt.parse_answer(json.dumps({"is_error": True, "result": "rate limited"}))


def test_api_keys_never_reach_the_command(brain, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "tok")
    env = job.child_env(brain.ctx)
    assert "ANTHROPIC_API_KEY" not in env and "ANTHROPIC_AUTH_TOKEN" not in env
    assert env.get("PATH")
    brain.ctx.config.raw["enrich"] = {"allow_api_key": True}
    assert job.child_env(brain.ctx)["ANTHROPIC_API_KEY"] == "sk-test-not-real"


def test_select_nodes_skips_helpers_in_test_files(brain):
    """A helper in a test file is called by every test, so by caller count it outranks the code
    under test. Found on the test project: 4 of the 20 nodes picked were test helpers."""
    from esworkflow.graph.index import index_files

    rel = "apps/shop/tests/pricing/test_many.py"
    tests = "".join(f"def test_{i}():\n    assert make_item()\n\n\n" for i in range(12))
    (brain.repo / rel).write_text("def make_item():\n    return 1\n\n\n" + tests)
    index_files(brain.ctx, [rel])
    callers = brain.db.execute(
        "SELECT count(*) FROM edges WHERE target LIKE '%test_many.make_item' AND type = 'calls' "
        "AND valid_to IS NULL"
    ).fetchone()[0]
    assert callers == 12  # the helper really is the most-called node
    picked = job.select_nodes(brain.ctx, 50)
    assert picked and not any(n.endswith("test_many.make_item") for n in picked)
    assert not any("test_many" in n for n in picked)
