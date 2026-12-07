"""Episodes: the record of one agent session."""

from __future__ import annotations

import json

from esworkflow import db, sessions
from esworkflow.memory import handoff as handoff_mod


def _files(ctx, node_ids: list[str]) -> list[str]:
    files: list[str] = []
    for node_id in node_ids:
        row = ctx.conn.execute(
            "SELECT path FROM node_versions WHERE node_id = ? ORDER BY valid_from DESC LIMIT 1",
            (node_id,),
        ).fetchone()
        if row and row["path"] not in files:
            files.append(row["path"])
    return files


def write_episode(ctx, session) -> int:
    session_id = session if isinstance(session, str) else session.id
    row = sessions.get(ctx, session_id)
    nodes = handoff_mod.changed_nodes(ctx, session_id)
    files = _files(ctx, nodes)
    n_mistakes = ctx.conn.execute(
        "SELECT count(*) FROM mistakes WHERE session_id = ?", (session_id,)
    ).fetchone()[0]
    own = handoff_mod.own_latest(ctx, session_id)
    goal = own.goal if own and not own.mechanical else "no handoff"
    mistakes_part = f"{n_mistakes} mistake{'s' if n_mistakes != 1 else ''} logged"
    summary = (
        f"{goal}: changed {len(nodes)} node{'s' if len(nodes) != 1 else ''} in {len(files)} "
        f"file{'s' if len(files) != 1 else ''}, {mistakes_part}"
    )
    provider = row.provider if row else None
    with db.transaction(ctx.conn):
        ctx.conn.execute(
            "INSERT INTO episodes(session_id, provider, branch, started_at, ended_at, summary, "
            "nodes, files) VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(session_id) DO UPDATE "
            "SET provider = excluded.provider, branch = excluded.branch, "
            "started_at = excluded.started_at, ended_at = excluded.ended_at, "
            "summary = excluded.summary, nodes = excluded.nodes, files = excluded.files",
            (
                session_id,
                provider,
                row.branch if row else ctx.branch,
                row.started_at if row else None,
                row.ended_at if row else None,
                summary,
                json.dumps(nodes),
                json.dumps(files),
            ),
        )
        episode_id = ctx.conn.execute(
            "SELECT id FROM episodes WHERE session_id = ?", (session_id,)
        ).fetchone()[0]
    from esworkflow.search import fts

    text = f"{provider or 'session'} {session_id}: {summary}. Nodes: {', '.join(nodes)}"
    fts.upsert_chunk(ctx, "episode", session_id, text)
    return episode_id
