"""Lessons: similar mistakes merged under one entry with a counter. At three, a lesson becomes a
proposal for a review rule. Only the CLI can accept or reject a proposal."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from esworkflow import db
from esworkflow.memory import MemoryInputError, next_id
from esworkflow.timeutil import utc_now

PROPOSE_AT = 3
_SENTENCE = re.compile(r"^(.+?[.!?])(\s|$)", re.S)


@dataclass
class Lesson:
    id: str
    text: str
    kind: str
    node_scope: list[str]
    count: int
    last_seen: str
    status: str
    proposal: dict | None = None
    promoted_to: str | None = None
    created_at: str = ""
    mistakes: list[str] = field(default_factory=list)


def _lesson(conn, row) -> Lesson:
    return Lesson(
        id=row["id"],
        text=row["text"],
        kind=row["kind"],
        node_scope=json.loads(row["node_scope"] or "[]"),
        count=row["count"],
        last_seen=row["last_seen"],
        status=row["status"],
        proposal=json.loads(row["proposal"]) if row["proposal"] else None,
        promoted_to=row["promoted_to"],
        created_at=row["created_at"],
        mistakes=[
            r[0]
            for r in conn.execute(
                "SELECT id FROM mistakes WHERE lesson_id = ? ORDER BY id", (row["id"],)
            )
        ],
    )


def get(ctx, lesson_id: str) -> Lesson | None:
    row = ctx.conn.execute("SELECT * FROM lessons WHERE id = ?", (lesson_id,)).fetchone()
    return _lesson(ctx.conn, row) if row else None


def list_lessons(ctx, status: str | None = None) -> list[Lesson]:
    sql, params = "SELECT * FROM lessons", ()
    if status:
        sql, params = sql + " WHERE status = ?", (status,)
    rows = ctx.conn.execute(sql + " ORDER BY last_seen DESC, id DESC", params).fetchall()
    return [_lesson(ctx.conn, r) for r in rows]


def first_sentence(text: str) -> str:
    text = " ".join(text.split())
    match = _SENTENCE.match(text)
    sentence = match.group(1) if match else text
    return sentence[:200]


def _paths(conn, branch: str, node_ids: list[str]) -> set[str]:
    if not node_ids:
        return set()
    marks = ",".join("?" * len(node_ids))
    rows = conn.execute(
        f"SELECT DISTINCT path FROM node_versions WHERE branch = ? AND valid_to IS NULL "
        f"AND node_id IN ({marks})",
        (branch, *node_ids),
    ).fetchall()
    return {r[0] for r in rows}


def match_or_create(
    ctx, kind: str, what: str, node_ids: list[str], vector: list[float] | None = None
) -> tuple[str, int, str]:
    """Join the mistake to a lesson (same kind and a shared node or file, or, with `vector`,
    same kind and a lesson mistake at least 0.80 similar) or create one.
    Returns (lesson id, count, status). Call inside the mistake's transaction."""
    conn, now = ctx.conn, utc_now()
    mine_nodes = set(node_ids)
    mine_paths = _paths(conn, ctx.branch, node_ids)
    best = None
    for row in conn.execute(
        "SELECT * FROM lessons WHERE kind = ? ORDER BY last_seen DESC, id DESC", (kind,)
    ):
        scope = json.loads(row["node_scope"] or "[]")
        if mine_nodes & set(scope) or (mine_paths and mine_paths & _paths(conn, ctx.branch, scope)):
            best = row
            break
    if best is None and vector is not None:
        from esworkflow.embed.similar import lesson_match

        match = lesson_match(ctx, kind, vector)
        if match:
            best = conn.execute("SELECT * FROM lessons WHERE id = ?", (match,)).fetchone()
    if best is None:
        lesson_id = next_id(conn, "lessons", "L-", 2)
        conn.execute(
            "INSERT INTO lessons(id, text, kind, node_scope, count, last_seen, status, "
            "created_at) VALUES (?, ?, ?, ?, 1, ?, 'open', ?)",
            (lesson_id, first_sentence(what), kind, json.dumps(sorted(mine_nodes)), now, now),
        )
        return lesson_id, 1, "open"
    scope = sorted(set(json.loads(best["node_scope"] or "[]")) | mine_nodes)
    count = best["count"] + 1
    status = best["status"]
    proposal = best["proposal"]
    if count >= PROPOSE_AT and status == "open":
        status = "proposed"
        proposal = json.dumps(
            {"check_kind": "review", "text": best["text"], "nodes": scope, "severity": "warn"}
        )
    conn.execute(
        "UPDATE lessons SET count = ?, last_seen = ?, node_scope = ?, status = ?, proposal = ? "
        "WHERE id = ?",
        (count, now, json.dumps(scope), status, proposal, best["id"]),
    )
    return best["id"], count, status


def accept(ctx, lesson_id: str, *, test_spec: dict | None = None) -> str:
    """Create the rule of a lesson: a review rule, or with `test_spec` (`command`, `cwd`) a test
    rule bound to the lesson's nodes. CLI only. Returns the rule id."""
    from esworkflow.guard import rules

    lesson = get(ctx, lesson_id)
    if lesson is None:
        raise MemoryInputError(f"no lesson {lesson_id}")
    if lesson.status not in ("open", "proposed"):
        raise MemoryInputError(f"lesson {lesson_id} is {lesson.status}")
    proposal = lesson.proposal or {
        "check_kind": "review",
        "text": lesson.text,
        "nodes": lesson.node_scope,
        "severity": "warn",
    }
    with db.transaction(ctx.conn):
        if test_spec is not None:
            spec = {**test_spec, "nodes": test_spec.get("nodes") or proposal.get("nodes", [])}
            kind, severity = "test", test_spec.get("severity") or "block"
        else:
            spec = {"nodes": proposal.get("nodes", [])}
            kind, severity = "review", proposal.get("severity", "warn")
        try:
            rule_id = rules.add_rule(
                ctx, proposal["text"], kind, spec, severity, promoted_from_lesson=lesson_id
            )
        except rules.RuleError as exc:
            raise MemoryInputError(str(exc)) from exc
        ctx.conn.execute(
            "UPDATE lessons SET status = 'accepted', promoted_to = ? WHERE id = ?",
            (rule_id, lesson_id),
        )
    from esworkflow.cards import cache

    cache.invalidate_all(ctx)
    _regenerate(ctx)
    return rule_id


def reject(ctx, lesson_id: str) -> None:
    lesson = get(ctx, lesson_id)
    if lesson is None:
        raise MemoryInputError(f"no lesson {lesson_id}")
    with db.transaction(ctx.conn):
        ctx.conn.execute("UPDATE lessons SET status = 'rejected' WHERE id = ?", (lesson_id,))
    _regenerate(ctx)


def _regenerate(ctx) -> None:
    from esworkflow.vault import generated

    generated.write_past_mistakes(ctx)
