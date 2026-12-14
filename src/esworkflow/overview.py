"""Library functions behind `es status`, `es why` and `es history`."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path

from esworkflow.graph import query
from esworkflow.graph.export import graph_counts
from esworkflow.graph.lang import language_for
from esworkflow.vault import skeleton


def status(ctx) -> dict:
    from esworkflow.graph.index import language_stats

    conn = ctx.conn
    counts = graph_counts(ctx)
    since = (datetime.now(UTC) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    notes_total = edited = 0
    vault = skeleton.vault_dir(ctx)
    for r in conn.execute("SELECT path, generated_by, generated_hash FROM docs"):
        notes_total += 1
        file = vault / r["path"]
        if file.is_file() and r["generated_hash"]:
            digest = "sha1:" + hashlib.sha1(file.read_bytes()).hexdigest()
            if digest != r["generated_hash"]:
                edited += 1
    chunks = {
        r["kind"]: r["c"]
        for r in conn.execute("SELECT kind, count(*) AS c FROM chunks GROUP BY kind")
    }
    return {
        "root": str(ctx.root),
        "brain": str(ctx.brain),
        "scope": list(ctx.config.scope),
        "source_roots": list(ctx.config.source_roots),
        "branch": ctx.branch,
        "snapshots": conn.execute(
            "SELECT count(*) FROM snapshots WHERE branch = ?", (ctx.branch,)
        ).fetchone()[0],
        "files": conn.execute(
            "SELECT count(*) FROM files WHERE branch = ?", (ctx.branch,)
        ).fetchone()[0],
        "syntax_errors": conn.execute(
            "SELECT count(*) FROM files WHERE branch = ? AND error IS NOT NULL", (ctx.branch,)
        ).fetchone()[0],
        **counts,
        "languages": {
            language: {"files": s["files"], "nodes": s["nodes"]}
            for language, s in language_stats(ctx).items()
        },
        "notes": notes_total,
        "notes_skeleton": notes_total - edited,
        "notes_edited": edited,
        "chunks": chunks,
        "flags": conn.execute("SELECT count(*) FROM flags").fetchone()[0],
        "rules": conn.execute("SELECT count(*) FROM rules WHERE active = 1").fetchone()[0],
        "hook_errors_7d": conn.execute(
            "SELECT count(*) FROM hook_log WHERE error IS NOT NULL AND created_at >= ?",
            (since,),
        ).fetchone()[0],
        **memory_status(ctx, since),
    }


def memory_status(ctx, since: str) -> dict:
    conn = ctx.conn
    sessions_by_provider = {
        r["provider"]: r["c"]
        for r in conn.execute(
            "SELECT provider, count(*) AS c FROM sessions WHERE last_seen_at >= ? "
            "GROUP BY provider ORDER BY provider",
            (since,),
        )
    }
    reviews = conn.execute(
        "SELECT count(*) AS total, count(submitted_at) AS submitted FROM reviews"
    ).fetchone()
    lessons = {
        r["status"]: r["c"]
        for r in conn.execute("SELECT status, count(*) AS c FROM lessons GROUP BY status")
    }
    cards = conn.execute(
        "SELECT coalesce(sum(cards), 0) AS cards, coalesce(sum(cache_hits), 0) AS hits, "
        "coalesce(sum(cache_misses), 0) AS misses, coalesce(sum(tokens_added), 0) AS tokens "
        "FROM hook_log WHERE created_at >= ?",
        (since,),
    ).fetchone()
    looked_up = cards["hits"] + cards["misses"]
    return {
        "sessions_7d": sessions_by_provider,
        "reviews": reviews["total"],
        "reviews_submitted": reviews["submitted"],
        "mistakes": conn.execute("SELECT count(*) FROM mistakes").fetchone()[0],
        "notes_memory": conn.execute(
            "SELECT count(*) FROM notes WHERE status = 'active'"
        ).fetchone()[0],
        "lessons": lessons,
        "cards_sent_7d": cards["cards"],
        "card_tokens_7d": cards["tokens"],
        "card_cache_hit_rate_7d": round(cards["hits"] / looked_up, 3) if looked_up else None,
        "handoffs": conn.execute("SELECT count(*) FROM handoffs").fetchone()[0],
        "jobs": {
            r["state"]: r["c"]
            for r in conn.execute("SELECT state, count(*) AS c FROM jobs GROUP BY state")
        },
        **retrieval_status(ctx),
    }


def retrieval_status(ctx) -> dict:
    """Sprint 3: embeddings, notes by status and enrichment. Loads no extension unless a
    model is configured."""
    from esworkflow.embed.models import ROLE_KINDS

    conn = ctx.conn
    roles = {}
    for role, key in ctx.config.embed_roles.items():
        model = conn.execute(
            "SELECT dim, status FROM embed_models WHERE model_key = ?", (key,)
        ).fetchone()
        kinds = ROLE_KINDS[role]
        marks = ",".join("?" * len(kinds))
        total = conn.execute(
            f"SELECT count(*) FROM chunks WHERE kind IN ({marks})", kinds
        ).fetchone()[0]
        done = conn.execute(
            f"SELECT count(*) FROM chunk_vectors cv JOIN chunks c ON c.id = cv.chunk_id "
            f"WHERE cv.model_key = ? AND c.kind IN ({marks})",
            (key, *kinds),
        ).fetchone()[0]
        roles[role] = {
            "model": key,
            "state": model["status"] if model else "not built",
            "dim": model["dim"] if model else None,
            "embedded_share": round(done / total, 3) if total else None,
        }
    vectors, reason = (None, None)
    if roles or conn.execute("SELECT 1 FROM embed_models LIMIT 1").fetchone():
        from esworkflow.embed import store

        vectors, reason = store.available()
    notes = {
        r["status"]: r["c"]
        for r in conn.execute(
            "SELECT status, count(*) AS c FROM docs WHERE coalesce(generated_by, '') "
            "!= 'es-skeleton' GROUP BY status"
        )
    }
    internal = conn.execute(
        "SELECT count(*) FROM node_versions nv JOIN nodes n ON n.id = nv.node_id WHERE "
        "nv.branch = ? AND nv.valid_to IS NULL AND n.kind IN ('function', 'method', 'class')",
        (ctx.branch,),
    ).fetchone()[0]
    enriched = conn.execute(
        "SELECT count(*) FROM docs WHERE generated_by = 'es-enrich'"
    ).fetchone()[0]
    return {
        "embed_roles": roles,
        "vectors_available": vectors,
        "vectors_reason": None if vectors else reason,
        "notes_by_status": notes,
        "enriched_notes": enriched,
        "enriched_share": round(enriched / internal, 3) if internal else 0.0,
        "enrich_enabled": ctx.config.enrich_enabled,
    }


def note_for(ctx, node_id: str) -> Path | None:
    row = ctx.conn.execute(
        "SELECT d.path FROM docs d WHERE d.type = 'symbol' AND d.node_ids = ?",
        (f'["{node_id}"]',),
    ).fetchone()
    if row is None:
        return None
    path = skeleton.vault_dir(ctx) / row["path"]
    return path if path.exists() else None


def describe(ctx, node_id: str) -> dict:
    info = query.node(ctx, node_id)
    if info is None:
        raise query.UnknownTarget(node_id, query.suggest(ctx, node_id))
    flag = query.effective_flag(ctx, node_id)
    note = note_for(ctx, node_id)
    return {
        "id": node_id,
        "kind": info["kind"],
        "language": info["language"],
        "source_kind": info["source_kind"],
        "path": info["path"],
        "start_line": info["start_line"],
        "end_line": info["end_line"],
        "doc": info["doc"],
        "flag": flag.level if flag else None,
        "flag_reason": flag.reason if flag else None,
        "flag_on": flag.node_id if flag else None,
        "callers": query.callers(ctx, node_id),
        "callees": query.callees(ctx, node_id),
        "unresolved_calls": [
            t for t in query.callees(ctx, node_id, internal_only=False) if not query.is_internal(t)
        ],
        "tests": query.tests_for(ctx, node_id),
        "note": str(note) if note else None,
    }


def history(ctx, target: str | None, limit: int = 20) -> dict:
    conn = ctx.conn
    if target is None:
        rows = conn.execute(
            "SELECT id, branch, commit_sha, dirty, kind, session_id, author, created_at "
            "FROM snapshots WHERE branch = ? ORDER BY id DESC LIMIT ?",
            (ctx.branch, limit),
        ).fetchall()
        return {"kind": "project", "snapshots": [dict(r) for r in rows]}

    try:
        kind, _ = query.resolve_target(ctx, target)
    except query.UnknownTarget:  # a deleted node or file still has a history
        kind = "file" if language_for(target) is not None else "node"
    if kind == "file":
        where, params = "nv.path = ?", (target,)
    else:
        where, params = "nv.node_id = ?", (target,)
    rows = conn.execute(
        "SELECT nv.node_id, nv.content_hash, nv.valid_from, nv.valid_to, nv.path "
        f"FROM node_versions nv WHERE nv.branch = ? AND {where} ORDER BY nv.valid_from",
        (ctx.branch, *params),
    ).fetchall()
    if not rows:
        raise query.UnknownTarget(target, query.suggest(ctx, target))
    snaps = {
        r["id"]: dict(r)
        for r in conn.execute("SELECT * FROM snapshots WHERE branch = ?", (ctx.branch,))
    }
    events = []
    seen: set[str] = set()
    for r in rows:
        node_id = r["node_id"]
        change = "modified" if node_id in seen else "added"
        seen.add(node_id)
        events.append(_event(snaps.get(r["valid_from"]), node_id, change, r["valid_from"]))
    for r in rows:
        later = any(o["node_id"] == r["node_id"] and o["valid_from"] == r["valid_to"] for o in rows)
        if r["valid_to"] is not None and not later:
            events.append(_event(snaps.get(r["valid_to"]), r["node_id"], "deleted", r["valid_to"]))
    events.sort(key=lambda e: (e["snapshot_id"], e["node_id"]), reverse=True)
    return {"kind": kind, "target": target, "events": events[:limit]}


def _event(snap: dict | None, node_id: str, change: str, snap_id: int) -> dict:
    snap = snap or {}
    return {
        "snapshot_id": snap_id,
        "date": snap.get("created_at"),
        "commit": snap.get("commit_sha"),
        "dirty": bool(snap.get("dirty")),
        "author": snap.get("author"),
        "session": snap.get("session_id"),
        "node_id": node_id,
        "change": change,
    }


def health(ctx, data: dict | None = None) -> dict:
    """The health block of `es status`: one line per problem with the command that fixes it."""
    from esworkflow import db, jobs

    conn = ctx.conn
    since = (datetime.now(UTC) - timedelta(days=7)).strftime("%Y-%m-%dT%H:%M:%SZ")
    problems: list[dict] = []
    hook_errors = conn.execute(
        "SELECT count(*) FROM hook_log WHERE error IS NOT NULL AND created_at >= ?", (since,)
    ).fetchone()[0]
    if hook_errors:
        problems.append(
            {
                "problem": f"{hook_errors} hook error(s) in the last 7 days (they failed open)",
                "fix": f"read {ctx.brain / 'logs' / 'hook-errors.log'}",
            }
        )
    failed = conn.execute(
        "SELECT j.kind, count(*) AS n, max(j.error) AS error FROM jobs j WHERE j.state = 'failed' "
        "AND coalesce(j.finished_at, '') > coalesce((SELECT max(d.finished_at) FROM jobs d "
        "WHERE d.kind = j.kind AND d.state = 'done'), '') GROUP BY j.kind ORDER BY j.kind"
    ).fetchall()
    for r in failed:
        problems.append(
            {
                "problem": f"{r['n']} failed {r['kind']} job(s): {(r['error'] or '')[:120]}",
                "fix": "es jobs list (the error), then es index (queues the jobs again)",
            }
        )
    lock = jobs.lock_path(ctx)
    stale_lock = lock.exists() and jobs.lock_holder(ctx) is None
    if stale_lock:
        problems.append(
            {
                "problem": f"stale worker lock {lock} (its process is gone)",
                "fix": "es jobs run (takes over the stale lock)",
            }
        )
    vectors = (data or {}).get("vectors_available")
    if ctx.config.embed_roles and vectors is False:
        problems.append(
            {
                "problem": f"vectors unavailable: {(data or {}).get('vectors_reason')}",
                "fix": "uv sync (installs sqlite-vec), or a Python whose sqlite3 can load "
                "extensions",
            }
        )
    skipped = _skipped_problems(ctx)
    problems += skipped
    version = db.schema_version(conn)
    latest = max(n for n, _ in db.migrations())
    if version < latest:
        problems.append(
            {
                "problem": f"database schema {version}, this es expects {latest}",
                "fix": "es index (opens the brain read-write and migrates it)",
            }
        )
    return {
        "hook_errors_7d": hook_errors,
        "failed_jobs": {r["kind"]: r["n"] for r in failed},
        "stale_lock": stale_lock,
        "vectors_available": vectors,
        "schema_version": version,
        "schema_latest": latest,
        "skipped_files": {k: v for p in skipped for k, v in p["files"].items()},
        "problems": [{k: v for k, v in p.items() if k != "files"} for p in problems],
    }


def _skipped_problems(ctx) -> list[dict]:
    """One problem per install command: files the last full walk left out because the parser of
    their language is not installed."""
    from esworkflow.graph.index import skipped_files
    from esworkflow.graph.lang import REGISTRY

    by_hint: dict[str, dict[str, int]] = {}
    for name, n in skipped_files(ctx).items():
        language = REGISTRY.get(name)
        if n and language is not None and not language.available() and language.install_hint:
            by_hint.setdefault(language.install_hint, {})[name] = n
    out = []
    for hint, files in sorted(by_hint.items()):
        what = ", ".join(f"{n} {name}" for name, n in sorted(files.items()))
        out.append(
            {
                "problem": f"files not indexed because their parser is not installed: {what}",
                "fix": hint,
                "files": files,
            }
        )
    return out
