"""Build and cache the cards that hooks are most likely to need (background job)."""

from __future__ import annotations

from esworkflow.cards import cache


def nodes_worth_warming(ctx) -> list[str]:
    rows = ctx.conn.execute(
        "SELECT node_id FROM flags UNION SELECT node_id FROM mistake_nodes "
        "UNION SELECT node_id FROM note_nodes"
    ).fetchall()
    ids = [r[0] for r in rows]
    return sorted(cache.with_descendants(ctx, ids))


def warm_cards(ctx) -> int:
    from esworkflow.embed.similar import card_detail
    from esworkflow.graph import query

    detail = card_detail(ctx)
    built = 0
    for node_id in nodes_worth_warming(ctx):
        if query.node(ctx, node_id) is None:
            continue
        cache.get(ctx, node_id, detail)
        built += 1
    return built
