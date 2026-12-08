"""Background jobs: a queue in SQLite and one worker per brain.

The worker holds `.es/run/jobs.lock` (created with O_CREAT | O_EXCL, holding its pid). A lock whose
process no longer exists is stale and may be replaced. `start_background` starts `es jobs run` as a
detached child process; this works the same on macOS and Linux. A stopped worker loses nothing:
`running` jobs older than 10 minutes go back to `queued`.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from esworkflow import db
from esworkflow.timeutil import utc_now

MAX_ATTEMPTS = 3
STALE_MINUTES = 10
KINDS = ("embed", "enrich", "cards", "sync")


@dataclass
class WorkerReport:
    done: int = 0
    failed: int = 0
    retried: int = 0
    stopped: bool = False
    errors: list[str] = field(default_factory=list)


_stop_requested = False


def _handle_term(signum, frame) -> None:  # noqa: ARG001
    global _stop_requested
    _stop_requested = True


# ---- queue -------------------------------------------------------------------------------


def enqueue(ctx, kind: str, target: str = "all") -> int:
    """Queue a job; a queued job with the same kind and target is reused."""
    if kind not in KINDS:
        raise ValueError(f"unknown job kind {kind!r}")
    with db.transaction(ctx.conn):
        row = ctx.conn.execute(
            "SELECT id FROM jobs WHERE kind = ? AND target = ? AND state = 'queued'",
            (kind, target),
        ).fetchone()
        if row is not None:
            return row[0]
        cur = ctx.conn.execute(
            "INSERT INTO jobs(kind, target, created_at) VALUES (?, ?, ?)",
            (kind, target, utc_now()),
        )
        return cur.lastrowid


def requeue_stale(ctx, minutes: int = STALE_MINUTES) -> int:
    """Put `running` jobs of a stopped worker back in the queue; a job that was already started
    MAX_ATTEMPTS times (it may be what stops the worker) fails instead."""
    before = (datetime.now(UTC) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db.transaction(ctx.conn):
        ctx.conn.execute(
            "UPDATE jobs SET state = 'failed', finished_at = ?, error = 'the worker stopped "
            "during this job ' || attempts || ' times' WHERE state = 'running' "
            "AND started_at < ? AND attempts >= ?",
            (utc_now(), before, MAX_ATTEMPTS),
        )
        return ctx.conn.execute(
            "UPDATE jobs SET state = 'queued' WHERE state = 'running' AND started_at < ?",
            (before,),
        ).rowcount


def counts(ctx) -> dict[str, int]:
    rows = ctx.conn.execute("SELECT state, count(*) AS c FROM jobs GROUP BY state").fetchall()
    return {r["state"]: r["c"] for r in rows}


def list_jobs(ctx, limit: int = 30) -> list[dict]:
    rows = ctx.conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def has_queued(ctx, kinds: tuple[str, ...] | None = None) -> bool:
    sql, params = "SELECT 1 FROM jobs WHERE state = 'queued'", ()
    if kinds:
        sql += f" AND kind IN ({','.join('?' * len(kinds))})"
        params = tuple(kinds)
    return ctx.conn.execute(sql + " LIMIT 1", params).fetchone() is not None


# ---- lock --------------------------------------------------------------------------------


def lock_path(ctx) -> Path:
    return ctx.brain / "run" / "jobs.lock"


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def lock_holder(ctx) -> int | None:
    """The pid of a live worker, or None (a stale lock counts as free)."""
    path = lock_path(ctx)
    try:
        pid = int(path.read_text().strip() or "0")
    except (OSError, ValueError):
        return None
    return pid if pid > 0 and _alive(pid) else None


def acquire_lock(ctx) -> bool:
    path = lock_path(ctx)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            if lock_holder(ctx) is not None:
                return False
            try:
                path.unlink()  # stale: its process is gone
            except FileNotFoundError:
                pass
            continue
        with os.fdopen(fd, "w") as fh:
            fh.write(str(os.getpid()))
        return True
    return False


def release_lock(ctx) -> None:
    path = lock_path(ctx)
    try:
        if path.read_text().strip() == str(os.getpid()):
            path.unlink()
    except (OSError, ValueError):
        pass


# ---- worker ------------------------------------------------------------------------------


def _handlers() -> dict[str, Callable]:
    def embed(ctx, target: str) -> None:
        from esworkflow.embed.pipeline import embed_pending, finish_switch

        if target.startswith("use:"):  # use:<role>:<model key>
            from esworkflow.embed.models import ROLE_KINDS
            from esworkflow.embed.pipeline import role_names

            role, key = target[len("use:") :].split(":", 1)
            kinds = tuple(sorted({k for r in role_names(role) for k in ROLE_KINDS[r]}))
            report = embed_pending(ctx, model_key=key, kinds=kinds)
            if report.error:
                raise RuntimeError(report.error)
            if report.ready:
                finish_switch(ctx, key, role)
            return
        report = embed_pending(ctx)
        if report.error:
            raise RuntimeError(report.error)
        if report.ready:
            from esworkflow.brain import record_embeddings_complete

            record_embeddings_complete(ctx)

    def enrich(ctx, target: str) -> None:
        from esworkflow.enrich.job import run_enrich_job

        run_enrich_job(ctx, target)

    def cards(ctx, target: str) -> None:
        from esworkflow.cards.warm import warm_cards

        warm_cards(ctx)

    def sync(ctx, target: str) -> None:
        from esworkflow.vault.sync import sync_vault

        sync_vault(ctx)

    return {"embed": embed, "enrich": enrich, "cards": cards, "sync": sync}


def run_worker(
    ctx,
    kinds: tuple[str, ...] | None = None,
    *,
    max_seconds: float | None = None,
    handlers: dict[str, Callable] | None = None,
) -> WorkerReport:
    """Run queued jobs one by one until the queue is empty (or time or a stop signal ends it).
    The caller holds the lock."""
    global _stop_requested
    _stop_requested = False
    handlers = handlers or _handlers()
    report = WorkerReport()
    started = time.monotonic()
    requeue_stale(ctx)
    while not _stop_requested:
        if max_seconds is not None and time.monotonic() - started > max_seconds:
            break
        sql = "SELECT * FROM jobs WHERE state = 'queued'"
        params: tuple = ()
        if kinds:
            sql += f" AND kind IN ({','.join('?' * len(kinds))})"
            params = tuple(kinds)
        job = ctx.conn.execute(sql + " ORDER BY id LIMIT 1", params).fetchone()
        if job is None:
            break
        with db.transaction(ctx.conn):
            ctx.conn.execute(
                "UPDATE jobs SET state = 'running', started_at = ?, attempts = attempts + 1, "
                "error = NULL WHERE id = ?",
                (utc_now(), job["id"]),
            )
        try:
            handlers[job["kind"]](ctx, job["target"])
        except Exception as exc:  # noqa: BLE001 - a job failure must not stop the worker
            error = f"{type(exc).__name__}: {exc}"[:1000]
            attempts = job["attempts"] + 1
            state = "failed" if attempts >= MAX_ATTEMPTS else "queued"
            with db.transaction(ctx.conn):
                ctx.conn.execute(
                    "UPDATE jobs SET state = ?, error = ?, finished_at = ? WHERE id = ?",
                    (state, error, utc_now() if state == "failed" else None, job["id"]),
                )
            if state == "failed":
                report.failed += 1
                report.errors.append(f"job {job['id']} ({job['kind']}): {error}")
                _log(ctx, f"job {job['id']} failed: {error}\n{traceback.format_exc()}")
            else:
                report.retried += 1
            continue
        with db.transaction(ctx.conn):
            ctx.conn.execute(
                "UPDATE jobs SET state = 'done', finished_at = ? WHERE id = ?",
                (utc_now(), job["id"]),
            )
        report.done += 1
    report.stopped = _stop_requested
    return report


def run_with_lock(ctx, kinds=None, *, max_seconds=None) -> WorkerReport | None:
    """The `es jobs run` entry: None when another worker holds the lock."""
    if not acquire_lock(ctx):
        return None
    previous = signal.signal(signal.SIGTERM, _handle_term)
    try:
        return run_worker(ctx, kinds, max_seconds=max_seconds)
    finally:
        signal.signal(signal.SIGTERM, previous)
        release_lock(ctx)


def _log(ctx, text: str) -> None:
    try:
        logs = ctx.brain / "logs"
        logs.mkdir(mode=0o700, exist_ok=True)
        with open(logs / "jobs.log", "a", encoding="utf-8") as fh:
            fh.write(f"--- {utc_now()} {text}\n")
    except OSError:
        pass


def start_background(ctx) -> int | None:
    """Start `es jobs run` detached when jobs are queued and no worker runs. Returns the pid."""
    if not has_queued(ctx) or lock_holder(ctx) is not None:
        return None
    from esworkflow.adapters.claude_setup import SetupError, executable

    try:
        es = executable("es")
    except SetupError:
        return None
    logs = ctx.brain / "logs"
    logs.mkdir(mode=0o700, exist_ok=True)
    with open(logs / "jobs.log", "a", encoding="utf-8") as out:
        proc = subprocess.Popen(
            [str(es), "jobs", "run"],
            cwd=ctx.root,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=out,
            start_new_session=True,
        )
    return proc.pid


def stop_worker(ctx) -> int | None:
    pid = lock_holder(ctx)
    if pid is None:
        return None
    os.kill(pid, signal.SIGTERM)
    return pid
