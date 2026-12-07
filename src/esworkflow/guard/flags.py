"""Flags on nodes: red (stop and ask), orange (warn with a card), watch (record only).

Only the CLI sets flags. No hook and no agent tool can set or remove one.
"""

from __future__ import annotations

from esworkflow import db
from esworkflow.graph import query
from esworkflow.timeutil import utc_now

LEVELS = ("red", "orange", "watch")


class FlagError(ValueError):
    pass


def set_flag(ctx, node_id: str, level: str, reason: str, set_by: str) -> None:
    if level not in LEVELS:
        raise FlagError(f"unknown flag level {level!r}: use one of {', '.join(LEVELS)}")
    if not reason or not reason.strip():
        raise FlagError("a flag needs a reason (--reason)")
    if query.node(ctx, node_id) is None:
        raise query.UnknownTarget(node_id, query.suggest(ctx, node_id))
    with db.transaction(ctx.conn):
        ctx.conn.execute(
            "INSERT INTO flags(node_id, level, reason, set_by, set_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(node_id) DO UPDATE SET level = excluded.level, "
            "reason = excluded.reason, set_by = excluded.set_by, set_at = excluded.set_at",
            (node_id, level, reason.strip(), set_by, utc_now()),
        )


def remove_flag(ctx, node_id: str) -> bool:
    with db.transaction(ctx.conn):
        cur = ctx.conn.execute("DELETE FROM flags WHERE node_id = ?", (node_id,))
    return cur.rowcount > 0


def list_flags(ctx) -> list[dict]:
    rows = ctx.conn.execute(
        "SELECT node_id, level, reason, set_by, set_at FROM flags "
        "ORDER BY CASE level WHEN 'red' THEN 0 WHEN 'orange' THEN 1 ELSE 2 END, node_id"
    ).fetchall()
    return [dict(r) for r in rows]
