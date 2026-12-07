"""Embed the chunks that have no vector for the active model yet.

The embedding cache is keyed by `(content_hash, model_key)`: the same text on another branch, or
after a rebuild, costs no model call. Never called from a hook.
"""

from __future__ import annotations

import struct
import time
from dataclasses import dataclass
from pathlib import PurePosixPath

from esworkflow import db, gitutil
from esworkflow.embed import models, store
from esworkflow.timeutil import utc_now

MEMORY_KINDS = ("note", "episode", "mistake")


@dataclass
class EmbedReport:
    model: str | None = None
    seen: int = 0
    cache_hits: int = 0
    embedded: int = 0
    failed: int = 0
    removed: int = 0
    seconds: float = 0.0
    pending: int = 0  # left for the next run (time budget or failures)
    error: str | None = None
    skipped: str | None = None  # why nothing ran (no active model, no vectors)
    ready: bool = False

    @property
    def per_second(self) -> float:
        return self.embedded / self.seconds if self.seconds > 0 else 0.0


def pack(vector: list[float]) -> bytes:
    return struct.pack(f"<{len(vector)}f", *vector)


def unpack(blob: bytes) -> list[float]:
    return list(struct.unpack(f"<{len(blob) // 4}f", blob))


def branches(ctx) -> list[str]:
    names = [ctx.branch]
    try:
        default = gitutil.default_branch(ctx.root)
    except gitutil.GitError:
        default = ctx.branch
    if default not in names:
        names.append(default)
    return names


def top_dir(ctx, path: str | None) -> str:
    if not path:
        return ""
    p = PurePosixPath(path)
    for scope in ctx.config.scope:
        if scope in (".", ""):
            break
        try:
            p = p.relative_to(scope)
            break
        except ValueError:
            continue
    return p.parts[0] if len(p.parts) > 1 else ""


def match_path(row) -> str:
    """The path that `allow_paths` of a hosted model is checked against."""
    if row["kind"] == "code":
        return row["path"] or ""
    if row["kind"] in ("note", "claim") and row["path"]:
        return "vault/" + row["path"]  # vault notes and their claims
    return "memory"  # session notes, episodes, mistakes


def allowed(cfg: dict, row) -> bool:
    if str(cfg.get("kind") or "local") != "hosted":
        return True
    allow = [str(a) for a in cfg.get("allow_paths") or []]
    path = match_path(row)
    if path == "memory":
        return "memory" in allow
    return any(path.startswith(a) for a in allow if a != "memory")


def pending_rows(ctx, key: str, chunk_ids: list[int] | None = None) -> list:
    names = branches(ctx)
    marks = ",".join("?" * len(names))
    sql = (
        f"SELECT c.id, c.kind, c.path, c.branch, c.content_hash, c.text FROM chunks c "
        f"LEFT JOIN chunk_vectors cv ON cv.chunk_id = c.id AND cv.model_key = ? "
        f"WHERE (c.branch IN ({marks}) OR c.branch = '') "
        f"AND (cv.chunk_id IS NULL OR cv.content_hash != c.content_hash)"
    )
    params: list = [key, *names]
    if chunk_ids is not None:
        if not chunk_ids:
            return []
        sql += f" AND c.id IN ({','.join('?' * len(chunk_ids))})"
        params += list(chunk_ids)
    return ctx.conn.execute(sql + " ORDER BY c.id", params).fetchall()


def remove_orphans(ctx, model: models.Model) -> int:
    rows = ctx.conn.execute(
        "SELECT cv.chunk_id FROM chunk_vectors cv LEFT JOIN chunks c ON c.id = cv.chunk_id "
        "WHERE cv.model_key = ? AND c.id IS NULL",
        (model.key,),
    ).fetchall()
    ids = [r[0] for r in rows]
    if ids:
        with db.transaction(ctx.conn):
            store.delete(ctx.conn, model.table, ids)
            for i in range(0, len(ids), 500):
                part = ids[i : i + 500]
                ctx.conn.execute(
                    f"DELETE FROM chunk_vectors WHERE model_key = ? AND chunk_id IN "
                    f"({','.join('?' * len(part))})",
                    (model.key, *part),
                )
    return len(ids)


def _store(ctx, model: models.Model, row, vector: list[float], cache: bool) -> None:
    conn = ctx.conn
    if cache:
        conn.execute(
            "INSERT OR IGNORE INTO embed_cache(content_hash, model_key, embedding, created_at) "
            "VALUES (?, ?, ?, ?)",
            (row["content_hash"], model.key, pack(vector), utc_now()),
        )
    store.upsert(
        conn,
        model.table,
        row["id"],
        vector,
        row["kind"],
        row["branch"] or "",
        top_dir(ctx, row["path"] if row["kind"] == "code" else None),
    )
    conn.execute(
        "INSERT INTO chunk_vectors(chunk_id, model_key, content_hash, embedded_at) "
        "VALUES (?, ?, ?, ?) ON CONFLICT(chunk_id, model_key) DO UPDATE SET "
        "content_hash = excluded.content_hash, embedded_at = excluded.embedded_at",
        (row["id"], model.key, row["content_hash"], utc_now()),
    )


def embed_pending(
    ctx,
    *,
    limit: int | None = None,
    time_budget_s: float | None = None,
    chunk_ids: list[int] | None = None,
    model_key: str | None = None,
    client=None,
    progress=None,
) -> EmbedReport:
    """Embed missing or outdated chunks for the active model (or `model_key`). Never raises for
    server or vector problems: they end up in the report."""
    from esworkflow.embed.client import EmbedError

    key = model_key or ctx.config.embed_active
    report = EmbedReport(model=key or None)
    if not key:
        report.skipped = "no active embedding model ([embed] active is empty)"
        return report
    started = time.perf_counter()
    try:
        store.enable(ctx.conn)
        cfg = models.model_config(ctx, key)
        model = models.get(ctx, key)
        if client is None:
            client = models.client_for(ctx, key)
        if model is None:
            model = models.register(ctx, key, client.probe())
    except store.VectorsUnavailable as exc:
        report.skipped = str(exc)
        return report
    except (models.ModelError, EmbedError) as exc:
        report.error = str(exc)
        report.seconds = time.perf_counter() - started
        return report

    report.removed = remove_orphans(ctx, model)
    rows = [r for r in pending_rows(ctx, key, chunk_ids) if allowed(cfg, r)]
    report.seen = len(rows)
    if limit is not None:
        rows = rows[:limit]

    misses = []
    with db.transaction(ctx.conn):
        for row in rows:
            hit = ctx.conn.execute(
                "SELECT embedding FROM embed_cache WHERE content_hash = ? AND model_key = ?",
                (row["content_hash"], key),
            ).fetchone()
            if hit is None:
                misses.append(row)
                continue
            vector = unpack(hit[0])
            if len(vector) != model.dim:
                misses.append(row)
                continue
            _store(ctx, model, row, vector, cache=False)
            report.cache_hits += 1

    batch = max(1, ctx.config.embed_batch_size)
    for i in range(0, len(misses), batch):
        if time_budget_s is not None and time.perf_counter() - started > time_budget_s:
            break
        part = misses[i : i + batch]
        try:
            vectors = client.embed([r["text"] for r in part])
        except EmbedError as exc:
            report.failed += len(part)
            report.error = str(exc)
            break
        with db.transaction(ctx.conn):
            for row, vector in zip(part, vectors, strict=True):
                _store(ctx, model, row, vector, cache=True)
        report.embedded += len(part)
        if progress is not None:
            progress(report.cache_hits + report.embedded, len(rows))

    report.pending = len(pending_rows(ctx, key, chunk_ids))
    if chunk_ids is None and report.pending == 0 and report.error is None:
        if model.status != "ready":
            models.set_status(ctx, key, "ready")
        report.ready = True
    report.seconds = time.perf_counter() - started
    return report


def use_model(ctx, key: str, *, inline: bool = False, progress=None) -> EmbedReport | None:
    """Switch to model `key`: probe, create its table (status `building`), embed everything,
    mark it ready, set `[embed] active`, drop the old model's table. `locate` keeps using the
    old model until the new one is ready. Without `inline`, the work goes to a background job."""
    from esworkflow import jobs

    store.enable(ctx.conn)
    client = models.client_for(ctx, key)
    models.register(ctx, key, client.probe())
    if not inline:
        jobs.enqueue(ctx, "embed", f"use:{key}")
        jobs.start_background(ctx)
        return None
    report = embed_pending(ctx, model_key=key, client=client, progress=progress)
    if report.ready:
        finish_switch(ctx, key)
    return report


def finish_switch(ctx, key: str) -> None:
    from esworkflow import config as config_mod

    path = ctx.brain / config_mod.CONFIG_NAME
    config_mod.set_value(path, "embed", "active", key)
    ctx.config = config_mod.load_file(path)
    for row in ctx.conn.execute(
        "SELECT model_key, table_name FROM embed_models WHERE model_key != ?", (key,)
    ).fetchall():
        store.drop_table(ctx.conn, row["table_name"])
        with db.transaction(ctx.conn):
            ctx.conn.execute("DELETE FROM chunk_vectors WHERE model_key = ?", (row["model_key"],))
            ctx.conn.execute("DELETE FROM embed_models WHERE model_key = ?", (row["model_key"],))
