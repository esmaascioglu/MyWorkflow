import json

import pytest
from click.testing import CliRunner

from esworkflow import sessions
from esworkflow.cli import cli
from esworkflow.guard import gates
from esworkflow.memory import handoff
from tests.conftest import git

APR = "shop.pricing.rules.apply_pricing_rules"


@pytest.fixture
def run(brain, monkeypatch):
    monkeypatch.chdir(brain.repo)

    def _run(*args):
        return CliRunner().invoke(cli, list(args), catch_exceptions=False)

    return _run


def test_handoff_command(brain, run):
    assert run("handoff").output.strip() == "no handoff yet"
    s = sessions.touch(brain.ctx, "s1", "claude")
    handoff.write_handoff(brain.ctx, s, goal="lower floors", next=["tests"])
    out = run("handoff").output
    assert "from claude session s1" in out and "goal: lower floors" in out
    assert json.loads(run("handoff", "--json").output)["goal"] == "lower floors"


def test_note_add(brain, run):
    out = run("note", "add", "floors are per segment", "--node", APR)
    assert out.exit_code == 0 and out.output.startswith("n-0001")
    row = brain.db.execute("SELECT kind, source FROM notes").fetchone()
    assert (row["kind"], row["source"]) == ("stated", "developer")
    assert run("note", "add", "x", "--node", "shop.nope").exit_code == 2


def test_mistake_add_list_and_lessons(brain, run):
    for i in range(3):
        out = run(
            "mistake",
            "add",
            "--kind",
            "missed_caller",
            "--what",
            f"Missed get_offer {i}.",
            "--node",
            APR,
            "--provider",
            "codex",
        )
        assert out.exit_code == 0
    assert "lesson L-01 (seen 3, proposed)" in out.output
    listed = run("mistake", "list").output
    assert "m-0003" in listed and "by user" in listed and "codex" in listed
    lessons = run("lesson", "list").output
    assert "L-01 [proposed] missed_caller seen 3" in lessons
    accepted = run("lesson", "accept", "L-01")
    assert accepted.exit_code == 0 and "rule r-002" in accepted.output
    assert "-> r-002" in run("lesson", "list").output
    assert run("lesson", "reject", "L-99").exit_code == 2


def test_rule_add_review(brain, run):
    out = run("rule", "add", "--kind", "review", "--node", APR, "--text", "price stays >= floor")
    assert out.exit_code == 0 and out.output.startswith("r-002")
    assert (
        run("rule", "add", "--kind", "review", "--node", "shop.nope", "--text", "x").exit_code == 2
    )
    assert run("rule", "add", "--kind", "review", "--deny", "x", "--text", "x").exit_code == 2


def test_mem_search(brain, run):
    run("note", "add", "the zanzibar discount is legacy")
    run("mistake", "add", "--kind", "other", "--what", "zanzibar rounding was wrong")
    out = run("mem", "search", "zanzibar").output
    assert "[note] n-0001: the zanzibar discount is legacy" in out
    assert "[mistake] m-0001" in out


def test_status_memory_lines(brain, run):
    s = sessions.touch(brain.ctx, "s1", "claude")
    gates.pre_edit(
        brain.ctx,
        gates.EditRequest(
            s.id, "claude", brain.repo, str(brain.repo / "apps/shop/shop/utils.py"), None, True
        ),
    )
    out = run("status").output
    assert "sessions (7 days): claude 1" in out
    assert "memory: 0 notes, 0 mistakes, lessons: none" in out
    data = json.loads(run("status", "--json").output)
    assert data["sessions_7d"] == {"claude": 1} and "card_cache_hit_rate_7d" in data


def test_check_staged_logs_mistake_for_session(brain, run):
    from esworkflow.guard.rules import add_rule

    s = sessions.touch(brain.ctx, "s1", "claude")
    add_rule(brain.ctx, "No edits to utils", "path", {"deny_write": ["**/utils.py"]})
    path = brain.repo / "apps/shop/shop/utils.py"
    path.write_text(path.read_text().replace("max(low, min(value, high))", "min(high, value)"))
    gates.post_edit(brain.ctx, gates.EditRequest(s.id, "claude", brain.repo, str(path), None, True))
    git(brain.repo, "add", "apps/shop/shop/utils.py")
    out = run("check", "--staged")
    assert out.exit_code == 1
    assert "logged m-0001 for the session" in out.output
    row = brain.db.execute("SELECT * FROM mistakes").fetchone()
    assert row["session_id"] == "s1" and row["detected_by"] == "check"
    run("check", "--staged")
    assert brain.db.execute("SELECT count(*) FROM mistakes").fetchone()[0] == 1


def test_report_cli(brain, monkeypatch, tmp_path):
    monkeypatch.chdir(brain.repo)
    runner = CliRunner()
    out = runner.invoke(cli, ["report", "--weeks", "2"], catch_exceptions=False)
    assert out.exit_code == 0 and "## Agent quality" in out.output
    data = json.loads(runner.invoke(cli, ["report", "--json"], catch_exceptions=False).output)
    assert len(data["weeks"]) == 4 and data["agent"]["total"]["sessions"] == 0
    md = tmp_path / "r.md"
    written = runner.invoke(cli, ["report", "--out", str(md), "--set-baseline"])
    assert written.exit_code == 0 and "baseline stored" in written.output
    assert md.read_text().startswith("# EsWorkflow report")
    again = runner.invoke(cli, ["report"], catch_exceptions=False)
    assert "| change" in again.output


def test_handoff_rate_cli(brain, monkeypatch):
    monkeypatch.chdir(brain.repo)
    runner = CliRunner()
    none = runner.invoke(cli, ["handoff", "rate", "good"])
    assert none.exit_code != 0 and "no handoff yet" in none.output
    handoff.write_handoff(brain.ctx, None, goal="lower floors")
    rated = runner.invoke(cli, ["handoff", "rate", "good"], catch_exceptions=False)
    assert rated.exit_code == 0 and "rated good" in rated.output
    assert brain.db.execute("SELECT rating FROM handoffs").fetchone()[0] == "good"
    assert "lower floors" in runner.invoke(cli, ["handoff"]).output
