"""Session rows. Hooks know the session id from the client payload; the MCP server does not
receive one and looks up the active session instead. Standard library only (hook path)."""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from esworkflow import db
from esworkflow.timeutil import utc_now

ACTIVE_WINDOW_HOURS = 12


@dataclass(frozen=True)
class Session:
    id: str
    provider: str
    worktree: str
    branch: str
    started_at: str
    last_seen_at: str
    ended_at: str | None
    stop_blocks: int
    last_message: str | None


def _row(row) -> Session | None:
    if row is None:
        return None
    return Session(
        id=row["id"],
        provider=row["provider"],
        worktree=row["worktree"],
        branch=row["branch"],
        started_at=row["started_at"],
        last_seen_at=row["last_seen_at"],
        ended_at=row["ended_at"],
        stop_blocks=row["stop_blocks"],
        last_message=row["last_message"],
    )


def get(ctx, session_id: str) -> Session | None:
    return _row(ctx.conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone())


def touch(ctx, session_id: str, provider: str, cwd: Path | None = None) -> Session:
    """Insert or update the session row. Every hook calls it."""
    now = utc_now()
    worktree = str(ctx.root)
    with db.transaction(ctx.conn):
        ctx.conn.execute(
            "INSERT INTO sessions(id, provider, worktree, branch, started_at, last_seen_at) "
            "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
            "last_seen_at = excluded.last_seen_at, branch = excluded.branch, "
            "worktree = excluded.worktree",
            (session_id, provider, worktree, ctx.branch, now, now),
        )
    return get(ctx, session_id)  # type: ignore[return-value]


def end(ctx, session_id: str) -> None:
    with db.transaction(ctx.conn):
        ctx.conn.execute(
            "UPDATE sessions SET ended_at = ?, last_seen_at = ? WHERE id = ?",
            (utc_now(), utc_now(), session_id),
        )


def set_last_message(ctx, session_id: str, text: str | None) -> None:
    with db.transaction(ctx.conn):
        ctx.conn.execute("UPDATE sessions SET last_message = ? WHERE id = ?", (text, session_id))


def add_stop_block(ctx, session_id: str) -> int:
    with db.transaction(ctx.conn):
        ctx.conn.execute(
            "UPDATE sessions SET stop_blocks = stop_blocks + 1 WHERE id = ?", (session_id,)
        )
    row = ctx.conn.execute("SELECT stop_blocks FROM sessions WHERE id = ?", (session_id,))
    return row.fetchone()[0]


def active(ctx, provider: str | None = None) -> Session:
    """The session an MCP call belongs to.

    1. `ES_SESSION_ID` when set; 2. the newest open session of this provider in this worktree,
    seen in the last 12 hours; 3. a new session `mcp-<uuid hex>` (provider from `ES_PROVIDER`,
    default `cli`).
    """
    provider = provider or os.environ.get("ES_PROVIDER") or "cli"
    explicit = os.environ.get("ES_SESSION_ID")
    if explicit:
        return get(ctx, explicit) or touch(ctx, explicit, provider)
    since = (datetime.now(UTC) - timedelta(hours=ACTIVE_WINDOW_HOURS)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    row = ctx.conn.execute(
        "SELECT * FROM sessions WHERE provider = ? AND worktree = ? AND ended_at IS NULL "
        "AND last_seen_at >= ? ORDER BY last_seen_at DESC, rowid DESC LIMIT 1",
        (provider, str(ctx.root), since),
    ).fetchone()
    if row is not None:
        return _row(row)  # type: ignore[return-value]
    return touch(ctx, f"mcp-{uuid.uuid4().hex}", provider)
