"""Vector lookups for mistakes: similar past mistakes for a node, and lesson matching.

Never imported on the hook path: hooks build cards without vector matches, and reuse a cached
vector card when the MCP server, the review or the background worker built one.
"""

from __future__ import annotations

import logging

from esworkflow.embed import models, store
from esworkflow.embed.client import cosine_from_distance

SIMILAR_MIN = 0.60
LESSON_MIN = 0.80
QUERY_TIMEOUT = 5.0
log = logging.getLogger("esworkflow.embed")


def usable(ctx, role: str = "code") -> models.Model | None:
    """The role's ready model when vectors can be used here, else None (never raises)."""
    try:
        model = models.ready(ctx, role)
        if model is None:
            return None
        store.enable(ctx.conn)
        return model
    except Exception as exc:  # noqa: BLE001 - vectors are optional
        log.info("vectors unavailable: %s", exc)
        return None


def card_detail(ctx) -> str:
    """The cache detail for a full card: 'full-vec' when vector matches can be added."""
    return "full-vec" if usable(ctx) is not None else "full"


def _chunk_vector(ctx, model, kind: str, ref_id: str, branch: str) -> list[float] | None:
    row = ctx.conn.execute(
        "SELECT id FROM chunks WHERE kind = ? AND ref_id = ? AND part = 0 AND branch = ?",
        (kind, ref_id, branch),
    ).fetchone()
    return store.get_vector(ctx.conn, model.table, row[0]) if row else None


def similar_mistakes(ctx, node_id: str, k: int = 5, minimum: float = SIMILAR_MIN):
    """[(mistake id, cosine)] near the node's first code chunk. Nothing is embedded: the
    stored vector of the node's code is the query."""
    model = usable(ctx)
    if model is None:
        return []
    query = _chunk_vector(ctx, model, "code", node_id, ctx.branch)
    if query is None:
        return []
    out = []
    for chunk_id, distance in store.knn(ctx.conn, model.table, query, k, "mistake", [""]):
        cosine = cosine_from_distance(distance)
        if cosine < minimum:
            continue
        row = ctx.conn.execute("SELECT ref_id FROM chunks WHERE id = ?", (chunk_id,)).fetchone()
        if row:
            out.append((row[0], cosine))
    return out


def text_vector(ctx, text: str, role: str = "text") -> list[float] | None:
    """One embedding call with a short timeout and no retries; None on any problem."""
    model = usable(ctx, role)
    if model is None:
        return None
    try:
        from esworkflow.embed.client import EmbedClient
        from esworkflow.embed.pipeline import allowed

        cfg = models.model_config(ctx, model.key)
        if not allowed(cfg, {"kind": "mistake", "path": None}):  # hosted without "memory"
            return None
        client = EmbedClient(
            cfg,
            timeout=min(QUERY_TIMEOUT, ctx.config.embed_timeout),
            retry_waits=(),
        )
        return client.embed([text])[0]
    except Exception as exc:  # noqa: BLE001
        log.info("no vector for lesson matching: %s", exc)
        return None


def lesson_match(ctx, kind: str, vector: list[float], minimum: float = LESSON_MIN) -> str | None:
    """The newest lesson of this kind with a mistake whose chunk is at least `minimum` similar
    (mistake against mistake: the text model)."""
    model = usable(ctx, "text")
    if model is None:
        return None
    for lesson in ctx.conn.execute(
        "SELECT id FROM lessons WHERE kind = ? ORDER BY last_seen DESC, id DESC", (kind,)
    ).fetchall():
        for (mistake_id,) in ctx.conn.execute(
            "SELECT id FROM mistakes WHERE lesson_id = ?", (lesson[0],)
        ).fetchall():
            other = _chunk_vector(ctx, model, "mistake", mistake_id, "")
            if other is None or len(other) != len(vector):
                continue
            if sum(a * b for a, b in zip(vector, other, strict=True)) >= minimum:
                return lesson[0]
    return None
