"""Notes: one durable fact about the code or the developer's intent."""

from __future__ import annotations

from dataclasses import dataclass, field

from esworkflow import db, gitutil, secrets
from esworkflow.graph import query
from esworkflow.memory import MemoryInputError, next_id, require_nodes, session_parts
from esworkflow.timeutil import utc_now

MAX_CHARS = 300
KINDS = ("stated", "inferred")


@dataclass
class Note:
    id: str
    kind: str
    text: str
    source: str
    status: str
    created_at: str
    session_id: str | None = None
    provider: str | None = None
    node_ids: list[str] = field(default_factory=list)
    via: str | None = None  # set when the note came from an ancestor of the asked node


def _note(conn, row, via=None) -> Note:
    nodes = [
        r[0]
        for r in conn.execute(
            "SELECT node_id FROM note_nodes WHERE note_id = ? ORDER BY node_id", (row["id"],)
        )
    ]
    return Note(
        id=row["id"],
        kind=row["kind"],
        text=row["text"],
        source=row["source"],
        status=row["status"],
        created_at=row["created_at"],
        session_id=row["session_id"],
        provider=row["provider"],
        node_ids=nodes,
        via=via,
    )


def add_note(ctx, text: str, kind: str, node_ids: list[str], *, session, source="agent") -> str:
    text = (text or "").strip()
    if kind not in KINDS:
        raise MemoryInputError(f"kind must be one of {', '.join(KINDS)} (verified is not allowed)")
    if not text:
        raise MemoryInputError("a note needs a text")
    if "\n" in text or "\r" in text:
        raise MemoryInputError("a note is one fact on one line: remove the line breaks")
    if len(text) > MAX_CHARS:
        raise MemoryInputError(f"a note is at most {MAX_CHARS} characters ({len(text)} given)")
    ids = require_nodes(ctx, node_ids or [])
    try:
        secrets.check({"text": text}, known=ids)
    except secrets.SecretFound as exc:
        raise MemoryInputError(str(exc)) from exc
    session_id, provider = session_parts(session)
    sha = gitutil.head_sha(ctx.root)
    with db.transaction(ctx.conn):
        note_id = next_id(ctx.conn, "notes", "n-", 4)
        ctx.conn.execute(
            "INSERT INTO notes(id, session_id, provider, kind, text, source, status, commit_sha, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, 'active', ?, ?)",
            (note_id, session_id, provider, kind, text, source, sha, utc_now()),
        )
        for node_id in ids:
            ctx.conn.execute(
                "INSERT INTO note_nodes(note_id, node_id) VALUES (?, ?)", (note_id, node_id)
            )
    _after_write(ctx, note_id, text, ids)
    return note_id


def retire(ctx, note_id: str) -> None:
    with db.transaction(ctx.conn):
        ctx.conn.execute("UPDATE notes SET status = 'retired' WHERE id = ?", (note_id,))
    ids = [
        r[0]
        for r in ctx.conn.execute("SELECT node_id FROM note_nodes WHERE note_id = ?", (note_id,))
    ]
    from esworkflow.search import fts

    fts.delete_chunk(ctx, "note", note_id)
    _invalidate(ctx, ids)


def _after_write(ctx, note_id: str, text: str, ids: list[str]) -> None:
    from esworkflow.search import fts

    fts.upsert_chunk(ctx, "note", note_id, text, node_id=ids[0] if len(ids) == 1 else None)
    _invalidate(ctx, ids)


def _invalidate(ctx, ids: list[str]) -> None:
    from esworkflow.cards import cache

    cache.invalidate(ctx, cache.with_descendants(ctx, ids))


def recent_for_node(ctx, node_id: str, limit: int = 3) -> list[Note]:
    """Active notes on the node, newest first; filled up from its `contains` ancestors (the
    class, then the module)."""
    out: list[Note] = []
    seen: set[str] = set()
    for i, candidate in enumerate([node_id, *query.ancestors(ctx, node_id)]):
        rows = ctx.conn.execute(
            "SELECT n.* FROM notes n JOIN note_nodes nn ON nn.note_id = n.id "
            "WHERE nn.node_id = ? AND n.status = 'active' ORDER BY n.created_at DESC, n.id DESC",
            (candidate,),
        ).fetchall()
        for row in rows:
            if row["id"] in seen:
                continue
            seen.add(row["id"])
            out.append(_note(ctx.conn, row, via=candidate if i else None))
            if len(out) >= limit:
                return out
    return out


def list_notes(ctx, limit: int = 50) -> list[Note]:
    rows = ctx.conn.execute(
        "SELECT * FROM notes ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)
    ).fetchall()
    return [_note(ctx.conn, r) for r in rows]
