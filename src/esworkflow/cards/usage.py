"""`es check --context`: how much context the hooks added to one session."""

from __future__ import annotations

from esworkflow.cards.budget import session_tokens

LARGEST = 5


class NoSession(LookupError):
    pass


def newest_session(ctx) -> str | None:
    row = ctx.conn.execute(
        "SELECT id FROM sessions ORDER BY last_seen_at DESC, started_at DESC LIMIT 1"
    ).fetchone()
    return row["id"] if row else None


def context_report(ctx, session_id: str | None = None) -> dict:
    """Tokens added by event, full and brief cards sent, the share of the session budget used
    and the largest cards, for the given session or the newest one."""
    sid = session_id or newest_session(ctx)
    if sid is None:
        raise NoSession("no session recorded yet")
    known = ctx.conn.execute("SELECT 1 FROM sessions WHERE id = ?", (sid,)).fetchone()
    logged = ctx.conn.execute("SELECT 1 FROM hook_log WHERE session_id = ?", (sid,)).fetchone()
    if known is None and logged is None:
        raise NoSession(f"no session {sid}")
    events = [
        {"event": r["event"], "calls": r["calls"], "tokens": r["tokens"]}
        for r in ctx.conn.execute(
            "SELECT event, count(*) AS calls, coalesce(sum(tokens_added), 0) AS tokens "
            "FROM hook_log WHERE session_id = ? GROUP BY event ORDER BY tokens DESC, event",
            (sid,),
        )
    ]
    counts = {
        (r["detail"] or "unknown"): r["n"]
        for r in ctx.conn.execute(
            "SELECT detail, count(*) AS n FROM session_cards WHERE session_id = ? GROUP BY detail",
            (sid,),
        )
    }
    largest = [
        {"node_id": r["node_id"], "detail": r["detail"], "tokens": r["tokens"]}
        for r in ctx.conn.execute(
            "SELECT node_id, detail, tokens FROM session_cards WHERE session_id = ? "
            "AND tokens IS NOT NULL ORDER BY tokens DESC, node_id LIMIT ?",
            (sid, LARGEST),
        )
    ]
    used = session_tokens(ctx, sid)
    budget = ctx.config.session_budget_tokens
    return {
        "session_id": sid,
        "tokens_added": used,
        "by_event": events,
        "full_cards": counts.get("full", 0),
        "brief_cards": counts.get("brief", 0),
        "unrecorded_cards": counts.get("unknown", 0),  # sent before migration 004
        "budget_tokens": budget,
        "budget_share_used": round(used / budget, 3) if budget else None,
        "brief_only": used >= budget,
        "largest_cards": largest,
    }


def render(report: dict) -> str:
    share = report["budget_share_used"]
    lines = [
        f"session {report['session_id']}: {report['tokens_added']} tokens added by hooks",
        f"budget: {report['budget_tokens']} tokens, "
        + (f"{share:.0%} used" if share is not None else "n/a")
        + (" (brief cards only from now on)" if report["brief_only"] else ""),
        f"cards sent: {report['full_cards']} full, {report['brief_cards']} brief"
        + (
            f", {report['unrecorded_cards']} of unrecorded size (sent before version 0.1.0)"
            if report.get("unrecorded_cards")
            else ""
        ),
        "by event:",
    ]
    lines += [
        f"  {e['event']:<14} {e['calls']:>4} call(s) {e['tokens']:>7} tokens"
        for e in report["by_event"]
    ] or ["  (no hook calls)"]
    lines.append("largest cards:")
    lines += [
        f"  {c['tokens']:>5} tokens  {c['detail']:<5}  {c['node_id']}"
        for c in report["largest_cards"]
    ] or ["  (none)"]
    return "\n".join(lines)
