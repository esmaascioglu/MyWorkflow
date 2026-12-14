"""`es status` health block (sprint 4 step 7.4)."""

import json
import os

from click.testing import CliRunner

from esworkflow.cli import cli
from esworkflow.overview import health
from esworkflow.timeutil import utc_now


def test_healthy_brain(brain):
    h = health(brain.ctx, {"vectors_available": None})
    assert h["problems"] == [] and h["schema_version"] == h["schema_latest"] == 8


def test_problems_and_fixes(brain, monkeypatch):
    ctx = brain.ctx
    now = utc_now()
    ctx.conn.execute(
        "INSERT INTO hook_log(session_id, provider, event, ms, error, created_at) "
        "VALUES ('s', 'claude', 'pre-edit', 1, 'boom', ?)",
        (now,),
    )
    ctx.conn.execute(
        "INSERT INTO jobs(kind, target, state, attempts, error, created_at, finished_at) "
        "VALUES ('embed', 'all', 'failed', 3, 'server down', ?, ?)",
        (now, now),
    )
    ctx.conn.execute(
        "INSERT INTO jobs(kind, target, state, attempts, error, created_at, finished_at) "
        "VALUES ('enrich', 'all', 'failed', 3, 'old failure', '2026-01-01T00:00:00Z', "
        "'2026-01-01T00:00:00Z')"
    )
    ctx.conn.execute(  # a later success clears the old enrich failure
        "INSERT INTO jobs(kind, target, state, attempts, created_at, finished_at) "
        "VALUES ('enrich', 'all', 'done', 1, ?, ?)",
        (now, now),
    )
    lock = ctx.brain / "run" / "jobs.lock"
    lock.parent.mkdir(exist_ok=True)
    lock.write_text("999999")  # no such process
    h = health(ctx, {"vectors_available": None})
    assert h["hook_errors_7d"] == 1 and h["failed_jobs"] == {"embed": 1} and h["stale_lock"]
    problems = [p["problem"] for p in h["problems"]]
    assert problems[0].startswith("1 hook error(s)")
    assert "failed embed job(s): server down" in problems[1]
    assert "stale worker lock" in problems[2]
    assert all(p["fix"] for p in h["problems"])
    monkeypatch.chdir(brain.repo)
    out = CliRunner().invoke(cli, ["status"], catch_exceptions=False)
    assert "health: schema 8" in out.output and "3 problem(s)" in out.output
    assert "fix: es jobs run (takes over the stale lock)" in out.output
    data = json.loads(CliRunner().invoke(cli, ["status", "--json"]).output)
    assert len(data["health"]["problems"]) == 3
    os.remove(lock)
