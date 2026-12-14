"""The eleven brain tools as plain functions. `server.py` registers them with the MCP SDK.

Every call: find the brain from the working directory, resolve the active session, run the
tool, cap the response at 8,000 characters, write one `tool_log` row. Errors are returned as
`{"error": "..."}`, never raised. No tool sets a flag, changes a rule, accepts a lesson or marks
anything verified.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path

from esworkflow import jsoncap

NO_BRAIN = {"error": "no brain in this repository, run es init"}
MAX_CARDS_FULL = 5
MAX_MISTAKE_IDS = 10

log = logging.getLogger("esworkflow.mcp")


def _cwd() -> Path:
    return Path(os.environ.get("ES_MCP_CWD") or os.getcwd())


def _setup_log(brain: Path) -> None:
    if any(getattr(h, "_es", False) for h in log.handlers):
        return
    try:
        folder = brain / "logs"
        folder.mkdir(mode=0o700, exist_ok=True)
        handler = logging.FileHandler(folder / "mcp.log", encoding="utf-8")
        handler._es = True  # type: ignore[attr-defined]
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(handler)
        log.setLevel(logging.INFO)
        log.propagate = False
    except OSError:
        pass


def call(tool: str, **kwargs) -> dict:
    """Run one tool with the brain context. Never raises."""
    from esworkflow import gitutil, paths
    from esworkflow.brain import NoBrain, open_ctx

    started = time.perf_counter()
    try:
        ctx = open_ctx(_cwd())
    except (NoBrain, gitutil.GitError, paths.UnsupportedRepo, OSError):
        return dict(NO_BRAIN)
    _setup_log(ctx.brain)
    session = None
    error = None
    try:
        from esworkflow import sessions

        session = sessions.active(ctx, os.environ.get("ES_PROVIDER"))
        result = _add_languages(ctx, TOOLS[tool](ctx, session, **kwargs))
    except Exception as exc:  # noqa: BLE001 - every error becomes an error object
        from esworkflow.graph.query import UnknownTarget
        from esworkflow.memory import MemoryInputError

        if isinstance(exc, (MemoryInputError, UnknownTarget, ValueError, TypeError)):
            error = str(exc)
        else:
            log.exception("tool %s failed", tool)
            error = f"internal error in {tool}: {type(exc).__name__}: {exc}"
        result = {"error": error}
    result = jsoncap.cap(result)
    try:
        from esworkflow import db
        from esworkflow.timeutil import utc_now

        with db.transaction(ctx.conn):
            ctx.conn.execute(
                "INSERT INTO tool_log(session_id, provider, tool, node_ids, ms, error, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    session.id if session else None,
                    session.provider if session else os.environ.get("ES_PROVIDER"),
                    tool,
                    json.dumps(_node_ids(result))[:2000],
                    (time.perf_counter() - started) * 1000,
                    error,
                    utc_now(),
                ),
            )
    except Exception:  # noqa: BLE001
        log.exception("could not write tool_log")
    finally:
        ctx.close()
    return result


def _node_ids(result: dict) -> list[str]:
    found: list[str] = []
    for key in ("results", "cards", "affected", "changed_nodes", "versions"):
        for item in result.get(key, []) or []:
            if isinstance(item, dict) and item.get("node_id"):
                found.append(item["node_id"])
    return list(dict.fromkeys(found))[:50]


_NODE_LISTS = ("results", "cards", "affected", "changed_nodes", "affected_nodes", "versions")


def _add_languages(ctx, result: dict) -> dict:
    """Every node object (a dict with `node_id`) gains `language` (sprint 5); external and
    unresolved nodes, notes and memory hits have none and stay as they are."""
    items = [
        item
        for key in _NODE_LISTS
        for item in (result.get(key) or [] if isinstance(result, dict) else [])
        if isinstance(item, dict) and item.get("node_id")
    ]
    ids = sorted({item["node_id"] for item in items})
    languages: dict[str, str] = {}
    for i in range(0, len(ids), 500):
        chunk = ids[i : i + 500]
        marks = ",".join("?" * len(chunk))
        for r in ctx.conn.execute(
            f"SELECT id, language FROM nodes WHERE id IN ({marks}) AND language != ''", chunk
        ):
            languages[r["id"]] = r["language"]
    for item in items:
        if item["node_id"] in languages:
            item.setdefault("language", languages[item["node_id"]])
    return result


# ---- the tools -----------------------------------------------------------------------------


def locate(ctx, session, query: str, k: int = 8) -> dict:
    from esworkflow.search.hybrid import locate as hybrid_locate

    k = max(1, min(int(k), 25))
    hits = hybrid_locate(ctx, query, k=k)
    return {
        "results": [
            {
                "node_id": h.node_id or h.ref_id,
                "kind": h.kind,
                "path": h.path,
                "line": h.start_line,
                "summary": h.summary,
                "score": round(h.score, 5),
                "source": h.source,
            }
            for h in hits
        ]
    }


def node_card(ctx, session, target: str, detail: str = "full") -> dict:
    from esworkflow.cards import cache
    from esworkflow.cards.budget import card_hash
    from esworkflow.cards.card import has_knowledge
    from esworkflow.graph import query

    if detail not in ("full", "brief"):
        raise ValueError("detail must be full or brief")
    kind, ids = query.resolve_target(ctx, target.strip())
    plan: list[tuple[str, str]] = []
    if kind == "node" or detail == "brief":
        plan = [(n, detail) for n in ids]
    else:
        flags = query.all_flags(ctx)
        ranked = []
        for position, node_id in enumerate(ids):
            _, rank, n_mistakes = has_knowledge(ctx, node_id, flags)
            ranked.append((rank, -n_mistakes, position, node_id))
        ranked.sort()
        full = {r[3] for r in ranked[:MAX_CARDS_FULL]}
        plan = [(n, "full" if n in full else "brief") for n in ids]
    from esworkflow.embed.similar import card_detail

    full = card_detail(ctx)
    cards = []
    for node_id, d in plan:
        card = cache.get(ctx, node_id, full if d == "full" else d)
        cards.append({"node_id": node_id, "detail": d, "text": card.text, "tokens": card.tokens})
    from esworkflow import db

    with db.transaction(ctx.conn):
        for c in cards:
            ctx.conn.execute(
                "INSERT INTO session_cards(session_id, node_id, card_hash) VALUES (?, ?, ?) "
                "ON CONFLICT(session_id, node_id) DO UPDATE SET card_hash = excluded.card_hash",
                (session.id, c["node_id"], card_hash(c["text"])),
            )
    return {"cards": cards}


def impact(ctx, session, target: str | None = None, hops: int = 2) -> dict:
    from esworkflow.graph.impact import impact as compute
    from esworkflow.graph.index import sync_with_git

    sync_with_git(ctx)
    hops = max(0, min(int(hops), 5))
    result = compute(ctx, [target.strip()] if target else None, hops=hops)
    return {
        "changed": result.changed,
        "affected": [
            {
                "node_id": r.node_id,
                "distance": r.distance,
                "direction": r.direction,
                "via": r.via,
                "flag": r.flag,
                "reason": r.reason,
                "path": r.path,
            }
            for r in result.rows
            if r.direction != "changed"
        ],
        "unresolved_out": result.unresolved_out,
    }


def history(ctx, session, target: str, limit: int = 10) -> dict:
    from esworkflow.overview import history as get_history

    data = get_history(ctx, target.strip(), max(1, min(int(limit), 100)))
    versions = []
    for e in data["events"]:
        by = None
        if e["session"]:
            row = ctx.conn.execute(
                "SELECT provider FROM sessions WHERE id = ?", (e["session"],)
            ).fetchone()
            by = f"{row['provider']} session" if row else "session"
        elif e["author"]:
            by = e["author"].split("|")[0]
        versions.append(
            {
                "node_id": e["node_id"],
                "snapshot_id": e["snapshot_id"],
                "created_at": e["date"],
                "commit_sha": e["commit"],
                "by": by,
                "change": e["change"],
            }
        )
    return {"versions": versions}


def mistake_get(ctx, session, ids: list[str]) -> dict:
    from esworkflow.memory import mistakes

    if not isinstance(ids, list) or not ids:
        raise ValueError("ids must be a list of mistake ids such as m-0001")
    if len(ids) > MAX_MISTAKE_IDS:
        raise ValueError(f"at most {MAX_MISTAKE_IDS} ids per call")
    return {
        "mistakes": [
            {
                "id": m.id,
                "kind": m.kind,
                "severity": m.severity,
                "detected_by": m.detected_by,
                "provider": m.provider,
                "created_at": m.created_at,
                "what": m.what,
                "fix": m.fix,
                "node_ids": m.node_ids,
                "lesson_id": m.lesson_id,
                "lesson": m.lesson_text,
            }
            for m in mistakes.get(ctx, [str(i) for i in ids])
        ]
    }


def handoff_read(ctx, session) -> dict:
    from esworkflow.memory.handoff import read_handoff

    found = read_handoff(ctx, session)
    return {"handoff": found.as_dict() if found else None}


def handoff_write(
    ctx,
    session,
    goal: str,
    done: list[str] | None = None,
    in_progress: str = "",
    next: list[str] | None = None,  # noqa: A002 - field name of the handoff
    decisions: list[str] | None = None,
    open_questions: list[str] | None = None,
    resume_cmd: str = "",
) -> dict:
    from esworkflow.memory.handoff import word_count, write_handoff

    handoff_id = write_handoff(
        ctx,
        session,
        goal=goal,
        done=done or [],
        in_progress=in_progress,
        next=next or [],
        decisions=decisions or [],
        open_questions=open_questions or [],
        resume_cmd=resume_cmd,
    )
    words = word_count(
        goal, done or [], in_progress, next or [], decisions or [], open_questions or [], resume_cmd
    )
    return {"id": handoff_id, "words": words}


def note_add(ctx, session, text: str, kind: str, node_ids: list[str] | None = None) -> dict:
    from esworkflow.memory.notes import add_note

    return {"id": add_note(ctx, text, kind, node_ids or [], session=session, source="agent")}


def mistake_log(
    ctx,
    session,
    kind: str,
    what: str,
    fix: str = "",
    node_ids: list[str] | None = None,
    severity: str = "medium",
) -> dict:
    from esworkflow.memory.mistakes import log_mistake

    result = log_mistake(
        ctx,
        kind,
        what,
        fix,
        node_ids or [],
        severity,
        detected_by="self",
        session=session,
        use_vectors=True,
    )
    return {"id": result.id, "lesson_id": result.lesson_id, "lesson_count": result.lesson_count}


def review_start(ctx, session) -> dict:
    from esworkflow.review.review import review_start as start

    return start(ctx, session)


def review_submit(
    ctx,
    session,
    items: list[dict] | None = None,
    tests_run: list[dict] | None = None,
    skipped: list[str] | None = None,
    mistakes: list[dict] | None = None,
) -> dict:
    from esworkflow.review.review import review_submit as submit

    return submit(ctx, session, items or [], tests_run or [], skipped or [], mistakes or [])


TOOLS: dict[str, Callable[..., dict]] = {
    "locate": locate,
    "node_card": node_card,
    "impact": impact,
    "history": history,
    "mistake_get": mistake_get,
    "handoff_read": handoff_read,
    "handoff_write": handoff_write,
    "note_add": note_add,
    "mistake_log": mistake_log,
    "review_start": review_start,
    "review_submit": review_submit,
}
