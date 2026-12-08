"""Read helpers over the current graph of a branch. Standard library only (used by hooks)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from esworkflow.graph.model import UNRESOLVED_PREFIX

FLAG_RANK = {"red": 0, "orange": 1, "watch": 2}
_TEST_FILE = re.compile(r"(^|/)(test_[^/]*|[^/]*_test)\.py$")


class UnknownTarget(LookupError):
    def __init__(self, target: str, suggestions: list[str]):
        self.target = target
        self.suggestions = suggestions
        hint = f" Did you mean: {', '.join(suggestions)}?" if suggestions else ""
        super().__init__(f"unknown node or file: {target}.{hint}")


@dataclass(frozen=True)
class Flag:
    node_id: str  # the node that carries the flag (the node itself or an ancestor)
    level: str
    reason: str


def is_internal(node_id: str) -> bool:
    return not node_id.startswith(UNRESOLVED_PREFIX)


def node(ctx, node_id: str) -> dict | None:
    row = ctx.conn.execute(
        "SELECT nv.node_id AS id, n.kind, nv.path, nv.start_line, nv.end_line, nv.doc, "
        "nv.text, nv.content_hash FROM node_versions nv JOIN nodes n ON n.id = nv.node_id "
        "WHERE nv.branch = ? AND nv.node_id = ? AND nv.valid_to IS NULL",
        (ctx.branch, node_id),
    ).fetchone()
    return dict(row) if row else None


def nodes_in_file(ctx, rel_path: str) -> list[dict]:
    rows = ctx.conn.execute(
        "SELECT nv.node_id AS id, n.kind, nv.path, nv.start_line, nv.end_line, nv.doc, "
        "nv.content_hash FROM node_versions nv JOIN nodes n ON n.id = nv.node_id "
        "WHERE nv.branch = ? AND nv.path = ? AND nv.valid_to IS NULL "
        "ORDER BY nv.start_line, nv.node_id",
        (ctx.branch, rel_path),
    ).fetchall()
    return [dict(r) for r in rows]


def callers(ctx, node_id: str, types: tuple[str, ...] = ("calls",)) -> list[str]:
    marks = ",".join("?" * len(types))
    rows = ctx.conn.execute(
        f"SELECT DISTINCT source FROM edges WHERE branch = ? AND target = ? "
        f"AND type IN ({marks}) AND valid_to IS NULL ORDER BY +source",
        (ctx.branch, node_id, *types),
    ).fetchall()
    return [r["source"] for r in rows]


def callees(ctx, node_id: str, *, internal_only: bool = True) -> list[str]:
    rows = ctx.conn.execute(
        "SELECT DISTINCT e.target FROM edges e WHERE e.branch = ? AND e.source = ? "
        "AND e.type = 'calls' AND e.valid_to IS NULL ORDER BY +e.target",
        (ctx.branch, node_id),
    ).fetchall()
    targets = [r["target"] for r in rows]
    if internal_only:
        internal = current_ids(ctx, targets)
        targets = [t for t in targets if t in internal]
    return targets


def current_ids(ctx, ids: list[str]) -> set[str]:
    """The ids among `ids` that have a current version on the branch (internal nodes)."""
    found: set[str] = set()
    ids = [i for i in ids if is_internal(i)]
    for i in range(0, len(ids), 500):
        chunk = ids[i : i + 500]
        marks = ",".join("?" * len(chunk))
        rows = ctx.conn.execute(
            f"SELECT node_id FROM node_versions WHERE branch = ? AND valid_to IS NULL "
            f"AND node_id IN ({marks})",
            (ctx.branch, *chunk),
        ).fetchall()
        found.update(r["node_id"] for r in rows)
    return found


def parent(ctx, node_id: str) -> str | None:
    row = ctx.conn.execute(
        "SELECT source FROM edges WHERE branch = ? AND target = ? AND type = 'contains' "
        "AND valid_to IS NULL LIMIT 1",
        (ctx.branch, node_id),
    ).fetchone()
    return row["source"] if row else None


def ancestors(ctx, node_id: str) -> list[str]:
    out: list[str] = []
    current = parent(ctx, node_id)
    while current is not None and current not in out:
        out.append(current)
        current = parent(ctx, current)
    return out


def all_flags(ctx) -> dict[str, tuple[str, str]]:
    rows = ctx.conn.execute("SELECT node_id, level, reason FROM flags").fetchall()
    return {r["node_id"]: (r["level"], r["reason"]) for r in rows}


def effective_flag(ctx, node_id: str, flags: dict | None = None) -> Flag | None:
    """The strongest flag among the node and its `contains` ancestors."""
    flags = all_flags(ctx) if flags is None else flags
    if not flags:
        return None
    # A `contains` ancestor's id is always a dotted prefix of the node id (the builder names a
    # child `<owner>.<name>`, and resolve writes contains edges only from that owner). When no
    # flagged id is the node or such a prefix, there is nothing to find: skip the ancestor walk,
    # which costs two queries per level (thousands for the callers of a hub).
    if not any(node_id == f or node_id.startswith(f + ".") for f in flags):
        return None
    best: Flag | None = None
    for candidate in (node_id, *ancestors(ctx, node_id)):
        if candidate in flags:
            level, reason = flags[candidate]
            if best is None or FLAG_RANK[level] < FLAG_RANK[best.level]:
                best = Flag(candidate, level, reason)
    return best


def is_test_file(path: str | None) -> bool:
    return bool(path) and bool(_TEST_FILE.search(path))


def is_test_function(node_id: str, kind: str, path: str | None) -> bool:
    if kind not in ("function", "method") or not path:
        return False
    return node_id.rsplit(".", 1)[-1].startswith("test_") and bool(_TEST_FILE.search(path))


def tests_for(ctx, node_id: str) -> list[str]:
    rows = ctx.conn.execute(
        "SELECT DISTINCT e.source, n.kind, nv.path FROM edges e "
        "JOIN nodes n ON n.id = e.source "
        "JOIN node_versions nv ON nv.node_id = e.source AND nv.branch = e.branch "
        "AND nv.valid_to IS NULL "
        "WHERE e.branch = ? AND e.target = ? AND e.type = 'calls' AND e.valid_to IS NULL "
        "ORDER BY +e.source",
        (ctx.branch, node_id),
    ).fetchall()
    return [r["source"] for r in rows if is_test_function(r["source"], r["kind"], r["path"])]


def all_current_ids(ctx) -> list[str]:
    rows = ctx.conn.execute(
        "SELECT node_id FROM node_versions WHERE branch = ? AND valid_to IS NULL",
        (ctx.branch,),
    ).fetchall()
    return [r["node_id"] for r in rows]


def file_paths(ctx) -> list[str]:
    rows = ctx.conn.execute(
        "SELECT DISTINCT path FROM node_versions WHERE branch = ? AND valid_to IS NULL",
        (ctx.branch,),
    ).fetchall()
    return [r["path"] for r in rows]


def suggest(ctx, text: str, n: int = 5) -> list[str]:
    import difflib

    ids = all_current_ids(ctx) + file_paths(ctx)
    close = difflib.get_close_matches(text, ids, n=n, cutoff=0.6)
    if len(close) < n:  # also suggest ids that end with the given short name
        tail = text.rsplit(".", 1)[-1]
        close += [i for i in ids if i.endswith("." + tail) and i not in close][: n - len(close)]
    return close


def resolve_target(ctx, target: str) -> tuple[str, list[str]]:
    """('file', node ids) or ('node', [id]). Raises UnknownTarget."""
    target = target.strip()
    rows = nodes_in_file(ctx, target.removeprefix("./"))
    if rows:
        return "file", [r["id"] for r in rows]
    if node(ctx, target) is not None:
        return "node", [target]
    raise UnknownTarget(target, suggest(ctx, target))
