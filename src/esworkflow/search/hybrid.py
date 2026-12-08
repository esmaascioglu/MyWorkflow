"""Hybrid search behind `locate`: keyword list + vector list, reciprocal rank fusion, and a
small boost for nodes that call or are called by the best results.

Vectors are optional: with no ready model, no extension or a server that does not answer, the
result is the keyword result. Source text is never returned.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass

from esworkflow.search.fts import Hit, search_chunks

LIST_SIZE = 30
TOP_FOR_BOOST = 5
QUERY_TIMEOUT = 5.0
KINDS = ("code", "note", "claim", "episode", "mistake")

log = logging.getLogger("esworkflow.search")


def fuse(lists: list[list[int]], rrf_k: int = 60) -> dict[int, float]:
    """Reciprocal rank fusion: score = sum of 1 / (rrf_k + rank), ranks start at 1."""
    scores: dict[int, float] = defaultdict(float)
    for ranked in lists:
        for rank, item in enumerate(ranked, start=1):
            scores[item] += 1.0 / (rrf_k + rank)
    return dict(scores)


def boost(
    scores: dict[str, float],
    neighbours: dict[str, set[str]],
    factor: float,
    top: int = TOP_FOR_BOOST,
) -> dict[str, float]:
    """Add `factor * score(top node)` to every other candidate with a direct `calls` edge to
    or from one of the `top` best candidates. Never adds a candidate, and a boosted candidate
    never passes the top node that boosted it (with rrf_k = 60 the fused scores are so close
    that an uncapped boost would lift a caller above the actual match)."""
    best = sorted(scores, key=lambda key: -scores[key])[:top]
    out = dict(scores)
    for top_key in best:
        cap = scores[top_key] * (1 - 1e-9)
        for other in neighbours.get(top_key, set()):
            if other in scores and other not in best:
                out[other] = max(out[other], min(out[other] + factor * scores[top_key], cap))
    return out


def _model_kinds(ctx, kinds: list[str] | None) -> dict[str, list[str]]:
    """{ready model key: kinds it answers} for this search: the code model answers code, the
    text model notes, claims, episodes and mistakes (one model may answer both)."""
    from esworkflow.embed import models

    wanted = set(kinds or KINDS)
    out: dict[str, list[str]] = {}
    for role in models.ROLES:
        model = models.ready(ctx, role)
        if model is None:
            continue
        for kind in models.SEARCH_KINDS[role]:
            if kind in wanted and kind not in out.setdefault(model.key, []):
                out[model.key].append(kind)
    return {key: found for key, found in out.items() if found}


def vector_lists(ctx, query: str, kinds: list[str] | None) -> list[list[int]]:
    """One list of chunk ids per model, ranked by vector distance. A model that cannot answer
    (server down, no vectors) is left out; the others still count."""
    from esworkflow.embed import models, pipeline, query_cache, store
    from esworkflow.embed.client import EmbedClient

    plan = _model_kinds(ctx, kinds)
    if not plan:
        return []
    store.enable(ctx.conn)
    branches = [*pipeline.branches(ctx), ""]
    lists = []
    for key, model_kinds in plan.items():
        model = models.get(ctx, key)
        vector = query_cache.get(ctx, key, query)
        if vector is None:
            try:
                cfg = models.model_config(ctx, key)
                client = EmbedClient(
                    cfg, timeout=min(QUERY_TIMEOUT, ctx.config.embed_timeout), retry_waits=()
                )
                vector = client.embed([query], as_query=True)[0]
            except Exception as exc:  # noqa: BLE001 - this model is skipped, keyword still works
                log.info("vector search with %s unavailable: %s", key, exc)
                continue
            query_cache.put(ctx, key, query, vector)
        found: list[tuple[float, int]] = []
        for kind in model_kinds:
            found += [
                (d, cid)
                for cid, d in store.knn(ctx.conn, model.table, vector, LIST_SIZE, kind, branches)
            ]
        found.sort()
        lists.append([cid for _, cid in found[:LIST_SIZE]])
    return lists


def _neighbours(ctx, node_ids: list[str]) -> dict[str, set[str]]:
    out: dict[str, set[str]] = defaultdict(set)
    if not node_ids:
        return out
    marks = ",".join("?" * len(node_ids))
    for r in ctx.conn.execute(
        f"SELECT source, target FROM edges WHERE branch = ? AND type = 'calls' "
        f"AND valid_to IS NULL AND (source IN ({marks}) OR target IN ({marks}))",
        (ctx.branch, *node_ids, *node_ids),
    ):
        out[r["source"]].add(r["target"])
        out[r["target"]].add(r["source"])
    return out


@dataclass
class Ranked:
    key: str  # node id, or "<kind>:<ref id>" for records without a node
    score: float
    source: str  # fts | vec | both
    row: object  # the best chunk row


def rank(ctx, keyword: list[int], *vector_lists: list[int]) -> list[Ranked]:
    """Fuse the keyword list with one vector list per model (reciprocal rank fusion), map
    chunks to nodes (best chunk wins), apply the graph boost. Used by `locate` and the
    benchmark."""
    chunk_scores = fuse([keyword, *vector_lists], ctx.config.rrf_k)
    if not chunk_scores:
        return []
    in_keyword = set(keyword)
    in_vector = {cid for found in vector_lists for cid in found}

    ids = list(chunk_scores)
    rows = {}
    for i in range(0, len(ids), 500):
        part = ids[i : i + 500]
        for r in ctx.conn.execute(
            f"SELECT id, kind, ref_id, node_id, path, text FROM chunks WHERE id IN "
            f"({','.join('?' * len(part))})",
            part,
        ):
            rows[r["id"]] = r

    scores: dict[str, float] = {}
    best_chunk: dict[str, int] = {}
    sources: dict[str, set[str]] = defaultdict(set)
    for chunk_id, score in chunk_scores.items():
        row = rows.get(chunk_id)
        if row is None:
            continue
        key = row["node_id"] or f"{row['kind']}:{row['ref_id']}"
        if chunk_id in in_keyword:
            sources[key].add("fts")
        if chunk_id in in_vector:
            sources[key].add("vec")
        if score > scores.get(key, -1.0):
            scores[key] = score
            best_chunk[key] = chunk_id

    node_keys = [key for key in scores if ":" not in key or key.split(":")[0] not in KINDS]
    scores = boost(scores, _neighbours(ctx, node_keys), ctx.config.graph_boost)

    out = []
    for key in sorted(scores, key=lambda key: (-scores[key], key)):
        src = sources[key]
        out.append(
            Ranked(
                key,
                scores[key],
                "both" if len(src) == 2 else next(iter(src), "fts"),
                rows[best_chunk[key]],
            )
        )
    return out


def locate(ctx, query: str, k: int = 8, kinds: list[str] | None = None) -> list[Hit]:
    keyword = search_chunks(ctx, query, LIST_SIZE, kinds)
    vectors: list[list[int]] = []
    if ctx.config.embed_roles:
        try:
            vectors = vector_lists(ctx, query, kinds)
        except Exception as exc:  # noqa: BLE001 - any vector problem means keyword only
            log.info("vector search unavailable: %s", exc)
            vectors = []
    ranked = rank(ctx, keyword, *vectors)
    hits: list[Hit] = []
    for item in ranked[:k]:
        row = item.row
        hit = Hit(
            node_id=row["node_id"],
            kind=row["kind"],
            path=row["path"],
            start_line=None,
            summary=None,
            score=round(item.score, 6),
            ref_id=row["ref_id"],
            source=item.source,
        )
        _describe(ctx, hit, row["text"])
        hits.append(hit)
    return hits


def _describe(ctx, hit: Hit, text: str) -> None:
    if hit.node_id:
        row = ctx.conn.execute(
            "SELECT doc, start_line, path FROM node_versions WHERE branch = ? AND node_id = ? "
            "AND valid_to IS NULL",
            (ctx.branch, hit.node_id),
        ).fetchone()
        if row:
            hit.summary, hit.start_line, hit.path = row["doc"], row["start_line"], row["path"]
        if hit.kind == "code":
            return
    row = ctx.conn.execute("SELECT summary FROM docs WHERE doc_id = ?", (hit.ref_id,)).fetchone()
    if row and row["summary"]:
        hit.summary = row["summary"]
    elif hit.summary is None or hit.kind != "code":
        hit.summary = " ".join(text.split())[:160] or None
