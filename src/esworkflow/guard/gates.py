"""Pre-edit and post-edit gates. No knowledge of any client: adapters translate payloads.

Standard library only (the hook path imports this module). Text from source code and notes is
data: it is shown to the agent, never executed, and never changes a decision.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path

from esworkflow import db, paths
from esworkflow.graph import query
from esworkflow.guard.rules import check_path
from esworkflow.timeutil import utc_now
from esworkflow.tokens import tokens

POST_EDIT_BUDGET = 300  # tokens


@dataclass
class EditRequest:
    session_id: str
    provider: str  # 'claude'
    cwd: Path
    file_path: str  # absolute or relative, as the client sent it
    old_text: str | None  # the text that will be replaced, when the client provides it
    can_ask: bool  # True when the client can show a permission prompt


@dataclass
class GateDecision:
    action: str  # 'allow' | 'ask' | 'deny'
    reason: str | None  # shown to the developer (ask) or to the agent (deny)
    context: str | None  # text added to the agent's context
    node_ids: list[str] = field(default_factory=list)
    cards: int = 0
    cache_hits: int = 0
    cache_misses: int = 0


# ---- shared helpers ----------------------------------------------------------------------


def touch_session(ctx, req: EditRequest) -> None:
    from esworkflow import sessions

    sessions.touch(ctx, req.session_id, req.provider, Path(req.cwd))


def log_hook(
    ctx,
    *,
    session_id: str | None,
    provider: str | None,
    event: str,
    decision: GateDecision | None,
    ms: float,
    error: str | None = None,
    language: str | None = None,
) -> None:
    context = decision.context if decision else None
    label = None
    if decision is not None:
        # 'none' when the gate let the edit through without saying anything
        label = "none" if decision.action == "allow" and not context else decision.action
    ctx.conn.execute(
        "INSERT INTO hook_log(session_id, provider, event, node_ids, decision, tokens_added, "
        "cards, cache_hits, cache_misses, ms, error, created_at, language) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            session_id,
            provider,
            event,
            json.dumps(decision.node_ids if decision else []),
            label,
            tokens(context) if context else 0,
            decision.cards if decision else 0,
            decision.cache_hits if decision else 0,
            decision.cache_misses if decision else 0,
            ms,
            error,
            utc_now(),
            language,
        ),
    )


def _language(ctx, req: EditRequest) -> str | None:
    """The language of the edited file, by extension (no parser), for the hook log."""
    from esworkflow.graph.lang import language_for

    rel = rel_path(ctx, req)
    language = language_for(rel) if rel else None
    return language.name if language else None


def rel_path(ctx, req: EditRequest) -> str | None:
    try:
        return paths.rel(req.file_path, Path(req.cwd), root=ctx.root)
    except paths.OutsideRepo:
        return None


def _in_scope(ctx, rel: str) -> bool:
    from esworkflow.graph.scope import in_scope

    return in_scope(ctx, rel)


def touched_nodes(ctx, rel: str, old_text: str | None, root: Path) -> list[str]:
    """Innermost nodes whose lines overlap the one occurrence of `old_text` in the file on
    disk; all nodes of the file when that cannot be told."""
    nodes = query.nodes_in_file(ctx, rel)
    if not nodes:
        return []
    all_ids = [n["id"] for n in nodes]
    if not old_text:
        return all_ids
    try:
        text = (root / rel).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return all_ids
    index = text.find(old_text)
    if index == -1 or text.find(old_text, index + 1) != -1:
        return all_ids
    first = text.count("\n", 0, index) + 1
    last = first + old_text.rstrip("\n").count("\n")
    overlapping = [n for n in nodes if n["start_line"] <= last and n["end_line"] >= first]
    ids = {n["id"] for n in overlapping}
    innermost = [
        n["id"]
        for n in overlapping
        if not any(o != n["id"] and o.startswith(n["id"] + ".") for o in ids)
    ]
    return innermost or all_ids


# ---- pre-edit ----------------------------------------------------------------------------


def pre_edit(ctx, req: EditRequest, *, approved: set[str] | None = None) -> GateDecision:
    """`approved` is shared by the requests of one hook call (the hunks of one patch): an
    approval used by the first request also covers the others."""
    start = time.perf_counter()
    decision = _pre_edit(ctx, req, approved if approved is not None else set())
    with db.transaction(ctx.conn):
        touch_session(ctx, req)
        log_hook(
            ctx,
            session_id=req.session_id,
            provider=req.provider,
            event="pre-edit",
            decision=decision,
            ms=(time.perf_counter() - start) * 1000,
            language=_language(ctx, req),
        )
    return decision


def _pre_edit(ctx, req: EditRequest, approved: set[str]) -> GateDecision:
    hit = check_path(ctx, req.file_path, cwd=Path(req.cwd))
    if hit is not None:
        return GateDecision("deny", hit.message, None, [])
    rel = rel_path(ctx, req)
    if rel is None or not _in_scope(ctx, rel):  # in scope: a file of an enabled language
        return GateDecision("allow", None, None, [])

    from esworkflow.graph.index import seed_branch

    seed_branch(ctx)  # a branch the brain has not seen yet gets the graph of an indexed one
    touched = touched_nodes(ctx, rel, req.old_text, ctx.root)
    if not touched:
        return GateDecision("allow", None, None, touched)
    flags = query.all_flags(ctx)

    direct: list[tuple[str, query.Flag]] = []
    indirect: list[tuple[str, query.Flag]] = []
    if flags:
        for node_id in touched:
            f = query.effective_flag(ctx, node_id, flags)
            if f:
                direct.append((node_id, f))
        touched_set = set(touched)
        neighbours: list[str] = []
        for node_id in touched:
            for other in [*query.callers(ctx, node_id), *query.callees(ctx, node_id)]:
                if other not in touched_set and other not in neighbours:
                    neighbours.append(other)
        # A neighbour whose flag sits on a node already reported directly (for example a
        # nested function of a flagged function) adds nothing.
        covered = {f.node_id for _, f in direct}
        for node_id in neighbours:
            f = query.effective_flag(ctx, node_id, flags)
            if f and f.node_id not in covered:
                covered.add(f.node_id)
                indirect.append((node_id, f))

    reds = [f"Red flag on {n}: {f.reason}." + _on(n, f) for n, f in direct if f.level == "red"]
    reds += [
        f"This edit affects red-flagged {n}: {f.reason}." + _on(n, f)
        for n, f in indirect
        if f.level == "red"
    ]
    if reds:
        red_targets = [n for n, f in [*direct, *indirect] if f.level == "red"]
        red_targets += [f.node_id for _, f in [*direct, *indirect] if f.level == "red"]
        candidates = [*touched, *red_targets, rel]
        if approved & set(candidates):
            reds = []
        else:
            from esworkflow.guard import approvals

            used = approvals.use(ctx, req.session_id, candidates)
            if used:
                approved.add(used)
                reds = []
    if reds:
        reason = " ".join(reds)
        if req.can_ask:
            return GateDecision("ask", reason, None, touched)
        first = next(n for n, f in [*direct, *indirect] if f.level == "red")
        reason += f" Ask the developer. They can allow one edit with: es approve {first}"
        return GateDecision("deny", reason, None, touched)

    from esworkflow.cards.budget import cards_for_edit

    cardset = cards_for_edit(ctx, req.session_id, touched, [n for n, _ in indirect])
    return GateDecision(
        "allow",
        None,
        cardset.text,
        touched,
        cards=len(cardset.cards),
        cache_hits=cardset.cache_hits,
        cache_misses=cardset.cache_misses,
    )


def _on(node_id: str, f: query.Flag) -> str:
    return f" (The flag is set on {f.node_id}.)" if f.node_id != node_id else ""


# ---- post-edit ---------------------------------------------------------------------------


def post_edit(ctx, req: EditRequest) -> GateDecision:
    start = time.perf_counter()
    decision = _post_edit(ctx, req)
    with db.transaction(ctx.conn):
        touch_session(ctx, req)
        log_hook(
            ctx,
            session_id=req.session_id,
            provider=req.provider,
            event="post-edit",
            decision=decision,
            ms=(time.perf_counter() - start) * 1000,
            language=_language(ctx, req),
        )
    return decision


def _post_edit(ctx, req: EditRequest) -> GateDecision:
    from esworkflow.graph.impact import impact_of_nodes
    from esworkflow.graph.index import index_files

    rel = rel_path(ctx, req)
    if rel is None or not _in_scope(ctx, rel):  # in scope: a file of an enabled language
        return GateDecision("allow", None, None, [])
    report = index_files(ctx, [rel], session_id=req.session_id)
    changes = (
        [(n, "added") for n in report.added]
        + [(n, "modified") for n in report.modified]
        + [(n, "deleted") for n in report.deleted]
    )
    if not changes:
        return GateDecision("allow", None, None, [])
    with db.transaction(ctx.conn):
        now = utc_now()
        for node_id, change in changes:
            ctx.conn.execute(
                "INSERT INTO session_changes(session_id, node_id, change, snapshot_id, "
                "created_at) VALUES (?, ?, ?, ?, ?)",
                (req.session_id, node_id, change, report.snapshot_id, now),
            )
    changed = [n for n, _ in changes]
    result = impact_of_nodes(
        ctx, [n for n, c in changes if c != "deleted"], hops=1, flagged_only=True
    )
    flagged = [r for r in result.rows if r.flag and r.direction == "caller"]
    if not flagged:
        return GateDecision("allow", None, None, changed)
    context = _post_context(changed, flagged)
    return GateDecision("allow", None, context, changed)


def _post_context(changed: list[str], flagged) -> str:
    def render(changed_shown: list[str], items: list[str], more_changed: int, more: int) -> str:
        head = "Changed: " + ", ".join(changed_shown)
        if more_changed:
            head += f" and {more_changed} more"
        body = "Flagged code that depends on this change: " + ", ".join(items)
        if more:
            body += f" and {more} more"
        return f"{head}.\n{body}.\nCheck these before you continue."

    items = [f"{r.node_id} [{r.flag}: {r.reason}]" for r in flagged]
    shown_changed, shown_items = list(changed), list(items)
    text = render(shown_changed, shown_items, 0, 0)
    while tokens(text) > POST_EDIT_BUDGET and (len(shown_changed) > 1 or len(shown_items) > 1):
        if len(shown_changed) > 1 and len(shown_changed) >= len(shown_items):
            shown_changed.pop()
        else:
            shown_items.pop()
        text = render(
            shown_changed,
            shown_items,
            len(changed) - len(shown_changed),
            len(items) - len(shown_items),
        )
    if tokens(text) > POST_EDIT_BUDGET:
        text = text[: POST_EDIT_BUDGET * 4 - 1] + "…"
    return text


# ---- session events ----------------------------------------------------------------------

SESSION_START_BUDGET = 400  # tokens
MAX_STOP_BLOCKS = 2
STOP_REASON = (
    "This session changed code and has no review yet. Use the brain-review skill now:\n"
    "call brain.review_start, run the listed tests, judge each invariant, then call "
    "brain.review_submit\nwith everything you skipped and every mistake. Then write the handoff "
    "with brain.handoff_write."
)
NO_REVIEW_MISTAKE = "session ended without a review"


@dataclass
class StopDecision:
    action: str  # 'allow' | 'block'
    reason: str | None = None


def _log_event(ctx, session_id, provider, event, action, ms, context=None) -> None:
    decision = GateDecision(action, None, context, [])
    with db.transaction(ctx.conn):
        log_hook(
            ctx, session_id=session_id, provider=provider, event=event, decision=decision, ms=ms
        )


def handoff_context(h, budget_tokens: int = SESSION_START_BUDGET) -> str:
    date = (h.created_at or "")[:10]
    head = (
        f"Brain handoff from the previous session ({h.provider or 'unknown'}, {date}, "
        f"branch {h.branch or '?'}):"
    )
    fields = [
        ("goal", h.goal),
        ("done", "; ".join(h.done)),
        ("in progress", h.in_progress),
        ("next", "; ".join(h.next)),
        ("decisions", "; ".join(h.decisions)),
        ("open questions", "; ".join(h.open_questions)),
        ("resume", h.resume_cmd),
    ]
    lines = [head]
    for name, value in fields:
        if not value:
            continue
        line = f"{name}: {value}"
        if tokens("\n".join([*lines, line])) > budget_tokens:
            room = budget_tokens * 4 - len("\n".join(lines)) - 2
            if room > 40:
                lines.append(line[: room - 1] + "…")
            break
        lines.append(line)
    return "\n".join(lines)


def _note_error(ctx, what: str) -> None:
    """Log an error of an optional step to `.es/logs/hook-errors.log` and carry on."""
    import traceback

    from esworkflow.timeutil import utc_now

    try:
        logs = ctx.brain / "logs"
        logs.mkdir(mode=0o700, exist_ok=True)
        with open(logs / "hook-errors.log", "a", encoding="utf-8") as fh:
            fh.write(f"--- {utc_now()} {what}\n{traceback.format_exc()}\n")
    except Exception:  # noqa: BLE001
        pass


def _queue_vault_sync(ctx) -> None:
    """Notes edited in Obsidian since the last sync: queue a sync job (the hook itself only
    compares mtimes; parsing runs in the background worker)."""
    from esworkflow.vault.files import changed_files

    if changed_files(ctx):
        from esworkflow import jobs

        jobs.enqueue(ctx, "sync", "vault")
        jobs.start_background(ctx)


def session_start(ctx, session_id: str, provider: str, cwd, source: str | None) -> str | None:
    from esworkflow import sessions
    from esworkflow.memory import handoff

    started = time.perf_counter()
    session = sessions.touch(ctx, session_id, provider, Path(cwd))
    try:
        _queue_vault_sync(ctx)
    except Exception:  # noqa: BLE001 - optional: the handoff below must still be read
        _note_error(ctx, "session-start vault sync")
    found = None
    if source in ("compact", "resume"):
        found = handoff.own_latest(ctx, session_id)
    if found is None:
        found = handoff.read_handoff(ctx, session)
    context = handoff_context(found) if found else None
    _log_event(
        ctx,
        session_id,
        provider,
        "session-start",
        "allow",
        (time.perf_counter() - started) * 1000,
        context,
    )
    return context


def stop(
    ctx,
    session_id: str,
    provider: str,
    cwd,
    already_continued: bool,
    last_message: str | None,
) -> StopDecision:
    from esworkflow import sessions
    from esworkflow.memory import handoff, mistakes
    from esworkflow.review.review import last_change_rowid, review_covers_changes

    started = time.perf_counter()
    session = sessions.touch(ctx, session_id, provider, Path(cwd))
    sessions.set_last_message(ctx, session_id, last_message)
    decision = StopDecision("allow")
    if last_change_rowid(ctx, session_id) and not review_covers_changes(ctx, session_id):
        if session.stop_blocks >= MAX_STOP_BLOCKS:
            already = ctx.conn.execute(
                "SELECT 1 FROM mistakes WHERE session_id = ? AND what = ?",
                (session_id, NO_REVIEW_MISTAKE),
            ).fetchone()
            if already is None:
                mistakes.log_mistake(
                    ctx, "other", NO_REVIEW_MISTAKE, "", [], detected_by="check", session=session
                )
                handoff.mechanical_handoff(ctx, session, last_message)
        else:
            sessions.add_stop_block(ctx, session_id)
            decision = StopDecision("block", STOP_REASON)
    _log_event(
        ctx,
        session_id,
        provider,
        "stop",
        decision.action if decision.action == "block" else "allow",
        (time.perf_counter() - started) * 1000,
    )
    return decision


def session_end(ctx, session_id: str, provider: str, cwd) -> None:
    from esworkflow import sessions
    from esworkflow.memory import episodes, handoff
    from esworkflow.review.review import last_change_rowid

    started = time.perf_counter()
    session = sessions.touch(ctx, session_id, provider, Path(cwd))
    sessions.end(ctx, session_id)
    episodes.write_episode(ctx, session_id)
    changes = last_change_rowid(ctx, session_id)
    if changes and not handoff.has_agent_handoff(ctx, session_id):
        own = handoff.own_latest(ctx, session_id)
        if own is None or not own.mechanical:
            handoff.mechanical_handoff(ctx, session, session.last_message)
    _log_event(
        ctx, session_id, provider, "session-end", "allow", (time.perf_counter() - started) * 1000
    )


def pre_compact(ctx, session_id: str, provider: str, cwd) -> None:
    from esworkflow import sessions
    from esworkflow.memory import handoff

    started = time.perf_counter()
    session = sessions.touch(ctx, session_id, provider, Path(cwd))
    handoff.mechanical_handoff(ctx, session, session.last_message)
    _log_event(
        ctx, session_id, provider, "pre-compact", "allow", (time.perf_counter() - started) * 1000
    )
