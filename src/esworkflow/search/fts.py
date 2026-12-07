"""Chunks of code and notes, and keyword search over them with SQLite FTS5."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from esworkflow import db
from esworkflow.tokens import tokens

NOTE_BRANCH = ""  # notes are shared by all branches

_WORD = re.compile(r"\w+", re.UNICODE)
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")


@dataclass
class Hit:
    node_id: str | None
    kind: str
    path: str | None
    start_line: int | None
    summary: str | None
    score: float
    ref_id: str = ""
    text: str = ""
    source: str = "fts"  # fts | vec | both (hybrid search)


def _hash(text: str) -> str:
    return "sha1:" + hashlib.sha1(text.encode("utf-8")).hexdigest()


def rebuild_chunks(ctx):
    """Chunks of every kind (see `esworkflow.embed.chunks`)."""
    from esworkflow.embed.chunks import rebuild_chunks as rebuild

    return rebuild(ctx)


def query_terms(query: str) -> list[str]:
    terms: list[str] = []
    for word in _WORD.findall(query):
        candidates = [word]
        pieces = [p for p in word.split("_") if p]
        if len(pieces) > 1:
            candidates += pieces
        for piece in pieces or [word]:
            camel = _CAMEL.findall(piece)
            if len(camel) > 1:
                candidates += camel
        for c in candidates:
            c = c.lower()
            if c and c not in terms:
                terms.append(c)
    return terms


def fts_query(query: str) -> str:
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in query_terms(query))


def search_chunks(ctx, query: str, limit: int = 30, kinds: list[str] | None = None) -> list[int]:
    """Chunk ids ranked by bm25, best first (the keyword list of hybrid search)."""
    match = fts_query(query)
    if not match:
        return []
    sql = (
        "SELECT c.id FROM fts_chunks JOIN chunks c ON c.id = fts_chunks.rowid "
        "WHERE fts_chunks MATCH ? AND (c.branch = ? OR c.kind <> 'code')"
    )
    params: list = [match, ctx.branch]
    if kinds:
        sql += f" AND c.kind IN ({','.join('?' * len(kinds))})"
        params += list(kinds)
    sql += " ORDER BY bm25(fts_chunks) LIMIT ?"
    params.append(limit)
    try:
        return [r[0] for r in ctx.conn.execute(sql, params).fetchall()]
    except Exception:  # a malformed FTS query must never raise to the caller
        return []


def search(ctx, query: str, k: int = 8, kinds: list[str] | None = None) -> list[Hit]:
    match = fts_query(query)
    if not match:
        return []
    sql = (
        "SELECT c.kind, c.ref_id, c.node_id, c.path, c.text, bm25(fts_chunks) AS rank "
        "FROM fts_chunks JOIN chunks c ON c.id = fts_chunks.rowid "
        "WHERE fts_chunks MATCH ? AND (c.branch = ? OR c.kind <> 'code')"
    )
    params: list = [match, ctx.branch]
    if kinds:
        sql += f" AND c.kind IN ({','.join('?' * len(kinds))})"
        params += list(kinds)
    sql += " ORDER BY rank LIMIT ?"
    params.append(max(k * 6, 50))
    try:
        rows = ctx.conn.execute(sql, params).fetchall()
    except Exception:  # a malformed FTS query must never raise to the caller
        return []

    best: dict[str, Hit] = {}
    for r in rows:
        key = r["node_id"] or f"{r['kind']}:{r['ref_id']}"
        score = -float(r["rank"])
        if key in best and best[key].score >= score:
            continue
        best[key] = Hit(
            node_id=r["node_id"],
            kind=r["kind"],
            path=r["path"],
            start_line=None,
            summary=None,
            score=score,
            ref_id=r["ref_id"],
            text=r["text"],
        )
    hits = sorted(best.values(), key=lambda h: (-h.score, h.node_id or h.ref_id))[:k]
    for hit in hits:
        if hit.kind == "code" and hit.node_id:
            row = ctx.conn.execute(
                "SELECT doc, start_line, path FROM node_versions WHERE branch = ? AND node_id = ? "
                "AND valid_to IS NULL",
                (ctx.branch, hit.node_id),
            ).fetchone()
            if row:
                hit.summary, hit.start_line, hit.path = row["doc"], row["start_line"], row["path"]
        else:
            row = ctx.conn.execute(
                "SELECT summary FROM docs WHERE doc_id = ?", (hit.ref_id,)
            ).fetchone()
            hit.summary = row["summary"] if row and row["summary"] else None
            if hit.summary is None:  # memory records: a short excerpt of the record
                hit.summary = " ".join(hit.text.split())[:160] or None
    return hits


def upsert_chunk(
    ctx,
    kind: str,
    ref_id: str,
    text: str,
    *,
    node_id: str | None = None,
    path: str | None = None,
) -> None:
    """One chunk for a memory record (note, mistake, episode). Shared by all branches."""
    digest = _hash(text)
    with db.transaction(ctx.conn):
        row = ctx.conn.execute(
            "SELECT id, content_hash FROM chunks WHERE kind = ? AND ref_id = ? AND part = 0 "
            "AND branch = ?",
            (kind, ref_id, NOTE_BRANCH),
        ).fetchone()
        if row is None:
            ctx.conn.execute(
                "INSERT INTO chunks(kind, ref_id, part, node_id, path, branch, content_hash, "
                "text, token_count) VALUES (?, ?, 0, ?, ?, ?, ?, ?, ?)",
                (kind, ref_id, node_id, path, NOTE_BRANCH, digest, text, tokens(text)),
            )
        elif row["content_hash"] != digest:
            ctx.conn.execute(
                "UPDATE chunks SET node_id = ?, path = ?, content_hash = ?, text = ?, "
                "token_count = ? WHERE id = ?",
                (node_id, path, digest, text, tokens(text), row["id"]),
            )


def delete_chunk(ctx, kind: str, ref_id: str) -> None:
    with db.transaction(ctx.conn):
        ctx.conn.execute("DELETE FROM chunks WHERE kind = ? AND ref_id = ?", (kind, ref_id))
