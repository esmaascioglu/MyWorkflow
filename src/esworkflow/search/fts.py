"""Chunks of code and notes, and keyword search over them with SQLite FTS5."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field

from esworkflow import db
from esworkflow.tokens import tokens

SPLIT_ABOVE = 800
PART_SIZE = 600
NOTE_BRANCH = ""  # notes are shared by all branches

_WORD = re.compile(r"\w+", re.UNICODE)
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")


@dataclass
class ChunkReport:
    inserted: int = 0
    updated: int = 0
    unchanged: int = 0
    deleted: int = 0
    by_kind: dict[str, int] = field(default_factory=dict)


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


def _hash(text: str) -> str:
    return "sha1:" + hashlib.sha1(text.encode("utf-8")).hexdigest()


def split_parts(text: str) -> list[str]:
    """Split text above SPLIT_ABOVE tokens into parts of about PART_SIZE tokens, on lines."""
    if tokens(text) <= SPLIT_ABOVE:
        return [text]
    parts: list[str] = []
    current: list[str] = []
    size = 0
    for line in text.splitlines(keepends=True):
        n = tokens(line)
        if current and size + n > PART_SIZE:
            parts.append("".join(current))
            current, size = [], 0
        current.append(line)
        size += n
    if current:
        parts.append("".join(current))
    return parts


def rebuild_chunks(ctx) -> ChunkReport:
    from esworkflow.vault import frontmatter, skeleton  # yaml: never on the hook path

    conn = ctx.conn
    report = ChunkReport()
    wanted: dict[tuple[str, str, int, str], dict] = {}

    for r in conn.execute(
        "SELECT nv.node_id, nv.path, nv.text FROM node_versions nv JOIN nodes n "
        "ON n.id = nv.node_id WHERE nv.branch = ? AND nv.valid_to IS NULL AND n.external = 0",
        (ctx.branch,),
    ):
        text = f"{r['node_id']}\n{r['text']}"
        for part, piece in enumerate(split_parts(text)):
            wanted[("code", r["node_id"], part, ctx.branch)] = {
                "node_id": r["node_id"],
                "path": r["path"],
                "text": piece,
            }

    vault = skeleton.vault_dir(ctx)
    for r in conn.execute("SELECT doc_id, path, node_ids FROM docs"):
        file = vault / r["path"]
        if not file.is_file():
            continue
        body = frontmatter.body_of(file.read_text(encoding="utf-8", errors="replace"))
        node_ids = json.loads(r["node_ids"] or "[]")
        for part, piece in enumerate(split_parts(body)):
            wanted[("note", r["doc_id"], part, NOTE_BRANCH)] = {
                "node_id": node_ids[0] if len(node_ids) == 1 else None,
                "path": r["path"],
                "text": piece,
            }

    with db.transaction(conn):
        existing = {
            (r["kind"], r["ref_id"], r["part"], r["branch"]): (r["id"], r["content_hash"])
            for r in conn.execute(
                "SELECT id, kind, ref_id, part, branch, content_hash FROM chunks "
                "WHERE kind IN ('code', 'note') AND (branch = ? OR branch = ?) "
                "AND ref_id NOT LIKE 'n-%'",  # memory notes are managed by memory.notes
                (ctx.branch, NOTE_BRANCH),
            )
        }
        for key, item in wanted.items():
            digest = _hash(item["text"])
            old = existing.pop(key, None)
            kind = key[0]
            report.by_kind[kind] = report.by_kind.get(kind, 0) + 1
            if old is None:
                conn.execute(
                    "INSERT INTO chunks(kind, ref_id, part, node_id, path, branch, content_hash, "
                    "text, token_count) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        *key[:3],
                        item["node_id"],
                        item["path"],
                        key[3],
                        digest,
                        item["text"],
                        tokens(item["text"]),
                    ),
                )
                report.inserted += 1
            elif old[1] != digest:
                conn.execute(
                    "UPDATE chunks SET node_id = ?, path = ?, content_hash = ?, text = ?, "
                    "token_count = ? WHERE id = ?",
                    (
                        item["node_id"],
                        item["path"],
                        digest,
                        item["text"],
                        tokens(item["text"]),
                        old[0],
                    ),
                )
                report.updated += 1
            else:
                report.unchanged += 1
        for chunk_id, _ in existing.values():
            conn.execute("DELETE FROM chunks WHERE id = ?", (chunk_id,))
            report.deleted += 1
    return report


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
