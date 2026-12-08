import os
import time

import pytest

from esworkflow import jobs
from esworkflow.embed import store
from tests.conftest import use_fake_model


def test_enqueue_dedupes_and_runs(brain):
    ran = []
    a = jobs.enqueue(brain.ctx, "embed", "all")
    assert jobs.enqueue(brain.ctx, "embed", "all") == a
    jobs.enqueue(brain.ctx, "cards", "all")
    report = jobs.run_worker(
        brain.ctx,
        handlers={
            "embed": lambda ctx, t: ran.append(("embed", t)),
            "cards": lambda ctx, t: ran.append(("cards", t)),
        },
    )
    assert report.done == 2 and ran == [("embed", "all"), ("cards", "all")]
    assert jobs.counts(brain.ctx) == {"done": 2}


def test_failing_job_retried_then_failed(brain):
    calls = []

    def boom(ctx, target):
        calls.append(target)
        raise RuntimeError("server down")

    jobs.enqueue(brain.ctx, "embed", "all")
    report = jobs.run_worker(brain.ctx, handlers={"embed": boom})
    assert len(calls) == 3 and report.failed == 1 and report.retried == 2
    row = jobs.list_jobs(brain.ctx)[0]
    assert row["state"] == "failed" and "server down" in row["error"] and row["attempts"] == 3


def test_stale_running_job_is_requeued(brain):
    job = jobs.enqueue(brain.ctx, "embed", "all")
    brain.db.execute(
        "UPDATE jobs SET state = 'running', started_at = '2000-01-01T00:00:00Z' WHERE id = ?",
        (job,),
    )
    assert jobs.requeue_stale(brain.ctx) == 1
    assert jobs.counts(brain.ctx) == {"queued": 1}


def test_lock(brain):
    assert jobs.acquire_lock(brain.ctx)
    assert jobs.lock_holder(brain.ctx) == os.getpid()
    assert not jobs.acquire_lock(brain.ctx)
    jobs.release_lock(brain.ctx)
    assert jobs.lock_holder(brain.ctx) is None
    # a lock left by a process that no longer exists is stale
    jobs.lock_path(brain.ctx).write_text("999999")
    assert jobs.lock_holder(brain.ctx) is None
    assert jobs.acquire_lock(brain.ctx)
    jobs.release_lock(brain.ctx)


def test_no_background_without_jobs(brain):
    assert jobs.start_background(brain.ctx) is None


@pytest.mark.skipif(not store.available()[0], reason="sqlite-vec cannot load here")
def test_background_worker_embeds(brain, embed_server):
    from esworkflow.brain import queue_background

    use_fake_model(brain, embed_server)
    pid = queue_background(brain.ctx)
    assert pid
    deadline = time.time() + 60
    while time.time() < deadline:
        state = jobs.counts(brain.ctx)
        if (
            not state.get("queued")
            and not state.get("running")
            and jobs.lock_holder(brain.ctx) is None
        ):
            break
        time.sleep(0.3)
    assert jobs.counts(brain.ctx) == {"done": 2}, (brain.repo / ".es/logs/jobs.log").read_text()
    embedded = brain.db.execute("SELECT count(*) FROM chunk_vectors").fetchone()[0]
    assert embedded == brain.db.execute("SELECT count(*) FROM chunks").fetchone()[0]


def test_job_that_keeps_stopping_its_worker_fails(brain):
    poison = jobs.enqueue(brain.ctx, "embed", "all")
    other = jobs.enqueue(brain.ctx, "cards", "all")
    old = "2000-01-01T00:00:00Z"
    brain.db.execute(
        "UPDATE jobs SET state = 'running', started_at = ?, attempts = ? WHERE id = ?",
        (old, jobs.MAX_ATTEMPTS, poison),
    )
    brain.db.execute(
        "UPDATE jobs SET state = 'running', started_at = ?, attempts = 1 WHERE id = ?",
        (old, other),
    )
    assert jobs.requeue_stale(brain.ctx) == 1
    rows = {r["id"]: r for r in jobs.list_jobs(brain.ctx)}
    assert rows[poison]["state"] == "failed" and "stopped during this job" in rows[poison]["error"]
    assert rows[other]["state"] == "queued"


@pytest.mark.skipif(not store.available()[0], reason="sqlite-vec cannot load")
def test_init_timings_record_graph_stages_and_embeddings(brain, embed_server):
    from esworkflow.brain import read_init_timings

    timings = read_init_timings(brain.ctx)
    assert set(timings) >= {"started_at", "graph", "skeleton", "chunks", "embeddings"}
    assert timings["graph"] >= 0 and timings["embeddings"] is None
    use_fake_model(brain, embed_server)
    jobs.enqueue(brain.ctx, "embed", "all")
    report = jobs.run_worker(brain.ctx)
    assert report.done == 1
    done = read_init_timings(brain.ctx)
    assert done["embeddings"] is not None and done["embeddings"] >= 0
    assert done["graph"] == timings["graph"]
