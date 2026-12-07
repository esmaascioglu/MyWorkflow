"""Shared memory: notes, mistakes, lessons, handoffs and episodes."""

from __future__ import annotations


class MemoryInputError(ValueError):
    """Input that a memory write rejects (too long, unknown node ids, a secret, ...)."""


def next_id(conn, table: str, prefix: str, width: int) -> str:
    """Next id like 'm-0001' for `table`. Call inside the insert transaction."""
    rows = conn.execute(f"SELECT id FROM {table} WHERE id LIKE ?", (prefix + "%",)).fetchall()
    numbers = [int(r[0][len(prefix) :]) for r in rows if r[0][len(prefix) :].isdigit()]
    return f"{prefix}{(max(numbers, default=0) + 1):0{width}d}"


def require_nodes(ctx, node_ids: list[str]) -> list[str]:
    """The node ids, deduplicated. Raises MemoryInputError naming the unknown ones."""
    from esworkflow.graph import query

    ids = list(dict.fromkeys(n.strip() for n in node_ids if n and n.strip()))
    known = query.current_ids(ctx, ids)
    unknown = [n for n in ids if n not in known]
    if unknown:
        hints = []
        for n in unknown:
            close = query.suggest(ctx, n, n=2)
            hints.append(f"{n}" + (f" (did you mean {', '.join(close)}?)" if close else ""))
        raise MemoryInputError("unknown node ids: " + "; ".join(hints))
    return ids


def session_parts(session) -> tuple[str | None, str | None]:
    """(session id, provider) from a Session, a plain id, or None."""
    if session is None:
        return None, None
    if isinstance(session, str):
        return session, None
    return session.id, session.provider
