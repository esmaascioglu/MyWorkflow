"""Node card: a fixed-format summary of one node, given to the agent just before an edit.

Cards state facts. Fields come in a fixed order, a field with no content is left out, and the
card stops before the line that would pass `cards.max_tokens`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from esworkflow.graph import query
from esworkflow.tokens import tokens
from esworkflow.vault import knowledge

MAX_LINE_TEXT = 160


@dataclass(frozen=True)
class Card:
    node_id: str
    text: str
    tokens: int
    detail: str = "full"


def cut(text: str | None, limit: int = MAX_LINE_TEXT) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _does(ctx, node_id: str, info: dict) -> str | None:
    rows = ctx.conn.execute(
        "SELECT summary, status, generated_by FROM docs WHERE node_ids = ? "
        "AND summary IS NOT NULL AND summary != '' "
        "ORDER BY CASE WHEN generated_by IS NULL THEN 0 ELSE 1 END",
        (json.dumps([node_id]),),
    ).fetchall()
    if rows:
        stale = " (stale)" if rows[0]["status"] == "stale" else ""
        return cut(rows[0]["summary"]) + stale
    return cut(info.get("doc")) if info.get("doc") else None


def _recent_change(ctx, node_id: str) -> str | None:
    row = ctx.conn.execute(
        "SELECT s.id, s.created_at, s.session_id, s.author, s.kind FROM node_versions nv "
        "JOIN snapshots s ON s.id = nv.valid_from WHERE nv.branch = ? AND nv.node_id = ? "
        "AND nv.valid_to IS NULL",
        (ctx.branch, node_id),
    ).fetchone()
    if row is None:
        return None
    first = ctx.conn.execute(
        "SELECT min(id) FROM snapshots WHERE branch = ?", (ctx.branch,)
    ).fetchone()[0]
    if row["id"] == first:
        return None  # the version has existed since the first index: not a change
    date = (row["created_at"] or "")[:10]
    if row["session_id"]:
        session = ctx.conn.execute(
            "SELECT provider FROM sessions WHERE id = ?", (row["session_id"],)
        ).fetchone()
        provider = session["provider"] if session else "an agent"
        return f"{date} by a {provider} session"
    if row["author"]:
        name, _, rest = row["author"].partition("|")
        _, _, subject = rest.partition("|")
        return cut(f"{date} by {name}, {subject}")
    return date or None


def kind_label(info: dict) -> str:
    """`function`; for other languages with the language and the source construct:
    `class (interface), typescript`. Python cards keep the sprint 4 text."""
    kind = info["kind"]
    source_kind = info.get("source_kind")
    label = f"{kind} ({source_kind})" if source_kind and source_kind != kind else kind
    language = info.get("language")
    return f"{label}, {language}" if language and language != "python" else label


def build_card(ctx, node_id: str, detail: str = "full") -> Card:
    from esworkflow.memory import mistakes, notes

    info = query.node(ctx, node_id)
    if info is None:
        raise query.UnknownTarget(node_id, query.suggest(ctx, node_id))
    flags = query.all_flags(ctx)
    flag = query.effective_flag(ctx, node_id, flags)
    callers = query.callers(ctx, node_id)

    if detail == "brief":
        count = mistakes.count_for_node(ctx, node_id)
        text = (
            f"[node] {node_id} flag={flag.level if flag else 'none'} callers={len(callers)} "
            f"mistakes={count} (brain.node_card for details)"
        )
        return Card(node_id, text, tokens(text), "brief")

    budget = ctx.config.max_tokens
    lines: list[str] = []
    used = 0

    def add(line: str) -> bool:
        nonlocal used
        cost = tokens(line + "\n")
        if lines and used + cost > budget:
            return False
        lines.append(line)
        used += cost
        return True

    n_lines = (info["end_line"] or 0) - (info["start_line"] or 0) + 1
    add(f"[node] {node_id} ({kind_label(info)}, {n_lines} lines)")
    if flag:
        on = f", set on {flag.node_id}" if flag.node_id != node_id else ""
        if not add(f"flag: {flag.level} ({cut(flag.reason)}{on})"):
            return _done(node_id, lines)
    does = _does(ctx, node_id, info)
    if does and not add(f"does: {does}"):
        return _done(node_id, lines)
    invariants = knowledge.invariants_for(ctx, node_id)
    if len(invariants) == 1:
        if not add(f"invariants: {invariants[0].render()}"):
            return _done(node_id, lines)
    elif invariants:
        if not add("invariants:"):
            return _done(node_id, lines)
        for inv in invariants:
            if not add(f"  - {inv.render()}"):
                return _done(node_id, lines)
    flagged = []
    for caller in callers:
        f = query.effective_flag(ctx, caller, flags)
        if f:
            flagged.append(f"{caller} [{f.level}]")
    line = f"callers: {len(callers)}"
    if flagged:
        line += ", flagged: " + ", ".join(flagged[:3])
    if not add(line):
        return _done(node_id, lines)
    found = mistakes.for_node(ctx, node_id, limit=3, use_vectors=detail == "full-vec")
    if found:
        if not add("mistakes (last 3):"):
            return _done(node_id, lines)
        for m in found:
            lesson = f"; lesson {m.lesson_id}" if m.lesson_id else ""
            on = ""
            if m.relation == "neighbor" and m.node_ids:
                on = f" (on {m.node_ids[0]})"
            elif m.relation == "similar":
                on = " (similar)"
            text = (
                f"  - {m.id} {m.created_at[:10]} {m.kind}, {m.provider or m.detected_by}: "
                f"{cut(m.what)}{lesson}{on}"
            )
            if not add(text):
                return _done(node_id, lines)
    memories = notes.recent_for_node(ctx, node_id, limit=3)
    if memories:
        if not add("recent memories (last 3):"):
            return _done(node_id, lines)
        for n in memories:
            on = f" (on {n.via})" if n.via else ""
            if not add(f"  - {n.created_at[:10]} [{n.kind}] {cut(n.text)}{on}"):
                return _done(node_id, lines)
    tests = query.tests_for(ctx, node_id)[:3]
    gaps = knowledge.gaps_for(ctx, node_id)
    if (tests or gaps) and not add("tests: " + (", ".join(tests) if tests else "none found")):
        return _done(node_id, lines)
    for gap in gaps:
        if not add(f"  gap: {gap.render()}"):
            return _done(node_id, lines)
    depends = knowledge.depends_for(ctx, node_id)
    if depends and not add("depends: " + "; ".join(f.render() for f in depends)):
        return _done(node_id, lines)
    change = _recent_change(ctx, node_id)
    if change and not add(f"recent changes: {change}"):
        return _done(node_id, lines)
    decisions = knowledge.decisions_for(ctx, node_id)
    if decisions and not add("decisions: " + "; ".join(f.render() for f in decisions)):
        return _done(node_id, lines)
    questions = knowledge.open_for(ctx, node_id)
    if questions:
        add("open: " + "; ".join(f.render() for f in questions))
    return _done(node_id, lines)


def _done(node_id: str, lines: list[str]) -> Card:
    text = "\n".join(lines)
    return Card(node_id, text, tokens(text), "full")


def has_knowledge(ctx, node_id: str, flags: dict | None = None) -> tuple[bool, int, int]:
    """(worth a full card, flag rank, number of mistakes) for budget ordering."""
    from esworkflow.memory import mistakes, notes

    flag = query.effective_flag(ctx, node_id, flags)
    found = mistakes.for_node(ctx, node_id, limit=3)
    memories = notes.recent_for_node(ctx, node_id, limit=1)
    rank = query.FLAG_RANK[flag.level] if flag else 3
    return bool(flag or found or memories), rank, len(found)
