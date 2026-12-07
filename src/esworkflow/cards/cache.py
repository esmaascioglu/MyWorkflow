"""Card cache: `card_cache` rows keyed by the content hash of the node version.

Deleting the whole table never changes a card's text; it only costs a rebuild.
"""

from __future__ import annotations

from esworkflow import db


def with_descendants(ctx, node_ids: list[str]) -> list[str]:
    """The nodes and every node they contain (same file, id prefix)."""
    out: list[str] = []
    for node_id in node_ids:
        out.append(node_id)
        row = ctx.conn.execute(
            "SELECT path FROM node_versions WHERE branch = ? AND node_id = ? AND valid_to IS NULL",
            (ctx.branch, node_id),
        ).fetchone()
        if row is None:
            continue
        rows = ctx.conn.execute(
            "SELECT node_id FROM node_versions WHERE branch = ? AND path = ? "
            "AND valid_to IS NULL AND substr(node_id, 1, ?) = ?",
            (ctx.branch, row["path"], len(node_id) + 1, node_id + "."),
        ).fetchall()
        out += [r["node_id"] for r in rows]
    return list(dict.fromkeys(out))


def invalidate(ctx, node_ids: list[str]) -> int:
    ids = list(dict.fromkeys(node_ids))
    if not ids:
        return 0
    removed = 0
    with db.transaction(ctx.conn):
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            marks = ",".join("?" * len(chunk))
            cur = ctx.conn.execute(f"DELETE FROM card_cache WHERE node_id IN ({marks})", chunk)
            removed += cur.rowcount
    return removed


def invalidate_all(ctx) -> int:
    with db.transaction(ctx.conn):
        return ctx.conn.execute("DELETE FROM card_cache").rowcount
