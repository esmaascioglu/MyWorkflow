"""Card cache: `card_cache` rows keyed by the content hash of the node version.

Deleting the whole table never changes a card's text; it only costs a rebuild.
"""

from __future__ import annotations

from esworkflow import db
from esworkflow.cards.card import Card, build_card
from esworkflow.timeutil import utc_now


# Changes when the card text changes for the same node version (sprint 5: language and source
# kind in the header), so cards cached by an older version are rebuilt.
CARD_FORMAT = "2"


def _key(ctx, node_id: str) -> str | None:
    row = ctx.conn.execute(
        "SELECT content_hash FROM node_versions WHERE branch = ? AND node_id = ? "
        "AND valid_to IS NULL",
        (ctx.branch, node_id),
    ).fetchone()
    return f"{CARD_FORMAT}:{row['content_hash']}" if row else None


def get_with_status(ctx, node_id: str, detail: str = "full") -> tuple[Card, bool]:
    """(card, cache hit). A row is used only when its key equals the node's current hash."""
    key = _key(ctx, node_id)
    row = ctx.conn.execute(
        "SELECT card_key, text, token_count FROM card_cache WHERE node_id = ? AND branch = ? "
        "AND detail = ?",
        (node_id, ctx.branch, detail),
    ).fetchone()
    if row is not None and key is not None and row["card_key"] == key:
        return Card(node_id, row["text"], row["token_count"], detail), True
    card = build_card(ctx, node_id, detail)
    if key is not None:
        with db.transaction(ctx.conn):
            ctx.conn.execute(
                "INSERT INTO card_cache(node_id, branch, detail, card_key, text, token_count, "
                "built_at) VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(node_id, branch, detail) DO "
                "UPDATE SET card_key = excluded.card_key, text = excluded.text, "
                "token_count = excluded.token_count, built_at = excluded.built_at",
                (node_id, ctx.branch, detail, key, card.text, card.tokens, utc_now()),
            )
    return card, False


def cached(ctx, node_id: str, detail: str) -> Card | None:
    """A cached card only (never builds): used by hooks to reuse a 'full-vec' card."""
    key = _key(ctx, node_id)
    row = ctx.conn.execute(
        "SELECT card_key, text, token_count FROM card_cache WHERE node_id = ? AND branch = ? "
        "AND detail = ?",
        (node_id, ctx.branch, detail),
    ).fetchone()
    if row is not None and key is not None and row["card_key"] == key:
        return Card(node_id, row["text"], row["token_count"], "full")
    return None


def get(ctx, node_id: str, detail: str = "full") -> Card:
    return get_with_status(ctx, node_id, detail)[0]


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
