"""Handoff: a short record of where the work stands, written for the next session."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from esworkflow import db, gitutil, secrets
from esworkflow.memory import MemoryInputError, session_parts
from esworkflow.timeutil import utc_now

MAX_WORDS = 200
TARGET_WORDS = 150
MECHANICAL_GOAL = "unknown, the agent wrote no handoff"
RESUME_CMD = "git status && git diff --stat"
_WORD = re.compile(r"\S+")


@dataclass
class Handoff:
    id: int
    session_id: str | None
    provider: str | None
    branch: str | None
    commit_sha: str | None
    goal: str
    done: list[str] = field(default_factory=list)
    in_progress: str = ""
    next: list[str] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)
    open_questions: list[str] = field(default_factory=list)
    resume_cmd: str = ""
    nodes: list[str] = field(default_factory=list)
    mechanical: bool = False
    created_at: str = ""
    consumed_by: str | None = None

    def as_dict(self) -> dict:
        return dict(self.__dict__)


def _handoff(row) -> Handoff:
    return Handoff(
        id=row["id"],
        session_id=row["session_id"],
        provider=row["provider"],
        branch=row["branch"],
        commit_sha=row["commit_sha"],
        goal=row["goal"],
        done=json.loads(row["done"]),
        in_progress=row["in_progress"],
        next=json.loads(row["next"]),
        decisions=json.loads(row["decisions"]),
        open_questions=json.loads(row["open_questions"]),
        resume_cmd=row["resume_cmd"],
        nodes=json.loads(row["nodes"]),
        mechanical=bool(row["mechanical"]),
        created_at=row["created_at"],
        consumed_by=row["consumed_by"],
    )


def changed_nodes(ctx, session_id: str | None) -> list[str]:
    if not session_id:
        return []
    rows = ctx.conn.execute(
        "SELECT node_id FROM session_changes WHERE session_id = ? ORDER BY rowid", (session_id,)
    ).fetchall()
    return list(dict.fromkeys(r["node_id"] for r in rows))


def word_count(*values) -> int:
    total = 0
    for value in values:
        items = [value] if isinstance(value, str) else list(value or [])
        total += sum(len(_WORD.findall(str(item))) for item in items)
    return total


def _clean_list(values) -> list[str]:
    if values is None:
        return []
    if isinstance(values, str):
        values = [values]
    return [" ".join(str(v).split()) for v in values if str(v).strip()]


def _insert(ctx, session, values: dict, mechanical: bool) -> int:
    session_id, provider = session_parts(session)
    branch = getattr(session, "branch", None) or ctx.branch
    with db.transaction(ctx.conn):
        cur = ctx.conn.execute(
            "INSERT INTO handoffs(session_id, provider, branch, commit_sha, goal, done, "
            "in_progress, next, decisions, open_questions, resume_cmd, nodes, mechanical, "
            "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                session_id,
                provider,
                branch,
                gitutil.head_sha(ctx.root),
                values["goal"],
                json.dumps(values["done"]),
                values["in_progress"],
                json.dumps(values["next"]),
                json.dumps(values["decisions"]),
                json.dumps(values["open_questions"]),
                values["resume_cmd"],
                json.dumps(changed_nodes(ctx, session_id)),
                int(mechanical),
                utc_now(),
            ),
        )
    from esworkflow.vault import generated

    generated.write_handoff_md(ctx)
    return cur.lastrowid


def write_handoff(
    ctx,
    session,
    *,
    goal: str,
    done=(),
    in_progress: str = "",
    next=(),  # noqa: A002 - the field name of the handoff
    decisions=(),
    open_questions=(),
    resume_cmd: str = "",
) -> int:
    values = {
        "goal": " ".join((goal or "").split()),
        "done": _clean_list(done),
        "in_progress": " ".join((in_progress or "").split()),
        "next": _clean_list(next),
        "decisions": _clean_list(decisions),
        "open_questions": _clean_list(open_questions),
        "resume_cmd": (resume_cmd or "").strip(),
    }
    if not values["goal"]:
        raise MemoryInputError("a handoff needs a goal")
    words = word_count(*values.values())
    if words > MAX_WORDS:
        raise MemoryInputError(
            f"the handoff has {words} words; the limit is {MAX_WORDS}. Write a shorter version "
            f"of about {TARGET_WORDS} words."
        )
    try:
        secrets.check(values)
    except secrets.SecretFound as exc:
        raise MemoryInputError(str(exc)) from exc
    return _insert(ctx, session, values, mechanical=False)


def read_handoff(ctx, session) -> Handoff | None:
    """The newest handoff of the current branch, else the newest overall; never the reading
    session's own. Marks it consumed by the reader."""
    session_id, _ = session_parts(session)
    branch = getattr(session, "branch", None) or ctx.branch
    own = session_id or ""
    row = ctx.conn.execute(
        "SELECT * FROM handoffs WHERE branch = ? AND coalesce(session_id, '') != ? "
        "ORDER BY created_at DESC, id DESC LIMIT 1",
        (branch, own),
    ).fetchone()
    if row is None:
        row = ctx.conn.execute(
            "SELECT * FROM handoffs WHERE coalesce(session_id, '') != ? "
            "ORDER BY created_at DESC, id DESC LIMIT 1",
            (own,),
        ).fetchone()
    if row is None:
        return None
    if session_id:
        with db.transaction(ctx.conn):
            ctx.conn.execute(
                "UPDATE handoffs SET consumed_by = ? WHERE id = ?", (session_id, row["id"])
            )
    found = _handoff(row)
    found.consumed_by = session_id or found.consumed_by
    return found


def own_latest(ctx, session_id: str) -> Handoff | None:
    row = ctx.conn.execute(
        "SELECT * FROM handoffs WHERE session_id = ? ORDER BY created_at DESC, id DESC LIMIT 1",
        (session_id,),
    ).fetchone()
    return _handoff(row) if row else None


RATINGS = ("good", "bad")


def rate(ctx, rating: str, handoff_id: int | None = None) -> Handoff:
    """The developer's verdict on a handoff after resuming from it. Without an id: the newest
    handoff a session has read (consumed), else the newest handoff."""
    if rating not in RATINGS:
        raise MemoryInputError("rating is good or bad")
    if handoff_id is not None:
        row = ctx.conn.execute("SELECT * FROM handoffs WHERE id = ?", (handoff_id,)).fetchone()
        if row is None:
            raise MemoryInputError(f"no handoff {handoff_id}")
    else:
        row = ctx.conn.execute(
            "SELECT * FROM handoffs ORDER BY consumed_by IS NULL, created_at DESC, id DESC LIMIT 1"
        ).fetchone()
        if row is None:
            raise MemoryInputError("no handoff yet")
    with db.transaction(ctx.conn):
        ctx.conn.execute("UPDATE handoffs SET rating = ? WHERE id = ?", (rating, row["id"]))
    return _handoff(row)


def latest(ctx) -> Handoff | None:
    row = ctx.conn.execute(
        "SELECT * FROM handoffs ORDER BY created_at DESC, id DESC LIMIT 1"
    ).fetchone()
    return _handoff(row) if row else None


def has_agent_handoff(ctx, session_id: str) -> bool:
    return (
        ctx.conn.execute(
            "SELECT 1 FROM handoffs WHERE session_id = ? AND mechanical = 0 LIMIT 1",
            (session_id,),
        ).fetchone()
        is not None
    )


def _review_open_questions(ctx, session_id: str | None) -> list[str]:
    if not session_id:
        return []
    row = ctx.conn.execute(
        "SELECT items, skipped FROM reviews WHERE session_id = ?", (session_id,)
    ).fetchone()
    if row is None:
        return []
    out = []
    for item in json.loads(row["items"] or "[]"):
        if item.get("verdict") == "cannot_tell":
            out.append(f"{item.get('node_id', '?')}: {item.get('invariant', '')}".strip())
    out += [str(s) for s in json.loads(row["skipped"] or "[]")]
    return out


def mechanical_handoff(ctx, session, last_message: str | None) -> int:
    session_id, _ = session_parts(session)
    in_progress = " ".join((last_message or "").split())[:200]
    if in_progress and secrets.find_secret(in_progress):
        in_progress = "(the last message was left out: it looked like a secret)"
    values = {
        "goal": MECHANICAL_GOAL,
        "done": changed_nodes(ctx, session_id),
        "in_progress": in_progress,
        "next": [],
        "decisions": [],
        "open_questions": _review_open_questions(ctx, session_id),
        "resume_cmd": RESUME_CMD,
    }
    return _insert(ctx, session, values, mechanical=True)


def handoff_text(h: Handoff) -> str:
    lines = [
        f"handoff #{h.id} from {h.provider or 'unknown'} session {h.session_id or '-'} "
        f"on branch {h.branch or '?'} at {h.created_at}"
        + (" (written by es: the agent wrote none)" if h.mechanical else ""),
        f"goal: {h.goal}",
    ]
    for name, value in (
        ("done", "; ".join(h.done)),
        ("in progress", h.in_progress),
        ("next", "; ".join(h.next)),
        ("decisions", "; ".join(h.decisions)),
        ("open questions", "; ".join(h.open_questions)),
        ("resume", h.resume_cmd),
        ("changed nodes", ", ".join(h.nodes)),
    ):
        if value:
            lines.append(f"{name}: {value}")
    return "\n".join(lines)
