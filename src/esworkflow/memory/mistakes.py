"""Mistakes: one logged error by an agent, with who caught it."""

from __future__ import annotations

from dataclasses import dataclass, field

from esworkflow import db, gitutil, secrets
from esworkflow.graph import query
from esworkflow.memory import MemoryInputError, lessons, next_id, require_nodes, session_parts
from esworkflow.timeutil import utc_now

KINDS = (
    "missed_caller",
    "broke_invariant",
    "wrong_assumption",
    "skipped_test",
    "scope_creep",
    "other",
)
SEVERITIES = ("low", "medium", "high")
DETECTED_BY = ("self", "check", "reviewer", "user", "ci")
MAX_CHARS = 400


@dataclass
class Mistake:
    id: str
    kind: str
    severity: str
    detected_by: str
    what: str
    fix: str
    created_at: str
    session_id: str | None = None
    provider: str | None = None
    lesson_id: str | None = None
    lesson_text: str | None = None
    node_ids: list[str] = field(default_factory=list)
    relation: str = "node"  # node | neighbor (| similar in sprint 3)


@dataclass
class MistakeResult:
    id: str
    lesson_id: str
    lesson_count: int
    lesson_status: str


def _mistake(conn, row, relation="node") -> Mistake:
    nodes = [
        r[0]
        for r in conn.execute(
            "SELECT node_id FROM mistake_nodes WHERE mistake_id = ? ORDER BY node_id", (row["id"],)
        )
    ]
    lesson_text = None
    if row["lesson_id"]:
        found = conn.execute("SELECT text FROM lessons WHERE id = ?", (row["lesson_id"],))
        lesson_row = found.fetchone()
        lesson_text = lesson_row[0] if lesson_row else None
    return Mistake(
        id=row["id"],
        kind=row["kind"],
        severity=row["severity"],
        detected_by=row["detected_by"],
        what=row["what"],
        fix=row["fix"],
        created_at=row["created_at"],
        session_id=row["session_id"],
        provider=row["provider"],
        lesson_id=row["lesson_id"],
        lesson_text=lesson_text,
        node_ids=nodes,
        relation=relation,
    )


def log_mistake(
    ctx,
    kind: str,
    what: str,
    fix: str,
    node_ids: list[str],
    severity: str = "medium",
    *,
    detected_by: str,
    session,
    provider: str | None = None,
    use_vectors: bool = False,
) -> MistakeResult:
    what, fix = (what or "").strip(), (fix or "").strip()
    if kind not in KINDS:
        raise MemoryInputError(f"kind must be one of {', '.join(KINDS)}")
    if severity not in SEVERITIES:
        raise MemoryInputError(f"severity must be one of {', '.join(SEVERITIES)}")
    if detected_by not in DETECTED_BY:
        raise MemoryInputError(f"detected_by must be one of {', '.join(DETECTED_BY)}")
    if not what:
        raise MemoryInputError("a mistake needs `what`")
    for name, value in (("what", what), ("fix", fix)):
        if len(value) > MAX_CHARS:
            raise MemoryInputError(f"`{name}` is at most {MAX_CHARS} characters")
    ids = require_nodes(ctx, node_ids or [])
    try:
        secrets.check({"what": what, "fix": fix}, known=ids)
    except secrets.SecretFound as exc:
        raise MemoryInputError(str(exc)) from exc
    session_id, session_provider = session_parts(session)
    provider = provider or session_provider
    sha = gitutil.head_sha(ctx.root)
    vector = None
    if use_vectors:  # MCP and CLI only; the embedding call happens before the transaction
        from esworkflow.embed.chunks import mistake_text
        from esworkflow.embed.similar import text_vector

        vector = text_vector(ctx, mistake_text(kind, what, fix))
    with db.transaction(ctx.conn):
        mistake_id = next_id(ctx.conn, "mistakes", "m-", 4)
        lesson_id, count, status = lessons.match_or_create(ctx, kind, what, ids, vector)
        ctx.conn.execute(
            "INSERT INTO mistakes(id, session_id, provider, kind, severity, detected_by, what, "
            "fix, lesson_id, commit_sha, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                mistake_id,
                session_id,
                provider,
                kind,
                severity,
                detected_by,
                what,
                fix,
                lesson_id,
                sha,
                utc_now(),
            ),
        )
        for node_id in ids:
            ctx.conn.execute(
                "INSERT INTO mistake_nodes(mistake_id, node_id) VALUES (?, ?)",
                (mistake_id, node_id),
            )
    _after_write(ctx, mistake_id, kind, what, fix, ids)
    return MistakeResult(mistake_id, lesson_id, count, status)


def _after_write(ctx, mistake_id, kind, what, fix, ids) -> None:
    from esworkflow.cards import cache
    from esworkflow.embed.chunks import mistake_text
    from esworkflow.search import fts
    from esworkflow.vault import generated

    lesson = ctx.conn.execute(
        "SELECT l.text FROM mistakes m JOIN lessons l ON l.id = m.lesson_id WHERE m.id = ?",
        (mistake_id,),
    ).fetchone()
    text = mistake_text(kind, what, fix, lesson[0] if lesson else None)
    fts.upsert_chunk(ctx, "mistake", mistake_id, text, node_id=ids[0] if len(ids) == 1 else None)
    neighbours: list[str] = []
    for node_id in ids:
        neighbours += query.callers(ctx, node_id) + query.callees(ctx, node_id)
    cache.invalidate(ctx, [*ids, *neighbours])
    generated.write_past_mistakes(ctx)


def get(ctx, ids: list[str]) -> list[Mistake]:
    out = []
    for mistake_id in ids:
        row = ctx.conn.execute("SELECT * FROM mistakes WHERE id = ?", (mistake_id,)).fetchone()
        if row is not None:
            out.append(_mistake(ctx.conn, row))
    return out


def _linked(ctx, node_ids: list[str]) -> list:
    if not node_ids:
        return []
    marks = ",".join("?" * len(node_ids))
    return ctx.conn.execute(
        f"SELECT DISTINCT m.* FROM mistakes m JOIN mistake_nodes mn ON mn.mistake_id = m.id "
        f"WHERE mn.node_id IN ({marks}) ORDER BY m.created_at DESC, m.id DESC",
        node_ids,
    ).fetchall()


def for_node(ctx, node_id: str, limit: int = 3, *, use_vectors: bool = False) -> list[Mistake]:
    """Mistakes on the node, then on its direct callers and callees; newest first in each
    group, no duplicates. With `use_vectors` (never in hooks), fill up with mistakes similar by
    vector to the node's code, marked `similar`."""
    out: list[Mistake] = []
    seen: set[str] = set()
    neighbours = list(dict.fromkeys(query.callers(ctx, node_id) + query.callees(ctx, node_id)))
    for relation, ids in (("node", [node_id]), ("neighbor", neighbours)):
        for row in _linked(ctx, ids):
            if row["id"] in seen:
                continue
            seen.add(row["id"])
            out.append(_mistake(ctx.conn, row, relation))
            if len(out) >= limit:
                return out
    if use_vectors:
        from esworkflow.embed.similar import similar_mistakes

        for mistake_id, _ in similar_mistakes(ctx, node_id):
            if mistake_id in seen:
                continue
            row = ctx.conn.execute("SELECT * FROM mistakes WHERE id = ?", (mistake_id,)).fetchone()
            if row is None:
                continue
            seen.add(mistake_id)
            out.append(_mistake(ctx.conn, row, "similar"))
            if len(out) >= limit:
                break
    return out


def count_for_node(ctx, node_id: str) -> int:
    return ctx.conn.execute(
        "SELECT count(*) FROM mistake_nodes WHERE node_id = ?", (node_id,)
    ).fetchone()[0]


def list_mistakes(ctx, limit: int = 50) -> list[Mistake]:
    rows = ctx.conn.execute(
        "SELECT * FROM mistakes ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)
    ).fetchall()
    return [_mistake(ctx.conn, r) for r in rows]
